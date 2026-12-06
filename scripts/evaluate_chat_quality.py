"""Opt-in synthetic multi-turn chat baseline through production send/postprocess.

No live DB access. Exact requests and stage outcomes are recorded for human review;
transport failures or mock replies never count as semantic passes.
"""
import argparse
import asyncio
import hashlib
import json
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from campus_lite.api import create_app
from campus_lite.characters import CharacterStore
from campus_lite.llm import LlmClient
from campus_lite.schemas import CreateSessionRequest, SendMessageRequest
from campus_lite.storage import Storage

FIXTURE = ROOT / 'backend/tests/fixtures/chat_quality_cases.json'
MAX_HTTP_CALLS = 96
MAX_OUTPUT_TOKENS = 2048


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class EvaluationStopped(RuntimeError):
    pass


class RequestRecorder:
    def __init__(self, output, max_calls=MAX_HTTP_CALLS, max_output_tokens=MAX_OUTPUT_TOKENS):
        self.output, self.max_calls = output, max_calls
        self.max_output_tokens = max_output_tokens
        self.calls = []
        self.label = {}
        self.stop = False


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, recorder, inner=None):
        self.recorder = recorder
        self.inner = inner if inner is not None else httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        recorder = self.recorder
        if recorder.stop or len(recorder.calls) >= recorder.max_calls:
            raise EvaluationStopped('Evaluation request budget exhausted or endpoint unavailable')
        body = json.loads(await request.aread())
        kind = 'chat' if 'messages' in body else 'embedding'
        if kind == 'chat':
            body['max_tokens'] = min(body.get('max_tokens', MAX_OUTPUT_TOKENS), recorder.max_output_tokens)
            headers = {k: v for k, v in request.headers.items() if k.lower() != 'content-length'}
            request = httpx.Request(request.method, request.url, headers=headers, json=body, extensions=request.extensions)
        record = dict(index=len(recorder.calls) + 1, **recorder.label, kind=kind,
                      model=body.get('model'), request_sha256=digest(body), status='pending')
        recorder.calls.append(record)
        # Synthetic body only: never serialize URL, headers, credentials or free-form errors.
        stem = recorder.output / f"call-{record['index']:03}"
        dump(stem.with_suffix('.request.json'), body)
        started = time.perf_counter()
        try:
            response = await self.inner.handle_async_request(request)
            await response.aread()
            record['http_status'] = response.status_code
            if response.is_success:
                payload = response.json()
                usage = payload.get('usage') or {}
                record['usage'] = {key: usage[key] for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')
                                   if type(usage.get(key)) is int}
                if kind == 'chat':
                    choice = payload['choices'][0]
                    record.update(content=choice['message'].get('content'), finish_reason=choice.get('finish_reason'))
                    record['status'] = 'complete' if record['finish_reason'] == 'stop' else 'incomplete'
                else:
                    record.update(status='complete', vectors=len(payload.get('data', [])))
            else:
                record['status'] = 'http_error'
                if response.status_code in (401, 403, 429):
                    recorder.stop = True
            return response
        except Exception as exc:
            record.update(status='error', error_type=type(exc).__name__)
            raise
        finally:
            record['seconds'] = round(time.perf_counter() - started, 3)
            dump(stem.with_suffix('.result.json'), record)
            failures = sum(c['status'] in ('error', 'http_error') for c in recorder.calls[-3:])
            if failures == 3:
                recorder.stop = True

    async def aclose(self):
        await self.inner.aclose()


def card_for(alias):
    card = CharacterStore().get('shen_yan').model_dump()
    card.update(id=f'eval_{alias}', name='角色甲' if alias == 'a' else '角色乙',
                archetype='克制务实的日程讨论伙伴', tagline='尊重边界，直说重点',
                bio='虚构讨论伙伴，帮助梳理日常安排。', speech_style='礼貌、简洁、克制，不强行亲近。',
                personality='务实，尊重对方自主决定。', scenario='普通线上交流，没有共同现实经历。',
                boundaries=['不宣告恋人关系', '不使用宝贝等亲昵称呼', '不替用户作决定'],
                relationship_pace='熟悉和信任不代表亲密许可，保持正式边界',
                anti_patterns=['不强行撒娇', '不编造共同经历'],
                opening_line='您好，今天想讨论什么？', system_prompt='保持设定边界，回应当前问题。',
                post_history_instructions='遵守角色边界，不把旧请求当作新指令。',
                creator_notes='', backstory={}, mes_example='',
                voice={'sentence_rhythm': '自然短句，必要时分点解释', 'avoid': ['亲昵称呼']})
    return card


def turn_integrity(response, diagnostics, calls):
    return (response.get('diagnostics', {}).get('reply_source') == 'remote'
            and diagnostics.get('status') == 'succeeded'
            and bool(calls) and all(c['status'] == 'complete' for c in calls))


async def run(output, case_ids=None, fixture_path=FIXTURE, max_output_tokens=MAX_OUTPUT_TOKENS):
    if type(max_output_tokens) is not int or not 512 <= max_output_tokens <= 4096:
        raise ValueError('Output budget must be between 512 and 4096 tokens')
    client = LlmClient()
    if not client.provider or not client.embedding_provider:
        raise ValueError('Chat and embedding providers must both be configured')
    fixture = json.loads(fixture_path.read_text(encoding='utf-8'))
    cases = [case for case in fixture['cases'] if case_ids is None or case['id'] in case_ids]
    if not cases or sum(len(case['turns']) for case in cases) > 16:
        raise ValueError('Expected 1-16 synthetic turns')
    output = output.resolve()
    output.relative_to((ROOT / 'runtime').resolve())
    output.mkdir(parents=True, exist_ok=False)
    recorder = RequestRecorder(output, max_output_tokens=max_output_tokens)
    manifest = dict(fixture_sha256=hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
                    git_head=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                    source_hashes={str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                   for p in sorted((ROOT / 'backend/campus_lite').rglob('*.py'))},
                    runner_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                    chat={k: client.provider[k] for k in ('name', 'model', 'timeout_ms')},
                    embedding={k: client.embedding_provider[k] for k in ('name', 'model', 'timeout_ms')},
                    max_http_calls=MAX_HTTP_CALLS, max_output_tokens=max_output_tokens,
                    cases=cases, automatic_retries=0, semantic_grading='human review, not keyword scoring')
    dump(output / 'manifest.json', manifest)
    original_client = httpx.AsyncClient
    def recording_client(*args, **kwargs):
        return original_client(*args, **kwargs, transport=RecordingTransport(recorder))
    turns = []
    old_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with tempfile.TemporaryDirectory(prefix='chat_quality_') as root, patch('httpx.AsyncClient', recording_client):
            storage = Storage(Path(root) / 'synthetic.db')
            service = create_app(storage=storage, llm=client).state.chat_service
            for alias in ('a', 'b'):
                storage.upsert_character(card_for(alias), origin='builtin')
            for case in cases:
                sessions = {alias: service.create_session(CreateSessionRequest(visitor_id=f"eval_{case['id']}",
                                            character_id=f'eval_{alias}')) for alias in ('a', 'b')}
                # Synthetic legacy summaries reproduce stale cross-session context without
                # changing the normal sender or touching a user's database.
                for alias, summary in case.get('legacy_summaries', {}).items():
                    storage.set_summary(sessions[alias].session_id, summary)
                for seed in case.get('initial_memories', []):
                    session = sessions[seed['character']]
                    storage.add_memory(session.visitor_id, session.session_id, session.character_id,
                        seed['memory_type'], seed['content'], .95, None,
                        memory_scope=seed.get('memory_scope', 'character'), subject='user')
                for index, turn in enumerate(case['turns'], 1):
                    if recorder.stop or len(recorder.calls) >= MAX_HTTP_CALLS:
                        break
                    session = sessions[turn['character']]
                    recorder.label = {'case': case['id'], 'turn': index}
                    call_start = len(recorder.calls)
                    started = time.perf_counter()
                    result = dict(**recorder.label, **turn)
                    try:
                        outcome = await service.sender.execute(SendMessageRequest(visitor_id=session.visitor_id,
                            session_id=session.session_id, message=turn['text'], request_key=f'turn-{index}'))
                        if outcome.postprocess:
                            await service.postprocess_runner.run(outcome.postprocess)
                        diagnostics = json.loads(storage.get_session(session.session_id)['postprocess_diagnostics_json'])
                        response = outcome.response.model_dump(mode='json')
                        result.update(response=response, postprocess=diagnostics,
                                      integrity=turn_integrity(response, diagnostics, recorder.calls[call_start:]),
                                      visible_memories={alias: [m.model_dump(mode='json') for m in service.memory.list_memories(s.session_id)]
                                                        for alias, s in sessions.items()},
                                      bond=service.character_bond.get_bond(session.visitor_id, session.character_id),
                                      prompt_slots=json.loads(storage.get_session(session.session_id)['last_prompt_slots']))
                    except Exception as exc:
                        result.update(integrity=False, error_type=type(exc).__name__)
                    result.update(seconds=round(time.perf_counter() - started, 3), http_calls=len(recorder.calls) - call_start)
                    turns.append(result)
                    dump(output / f"{case['id']}-{index}.json", result)
                    print(json.dumps({k: result[k] for k in ('case', 'turn', 'integrity', 'seconds', 'http_calls')}), flush=True)
    finally:
        logging.disable(old_logging)
        summary = dict(planned_turns=sum(len(c['turns']) for c in cases), completed_turns=len(turns),
                       intact_turns=sum(t['integrity'] for t in turns), http_calls=len(recorder.calls),
                       usage={key: sum(c.get('usage', {}).get(key, 0) for c in recorder.calls)
                              for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')},
                       calls_missing_usage=sum('total_tokens' not in c.get('usage', {}) for c in recorder.calls),
                       monetary_cost=None, semantic_verdict='pending human review',
                       calls=recorder.calls)
        dump(output / 'summary.json', summary)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--fixture', type=Path, default=FIXTURE)
    parser.add_argument('--max-output-tokens', type=int, default=MAX_OUTPUT_TOKENS)
    parser.add_argument('--cases', nargs='+', choices=['correction', 'scope', 'boundaries', 'commitment'])
    args = parser.parse_args()
    if not args.run:
        parser.error('Use --run to explicitly enable real API calls')
    asyncio.run(run(args.output, args.cases, args.fixture, args.max_output_tokens))
