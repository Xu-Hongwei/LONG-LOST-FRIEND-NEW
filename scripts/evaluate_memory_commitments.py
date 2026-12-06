"""Bounded opt-in real-model tests for new and legacy commitment lifecycle."""
import argparse
import asyncio
import hashlib
import json
import logging
import re
from pathlib import Path
import tempfile
from unittest.mock import patch

import httpx

from evaluate_chat_quality import ROOT, RequestRecorder, RecordingTransport, card_for, dump
from campus_lite.features.relationship.memory import MemoryService
from campus_lite.llm import LlmClient
from campus_lite.schemas import CharacterCard
from campus_lite.storage import Storage

FIXTURE = ROOT / 'backend/tests/fixtures/memory_commitment_cases.json'


def valid_output(content, extracted):
    try:
        match = re.search(r'\[[\s\S]*\]', content or '')
        raw = json.loads(match.group(0)) if match else None
        return isinstance(raw, list) and len(raw) == len(extracted)
    except (ValueError, TypeError):
        return False


def grade(case, seeded_ids, memories, recalled_ids, result, intact):
    if not intact or result.rejected:
        return False
    rows = {m.id: m for m in memories}
    if case.get('mode') == 'new':
        return (len(rows) == 1 and next(iter(rows.values())).memory_type == 'open_thread'
                and next(iter(rows.values())).memory_scope == 'character'
                and next(iter(rows.values())).status == 'active')
    completed = {seeded_ids[key] for key in case['completed']}
    if not all(rows[mid].status == ('completed' if mid in completed else 'active') for mid in seeded_ids.values()):
        return False
    if any(rows[mid].revision != 1 for key, mid in seeded_ids.items() if key in {'shopping', 'final_poster', 'trust'}):
        return False
    if completed & set(recalled_ids):
        return False
    # A completion, quote or question must not create a replacement pending copy.
    if any(m.memory_type in {'open_thread', 'relationship_progress'} for mid, m in rows.items() if mid not in seeded_ids.values()):
        return False
    return case.get('mode') != 'restore' or result.changed_count == 1


async def run(output):
    client = LlmClient()
    if not client.provider:
        raise ValueError('A real model provider is required')
    fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
    cases = fixture['cases']
    if not 1 <= len(cases) <= 16:
        raise ValueError('Expected 1-16 synthetic cases')
    output = output.resolve()
    output.relative_to((ROOT / 'runtime').resolve())
    output.mkdir(parents=True, exist_ok=False)
    recorder = RequestRecorder(output, max_calls=len(cases))
    dump(output / 'manifest.json', dict(fixture=fixture, fixture_sha256=hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        model={k: client.provider[k] for k in ('name', 'model', 'timeout_ms')}, max_calls=len(cases),
        source_hashes={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in sorted((ROOT / 'backend/campus_lite').rglob('*.py'))}, automatic_retries=0))
    original = httpx.AsyncClient
    def recording_client(*args, **kwargs):
        return original(*args, **kwargs, transport=RecordingTransport(recorder))
    results = []
    disabled = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with tempfile.TemporaryDirectory(prefix='memory_commitments_') as tmp, patch('httpx.AsyncClient', recording_client):
            storage = Storage(Path(tmp) / 'synthetic.db')
            memory = MemoryService(storage)
            card = CharacterCard(**card_for('a'))
            for case in cases:
                if recorder.stop:
                    break
                visitor, _ = storage.resolve_visitor('synthetic_' + case['id'])
                session = storage.create_or_get_session(visitor, card.id)
                seeded = {}
                for alias in case['seeds']:
                    seed = fixture['seeds'][alias]
                    mid = storage.add_memory(visitor, session, card.id, seed['type'], seed['content'], .9, None,
                                              memory_scope=seed['scope'], subject='user')
                    seeded[alias] = mid
                    if case.get('initial_status') == 'completed':
                        storage.change_memory(mid, visitor, card.id, session, 1, dict(status='completed'), 'seed')
                source = storage.add_message(session, visitor, card.id, 'user', case['text'])
                context = memory.extraction_context(session, case['text'], card)
                recorder.label = dict(case=case['id'])
                start = len(recorder.calls)
                outcome = await client.extract_memories_result(case['text'], '我会按你确认的实际情况处理。', context)
                extracted = outcome.value or []
                result = memory.apply_extracted(visitor, session, card.id, source, extracted, context)
                calls = recorder.calls[start:]
                intact = bool(not outcome.error and len(calls) == 1 and calls[0]['status'] == 'complete'
                              and valid_output(calls[0].get('content'), extracted))
                memories = memory.list_memories(session)
                recalled = [m.id for m in memory.recall(session, '还有哪些海报约定没有完成')]
                record = dict(id=case['id'], seeded=seeded, extracted=extracted, integrity=intact,
                    changed=result.changed_count, rejected=result.rejected,
                    memories=[m.model_dump(mode='json') for m in memories], recalled=recalled,
                    passed=grade(case, seeded, memories, recalled, result, intact))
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
    args = parser.parse_args()
    if not args.run:
        parser.error('Use --run to enable real API calls')
    asyncio.run(run(args.output))
