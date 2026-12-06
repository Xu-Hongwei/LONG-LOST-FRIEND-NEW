"""Opt-in preference duration calibration with isolated storage and fixed labels."""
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
from evaluate_memory_commitments import valid_output
from campus_lite.features.relationship.memory import MemoryService
from campus_lite.features.relationship.memory_policy import parse_time
from campus_lite.llm import LlmClient
from campus_lite.schemas import CharacterCard
from campus_lite.storage import Storage

FIXTURE = ROOT / 'backend/tests/fixtures/memory_preference_cases.json'


def grade(case, extracted, result, rows, seed_id, seed_before, intact):
    if not intact or result.rejected or len(extracted) != len(case['expected']):
        return False
    for item, expected in zip(extracted, case['expected']):
        operation = expected.get('operation', 'add')
        if item.get('memory_type') != 'user_preference' or item.get('operation') != operation:
            return False
        if operation == 'retract':
            if item.get('target_memory_id') != seed_id or rows[seed_id].status != 'retracted':
                return False
            continue
        if item.get('preference_horizon') != expected['horizon']:
            return False
        if operation != 'add' and item.get('target_memory_id') != seed_id:
            return False
        targets = [r for mid, r in rows.items() if mid != seed_id] if operation == 'add' else [rows[seed_id]]
        if len(targets) != 1:
            return False
        row = targets[0]
        if expected.get('verbatim') and row.content != expected['verbatim']:
            return False
        if row.status != 'active' or row.memory_scope != expected['scope']:
            return False
        if any(word not in row.content for word in expected.get('contains', [])) or any(word in row.content for word in expected.get('excludes', [])):
            return False
        if expected['horizon'] == 'temporary':
            if not row.expires_at or (parse_time(row.expires_at) - parse_time(row.source_created_at)).total_seconds() != expected['ttl'] * 3600:
                return False
        elif row.expires_at is not None:
            return False
    if case.get('seed_action') == 'unchanged' and rows[seed_id].model_dump() != seed_before:
        return False
    expected_rows = (1 if seed_id else 0) + sum(e.get('operation', 'add') == 'add' for e in case['expected'])
    return len(rows) == expected_rows


async def run(output, fixture_path=FIXTURE):
    client = LlmClient()
    if not client.provider:
        raise ValueError('A real provider is required')
    fixture = json.loads(fixture_path.read_text(encoding='utf-8'))
    cases = fixture['cases']
    if not 1 <= len(cases) <= 24:
        raise ValueError('Expected 1-24 synthetic cases')
    output = output.resolve()
    output.relative_to((ROOT / 'runtime').resolve())
    output.mkdir(parents=True, exist_ok=False)
    recorder = RequestRecorder(output, max_calls=len(cases))
    dump(output / 'manifest.json', dict(fixture=fixture, fixture_sha256=hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
        model={k: client.provider[k] for k in ('name', 'model', 'timeout_ms')}, max_calls=len(cases), automatic_retries=0,
        source_hashes={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in sorted((ROOT / 'backend/campus_lite').rglob('*.py'))}))
    original = httpx.AsyncClient
    def recording_client(*args, **kwargs):
        return original(*args, **kwargs, transport=RecordingTransport(recorder))
    results = []
    disabled = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with tempfile.TemporaryDirectory(prefix='preference_quality_') as tmp, patch('httpx.AsyncClient', recording_client):
            storage = Storage(Path(tmp) / 'synthetic.db')
            memory = MemoryService(storage)
            card = CharacterCard(**card_for('a'))
            for case in cases:
                if recorder.stop:
                    break
                visitor, _ = storage.resolve_visitor('synthetic_' + case['id'])
                session = storage.create_or_get_session(visitor, card.id)
                seed_id, seed_before = None, None
                if case.get('seed'):
                    seed = fixture['seeds'][case['seed']]
                    seed_id = storage.add_memory(visitor, session, card.id, 'user_preference', seed['content'], .9, None,
                        memory_scope=seed['scope'], subject='user',
                        expires_at='2020-01-02 00:00:00' if case.get('seed_status') == 'expired' else None)
                    if case.get('seed_status') == 'retracted':
                        storage.change_memory(seed_id, visitor, card.id, session, 1, dict(status='retracted'), 'seed')
                    seed_before = memory.list_memories(session)[0].model_dump()
                source = storage.add_message(session, visitor, card.id, 'user', case['text'])
                context = memory.extraction_context(session, case['text'], card)
                recorder.label = dict(case=case['id'])
                start = len(recorder.calls)
                outcome = await client.extract_memories_result(case['text'], case.get('reply', '我会按你当前表达的要求处理。'), context)
                extracted = outcome.value or []
                result = memory.apply_extracted(visitor, session, card.id, source, extracted, context)
                calls = recorder.calls[start:]
                intact = bool(not outcome.error and len(calls) == 1 and calls[0]['status'] == 'complete'
                              and valid_output(calls[0].get('content'), extracted))
                rows = {m.id: m for m in memory.list_memories(session)}
                record = dict(id=case['id'], integrity=intact, extracted=extracted, changed=result.changed_count,
                    rejected=result.rejected, memories=[m.model_dump(mode='json') for m in rows.values()],
                    passed=grade(case, extracted, result, rows, seed_id, seed_before, intact))
                results.append(record)
                dump(output / f"{case['id']}.json", record)
                print(json.dumps(dict(id=case['id'], integrity=intact, passed=record['passed'])), flush=True)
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
