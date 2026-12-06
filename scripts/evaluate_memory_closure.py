"""Opt-in real-model target recovery and legacy-scope correction on synthetic data."""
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
from campus_lite.features.relationship.memory import MemoryService
from campus_lite.llm import LlmClient
from campus_lite.llm_parts.memory_targets import missing_targets
from campus_lite.schemas import CharacterCard
from campus_lite.storage import Storage

FIXTURE = ROOT / 'backend/tests/fixtures/memory_closure_recovery.json'


async def run(output):
    client = LlmClient()
    if not client.provider:
        raise ValueError('A real provider is required')
    fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
    output = output.resolve()
    output.relative_to((ROOT / 'runtime').resolve())
    output.mkdir(parents=True, exist_ok=False)
    recorder = RequestRecorder(output, max_calls=8)
    dump(output / 'manifest.json', dict(fixture=fixture, fixture_sha256=hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        model={k: client.provider[k] for k in ('name', 'model', 'timeout_ms')}, max_calls=8,
        fault_injection='resolve/stale: fixed replacement payload intentionally lacks ID; not a model extraction result',
        automatic_retries=0, source_hashes={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                          for p in sorted((ROOT / 'backend/campus_lite').rglob('*.py'))}))
    original = httpx.AsyncClient
    def recording_client(*args, **kwargs):
        return original(*args, **kwargs, transport=RecordingTransport(recorder))
    results = []
    disabled = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with tempfile.TemporaryDirectory(prefix='memory_closure_') as tmp, patch('httpx.AsyncClient', recording_client):
            storage = Storage(Path(tmp) / 'synthetic.db')
            memory = MemoryService(storage)
            card = CharacterCard(**card_for('a'))
            for case in fixture['cases']:
                if recorder.stop:
                    break
                owner, _ = storage.resolve_visitor('synthetic_' + case['id'])
                sid = storage.create_or_get_session(owner, card.id)
                other = storage.create_or_get_session(owner, 'eval_b')
                kind = 'user_preference' if case['mode'] == 'extract' else 'stable_user_info'
                seeds = [storage.add_memory(owner, other, 'eval_b', kind, content, .95, None,
                                            memory_scope='global', subject='user') for content in case['seeds']]
                source = storage.add_message(sid, owner, card.id, 'user', case['text'])
                context = memory.extraction_context(sid, case['text'], card)
                if case['mode'] == 'stale':
                    storage.update_memory_item(seeds[0], owner, card.id, sid, content='人工确认现居厦门')
                recorder.label = dict(case=case['id'])
                start = len(recorder.calls)
                if case['mode'] == 'extract':
                    outcome = await client.extract_memories_result(case['text'], '明白，这个要求只适用于我们之间。', context)
                    if not outcome.error and missing_targets(outcome.value):
                        outcome = await client.resolve_memory_targets_result(case['text'], outcome.value, context)
                else:
                    change = dict(operation='replace', memory_type=kind, content='用户现居佛山；泉州是以前住过的地方',
                                  confidence=.95, importance=.86, evidence_text=case['text'], subject='user', memory_scope='global')
                    outcome = await client.resolve_memory_targets_result(case['text'], [change], context)
                applied = memory.apply_extracted(owner, sid, card.id, source, outcome.value, context)
                # Reopen readers: scope and persistence must survive service reconstruction.
                memory = MemoryService(Storage(Path(tmp) / 'synthetic.db'))
                rows = {m.id: m for m in memory.list_memories(sid)}
                other_rows = memory.list_memories(other)
                intact = not outcome.error and bool(recorder.calls[start:]) and all(c['status'] == 'complete' for c in recorder.calls[start:])
                if case['mode'] == 'extract':
                    passed = (intact and applied.changed_count == 1 and not applied.rejected and len(rows) == 1
                              and rows[seeds[0]].memory_scope == 'character' and not other_rows
                              and rows[seeds[0]].revision == 2)
                elif case['id'] == 'missing_city_id':
                    passed = (intact and applied.changed_count == 1 and not applied.rejected
                              and rows[seeds[0]].content.startswith('用户现居佛山')
                              and rows[seeds[1]].content == case['seeds'][1] and rows[seeds[0]].revision == 2)
                else:
                    expected = '人工确认现居厦门' if case['mode'] == 'stale' else case['seeds'][0]
                    passed = (intact and applied.changed_count == 0 and applied.rejected == ['stale_or_unknown_target']
                              and rows[seeds[0]].content == expected)
                record = dict(id=case['id'], expected=case['expected'], integrity=intact, passed=passed,
                    model_error=outcome.error, changes=outcome.value, changed=applied.changed_count, rejected=applied.rejected,
                    memories=[m.model_dump(mode='json') for m in rows.values()],
                    other_memories=[m.model_dump(mode='json') for m in other_rows], history=storage.memory_history(seeds[0]))
                results.append(record)
                dump(output / f"{case['id']}.json", record)
                print(json.dumps(dict(id=case['id'], integrity=intact, passed=passed)), flush=True)
    finally:
        logging.disable(disabled)
        dump(output / 'summary.json', dict(planned=len(fixture['cases']), completed=len(results),
            intact=sum(r['integrity'] for r in results), passed=sum(r['passed'] for r in results),
            http_calls=len(recorder.calls), usage={key: sum(c.get('usage', {}).get(key, 0) for c in recorder.calls)
                                                for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')},
            cases=results, calls=recorder.calls))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not args.run:
        parser.error('Use --run to enable real API calls')
    asyncio.run(run(args.output))
