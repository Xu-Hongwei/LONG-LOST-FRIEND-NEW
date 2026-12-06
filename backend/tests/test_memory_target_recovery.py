"""Recovery binds IDs only, retaining evidence, isolation and revision guards."""
import asyncio
import json
from unittest.mock import patch

from campus_lite.api import create_app
from campus_lite.llm import LlmClient
from campus_lite.llm_parts.memory_targets import bind_targets
from campus_lite.llm_parts.parsing import AnalysisFormatError
from campus_lite.schemas import CreateSessionRequest
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class MemoryTargetRecoveryTest(OfflineTestCase):
    def test_bindings_cannot_rewrite_changes_or_select_unknown_targets(self):
        changes = [dict(operation='replace', memory_type='stable_user_info', content='新内容', evidence_text='原文')]
        context = {'memories': [dict(id='old', memory_type='stable_user_info')]}
        resolved = bind_targets('[{"index":0,"target_memory_id":"old","content":"篡改"}]', changes, context)
        self.assertEqual(resolved, [dict(changes[0], target_memory_id='old')])
        self.assertNotIn('target_memory_id', changes[0])
        for payload in [None, [None], [{'index': True, 'target_memory_id': 'old'}],
                        [{'index': 0, 'target_memory_id': 'foreign'}],
                        [{'index': 1, 'target_memory_id': 'old'}],
                        [{'index': 0, 'target_memory_id': 'old'}] * 2]:
            with self.subTest(payload=payload), self.assertRaises(AnalysisFormatError):
                bind_targets(json.dumps(payload), changes, context)
        self.assertEqual(bind_targets('[{"index":0,"target_memory_id":null}]', changes, context), changes)

    def test_recovery_is_bounded_and_all_writer_guards_still_apply(self):
        async def scenario():
            for mode in ('success', 'ambiguous', 'malformed', 'stale', 'ungrounded', 'supplied_unknown', 'mixed'):
                with self.subTest(mode=mode):
                    store = Storage(self.test_root / f'{mode}.db')
                    client = LlmClient()
                    client.provider = {'name': 'offline'}
                    service = create_app(storage=store, llm=client).state.chat_service
                    session = service.create_session(CreateSessionRequest(visitor_id='synthetic', character_id='lin_wanzhi'))
                    owner, sid, char = session.visitor_id, session.session_id, session.character_id
                    old = store.add_memory(owner, sid, char, 'stable_user_info', '用户现居泉州', .95, None,
                                           subject='user', memory_scope='global')
                    text = '我现在住佛山，泉州是以前住过的地方'
                    source = store.add_message(sid, owner, char, 'user', text)
                    item = dict(operation='replace', memory_type='stable_user_info', content='用户现居佛山',
                                confidence=.95, importance=.8, subject='user', memory_scope='global',
                                evidence_text='伪造证据' if mode == 'ungrounded' else text)
                    if mode == 'supplied_unknown':
                        item['target_memory_id'] = 'unknown'
                    changes = [item]
                    if mode == 'mixed':
                        changes.append(dict(memory_type='recent_emotion', content='短暂平静', confidence=.6, importance=.5))
                    calls = []
                    async def complete(messages, **kwargs):
                        calls.append((messages, kwargs))
                        if len(calls) == 1:
                            return json.dumps(changes)
                        if len(calls) == 2 and mode != 'supplied_unknown':
                            if mode == 'stale':
                                store.update_memory_item(old, owner, char, sid, content='人工确认现居厦门')
                            if mode == 'malformed':
                                return 'broken JSON'
                            return json.dumps([dict(index=0, target_memory_id=None if mode in ('ambiguous', 'mixed') else old)])
                        if len(calls) == (3 if mode != 'supplied_unknown' else 2):
                            return json.dumps(dict(mood='平静', focus='当前问题', energy=.4, resonance_delta=0, evidence='普通纠正'))
                        return '{"events": []}'
                    with patch.object(client, 'chat_complete', side_effect=complete), patch.object(client, 'embed_texts', return_value=[]):
                        await service.postprocess.run(owner, sid, source, char, text, '明白，你现在住佛山。', [], [])
                        # Re-entering the same source must never replay writes or recovery calls.
                        await service.postprocess.run(owner, sid, source, char, text, '明白。', [], [])
                    self.assertEqual(len(calls), 3 if mode == 'supplied_unknown' else 4)
                    diag = json.loads(store.get_session(sid)['postprocess_diagnostics_json'])
                    memory = diag['stages']['memory']
                    row = next(m for m in service.memory.list_memories(sid) if m.id == old)
                    if mode == 'success':
                        self.assertEqual(row.content, '用户现居佛山')
                        self.assertEqual(row.revision, 2)
                        self.assertEqual(memory['target_recovery']['resolved_count'], 1)
                        self.assertEqual(memory['status'], 'succeeded')
                    else:
                        self.assertEqual(row.content, '人工确认现居厦门' if mode == 'stale' else '用户现居泉州')
                        self.assertEqual(memory['status'], 'partial' if mode == 'mixed' else 'failed')
                        self.assertEqual(diag['status'], 'partial')
                        self.assertEqual(memory['unresolved_count'], 1)
                    if mode != 'supplied_unknown':
                        self.assertTrue(calls[1][1]['require_complete'])
        asyncio.run(scenario())
