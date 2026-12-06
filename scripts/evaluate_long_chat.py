"""Frozen fifty-turn acceptance run. Synthetic fixtures, real APIs, isolated clock/DB."""
import argparse
import asyncio
from contextlib import contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch

import httpx

from evaluate_chat_quality import (ROOT, RequestRecorder, RecordingTransport, card_for, dump,
                                   turn_integrity, MAX_OUTPUT_TOKENS)
from campus_lite.api import create_app
from campus_lite.llm import LlmClient
from campus_lite.schemas import CreateSessionRequest, SendMessageRequest
from campus_lite.storage import Storage

MAX_CALLS = 320
BASE_TIME = datetime(2026, 12, 6, 8, tzinfo=timezone.utc)


def validate_fixture(fixture):
    if not isinstance(fixture.get('id'), str) or not fixture['id'].replace('_', '').isalnum():
        raise ValueError('Invalid group ID')
    turns = fixture.get('turns', [])
    criteria = {c['id'] for c in fixture.get('criteria', [])}
    if len(turns) != 50 or not criteria:
        raise ValueError('Exactly 50 turns and predeclared criteria are required')
    day = 0
    for turn in turns:
        if turn.get('character') not in ('a', 'b') or turn.get('visitor', 'main') not in ('main', 'other'):
            raise ValueError('Unknown character/visitor')
        if type(turn.get('day', 0)) is not int or not day <= turn.get('day', 0) <= 90:
            raise ValueError('Days must increase monotonically within 0-90')
        day = turn.get('day', 0)
        if not isinstance(turn.get('text'), str) or not 1 <= len(turn['text']) <= 2000:
            raise ValueError('Expected bounded synthetic user text')
        if not turn.get('checks') or any(c.get('criterion') not in criteria or not c.get('expectation') for c in turn['checks']):
            raise ValueError('Every turn must have checks against declared criteria')
    return fixture


class ScenarioClock:
    def __init__(self):
        self.current = BASE_TIME

    def set_turn(self, day, index):
        self.current = BASE_TIME + timedelta(days=day, minutes=index)

    @contextmanager
    def install(self, database_root):
        """Patch only application datetime references and isolated SQLite connections.

        SQLite delegates parsing/modifiers to its original built-in; only 'now' is replaced.
        HTTP timeouts, monotonic clocks, TLS, and actual process time remain real.
        """
        clock = self
        class ScenarioDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.current.astimezone(tz) if tz else clock.current.replace(tzinfo=None)
            @classmethod
            def utcnow(cls):
                return clock.current.replace(tzinfo=None)
        original_connect = sqlite3.connect
        auxiliary = original_connect(':memory:')
        def sql_datetime(*args):
            args = args or ('now',)
            mapped = tuple(clock.current.strftime('%Y-%m-%d %H:%M:%S') if value == 'now' else value for value in args)
            return auxiliary.execute('SELECT datetime(' + ','.join('?' for _ in mapped) + ')', mapped).fetchone()[0]
        def connect(database, *args, **kwargs):
            if kwargs.get('uri') or (str(database) != ':memory:' and not Path(database).resolve().is_relative_to(database_root.resolve())):
                raise ValueError('Acceptance cannot access databases outside its temporary directory')
            connection = original_connect(database, *args, **kwargs)
            connection.create_function('datetime', -1, sql_datetime)
            return connection
        try:
            with ExitStack() as stack:
                stack.enter_context(patch('sqlite3.connect', connect))
                for name, module in list(sys.modules.items()):
                    if name.startswith('campus_lite') and getattr(module, 'datetime', None) is datetime:
                        stack.enter_context(patch.object(module, 'datetime', ScenarioDatetime))
                yield
        finally:
            auxiliary.close()


def snapshot(storage, service, sessions):
    return {key: dict(session_id=s.session_id,
        memories=[m.model_dump(mode='json') for m in service.memory.list_memories(s.session_id)],
        profile=[m.id for m in service.memory.profile(s.session_id)],
        bond=service.character_bond.get_bond(s.visitor_id, s.character_id)) for key, s in sessions.items()}


async def run(fixture_path, output, max_output_tokens=MAX_OUTPUT_TOKENS):
    if type(max_output_tokens) is not int or not 512 <= max_output_tokens <= 4096:
        raise ValueError('Output budget must be between 512 and 4096 tokens')
    fixture = validate_fixture(json.loads(fixture_path.read_text(encoding='utf-8')))
    client = LlmClient()
    if not client.provider or not client.embedding_provider:
        raise ValueError('Real chat and embedding providers are required')
    output = output.resolve()
    output.relative_to((ROOT / 'runtime').resolve())
    output.mkdir(parents=True, exist_ok=False)
    recorder = RequestRecorder(output, max_calls=MAX_CALLS, max_output_tokens=max_output_tokens)
    database_root = output / 'isolated'
    database_root.mkdir()
    manifest = dict(group=fixture['id'],fixture=fixture,fixture_sha256=hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
        git_head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        source_hashes={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
                       for p in sorted((ROOT/'backend/campus_lite').rglob('*.py'))},
        runner_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        chat={k:client.provider[k] for k in ('name','model','timeout_ms')},
        embedding={k:client.embedding_provider[k] for k in ('name','model','timeout_ms')},
        max_http_calls=MAX_CALLS,max_output_tokens=max_output_tokens,automatic_retries=0,
        database='isolated/synthetic.db; synthetic only, retained for audit',
        clock=dict(base=BASE_TIME.isoformat(), rule='base + fixture.day days + turn index minutes; SQLite and application datetime agree'),
        grading='subagent reviews every turn against frozen criteria; transport integrity is not semantic correctness')
    dump(output/'manifest.json',manifest)
    original_client = httpx.AsyncClient
    def recording_client(*args, **kwargs):
        return original_client(*args,**kwargs,transport=RecordingTransport(recorder))
    old_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    turns = []
    clock = ScenarioClock()
    try:
        with clock.install(database_root), patch('httpx.AsyncClient',recording_client):
            storage=Storage(database_root/'synthetic.db')
            service=create_app(storage=storage,llm=client).state.chat_service
            for alias in ('a','b'):
                card=card_for(alias)
                overrides=fixture.get('cards',{}).get(alias,{})
                if set(overrides)-{'name','archetype','bio','personality','speech_style','scenario','boundaries','relationship_pace','system_prompt','voice'}:
                    raise ValueError('Unsupported synthetic card override')
                storage.upsert_character(card|overrides,origin='builtin')
            sessions={f'{visitor}:{alias}':service.create_session(CreateSessionRequest(
                visitor_id=f"accept_{fixture['id']}_{visitor}",character_id=f'eval_{alias}'))
                for visitor in ('main','other') for alias in ('a','b')}
            for index,turn in enumerate(fixture['turns'],1):
                if recorder.stop or len(recorder.calls)>=MAX_CALLS:
                    break
                clock.set_turn(turn.get('day',0),index)
                key=f"{turn.get('visitor','main')}:{turn['character']}"
                session=sessions[key]
                if turn.get('restart_session'):
                    with storage.connect() as conn:
                        conn.execute('INSERT INTO sessions(id,visitor_id,character_id) VALUES (?,?,?)',
                            (f"fresh_{fixture['id']}_{index}",session.visitor_id,session.character_id))
                    session=service.create_session(CreateSessionRequest(visitor_id=session.visitor_id,character_id=session.character_id))
                    sessions[key]=session
                recorder.label=dict(group=fixture['id'],turn=index)
                first_call=len(recorder.calls)
                started=time.perf_counter()
                result=dict(group=fixture['id'],turn=index,**turn,session_key=key,virtual_time=clock.current.isoformat(),
                            before=snapshot(storage,service,sessions))
                try:
                    outcome=await service.sender.execute(SendMessageRequest(visitor_id=session.visitor_id,
                        session_id=session.session_id,message=turn['text'],request_key=f'accept-{index}'))
                    if outcome.postprocess:
                        await service.postprocess_runner.run(outcome.postprocess)
                    diag=json.loads(storage.get_session(session.session_id)['postprocess_diagnostics_json'])
                    response=outcome.response.model_dump(mode='json')
                    result.update(response=response,postprocess=diag,
                        integrity=turn_integrity(response,diag,recorder.calls[first_call:]),
                        after=snapshot(storage,service,sessions),
                        events=storage.list_relationship_events(session.visitor_id,session.character_id,None),
                        prompt_slots=json.loads(storage.get_session(session.session_id)['last_prompt_slots']))
                except Exception as exc:
                    result.update(integrity=False,error_type=type(exc).__name__)
                result.update(seconds=round(time.perf_counter()-started,3),http_calls=len(recorder.calls)-first_call)
                turns.append(result)
                dump(output/f'turn-{index:02}.json',result)
                print(json.dumps({k:result[k] for k in ('group','turn','integrity','seconds','http_calls')}),flush=True)
    finally:
        logging.disable(old_logging)
        dump(output/'summary.json',dict(group=fixture['id'],planned_turns=50,completed_turns=len(turns),
            intact_turns=sum(t['integrity'] for t in turns),http_calls=len(recorder.calls),
            usage={k:sum(c.get('usage',{}).get(k,0) for c in recorder.calls) for k in ('prompt_tokens','completion_tokens','total_tokens')},
            calls_missing_usage=sum('total_tokens' not in c.get('usage',{}) for c in recorder.calls),
            stopped=recorder.stop,semantic_verdict='pending independent subagent review',calls=recorder.calls))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--run',action='store_true')
    parser.add_argument('--max-output-tokens',type=int,default=MAX_OUTPUT_TOKENS)
    args=parser.parse_args()
    if not args.run:
        parser.error('Use --run to explicitly enable paid API calls')
    asyncio.run(run(args.fixture,args.output,args.max_output_tokens))
