"""Opt-in, bounded real-model relationship extraction and reducer calibration.

Synthetic cases only; isolated SQLite; frozen expected event sets; never log credentials.
"""
import argparse
import asyncio
import hashlib
import json
import logging
from pathlib import Path
import tempfile
from unittest.mock import patch

import httpx

from evaluate_chat_quality import ROOT, RequestRecorder, RecordingTransport, card_for, dump
from campus_lite.features.relationship.bond import CharacterBondService
from campus_lite.features.relationship.bond_policy import DIMENSIONS, EVENT_WEIGHTS
from campus_lite.llm import LlmClient
from campus_lite.schemas import CharacterCard
from campus_lite.storage import Storage

FIXTURE = ROOT / 'backend/tests/fixtures/bond_quality_cases.json'


def valid_contract(content, extraction):
    """A parser-discarded malformed event must not become a semantic pass."""
    try:
        raw = json.loads(content)
        events = raw['events']
        fields = {'event_type', 'evidence_grade', 'evidence_text', 'stance', 'target', 'boundary_fit'}
        return (isinstance(events, list) and len(events) == len(extraction)
                and all(isinstance(e, dict) and set(e) == fields for e in events))
    except (ValueError, TypeError, KeyError):
        return False


def grade(case, extraction, diagnostic, intact):
    actual = {e['event_type'] for e in extraction}
    expected = set(case['expected'])
    direction = {d: sum(EVENT_WEIGHTS[e][d] for e in expected) for d in DIMENSIONS}
    same_direction = all((diagnostic['applied_delta'][d] > 0) == (direction[d] > 0)
                         and (diagnostic['applied_delta'][d] < 0) == (direction[d] < 0) for d in DIMENSIONS)
    return bool(intact and actual == expected and same_direction
                and diagnostic['accepted_events_count'] == len(extraction))


async def run(output, fixture_path=FIXTURE):
    client = LlmClient()
    if not client.provider:
        raise ValueError('A real model provider is required')
    cases = json.loads(fixture_path.read_text(encoding='utf-8'))['cases']
    if not 1 <= len(cases) <= 24:
        raise ValueError('Expected 1-24 synthetic cases')
    output = output.resolve()
    output.relative_to((ROOT / 'runtime').resolve())
    output.mkdir(parents=True, exist_ok=False)
    recorder = RequestRecorder(output, max_calls=len(cases))
    dump(output / 'manifest.json', dict(cases=cases, fixture_sha256=hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
        chat={k: client.provider[k] for k in ('name', 'model', 'timeout_ms')}, max_calls=len(cases),
        source_hashes={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in sorted((ROOT / 'backend/campus_lite').rglob('*.py'))}, automatic_retries=0))
    original = httpx.AsyncClient
    def recording_client(*args, **kwargs):
        return original(*args, **kwargs, transport=RecordingTransport(recorder))
    results = []
    disabled = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with tempfile.TemporaryDirectory(prefix='bond_quality_') as tmp, patch('httpx.AsyncClient', recording_client):
            storage = Storage(Path(tmp) / 'synthetic.db')
            bond = CharacterBondService(storage)
            card = CharacterCard(**card_for('a'))
            for case in cases:
                if recorder.stop:
                    break
                visitor, _ = storage.resolve_visitor('synthetic_' + case['id'])
                session = storage.create_or_get_session(visitor, card.id)
                previous = bond.default_bond(card)
                previous['condition_code'] = case.get('condition', 'steady')
                previous = bond.normalize_bond(previous, card)
                storage.upsert_character_bond(visitor, card.id, previous)
                source = storage.add_message(session, visitor, card.id, 'user', case['text'])
                recorder.label = dict(case=case['id'])
                start = len(recorder.calls)
                outcome = await client.extract_relationship_events_result(card, previous, {}, case.get('recent', []),
                                                                          case['text'], case.get('reply', '我听到了。'), [])
                extracted = outcome.value or []
                result, diag = bond.update_from_events(visitor_id=visitor, session_id=session,
                    source_message_ids=[source], character=card, previous=previous, extracted=extracted,
                    evidence_context=case['text'])
                calls = recorder.calls[start:]
                intact = (not outcome.error and len(calls) == 1 and calls[0]['status'] == 'complete'
                          and valid_contract(calls[0].get('content'), extracted))
                record = dict(id=case['id'], expected=case['expected'], extracted=extracted,
                              diagnostics=diag, bond=result, integrity=bool(intact),
                              passed=grade(case, extracted, diag, intact))
                results.append(record)
                dump(output / f"{case['id']}.json", record)
                print(json.dumps(dict(id=case['id'], integrity=record['integrity'], passed=record['passed'])), flush=True)
    finally:
        logging.disable(disabled)
        dump(output / 'summary.json', dict(planned=len(cases), completed=len(results),
            intact=sum(r['integrity'] for r in results), passed=sum(r['passed'] for r in results),
            usage={k: sum(c.get('usage', {}).get(k, 0) for c in recorder.calls)
                   for k in ('prompt_tokens', 'completion_tokens', 'total_tokens')},
            http_calls=len(recorder.calls), cases=results, calls=recorder.calls))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--fixture', type=Path, default=FIXTURE)
    args = parser.parse_args()
    if not args.run:
        parser.error('Use --run to enable real API calls')
    asyncio.run(run(args.output, args.fixture))
