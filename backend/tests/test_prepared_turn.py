"""One interpretation must survive reply generation and guarded persistence."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

from campus_lite.api import create_app
from campus_lite.llm import LlmClient
from campus_lite.llm_parts.results import ModelResult
from campus_lite.features.relationship.turn import PreparedTurn
from campus_lite.schemas import CreateSessionRequest, SendMessageRequest
from campus_lite.storage import Storage
from campus_lite.storage_parts.chat_requests import ChatRequestConflict
from test_support import OfflineTestCase


STATE = dict(mood='平静', focus='听清用户的更正', energy=.4, resonance_delta=0, evidence='用户明确表达')


class PreparedTurnTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.store = Storage(self.test_root / 'turn.db')
        self.llm = LlmClient()
        self.llm.provider = {'name': 'test'}
        self.service = create_app(storage=self.store, llm=self.llm).state.chat_service
        self.session = self.service.create_session(CreateSessionRequest(visitor_id='synthetic', character_id='lin_wanzhi'))
        self.card = self.service.characters.get(self.session.character_id)

    def test_prepare_has_no_current_reply_and_preserves_partial_failure(self):
        async def scenario():
            complete = AsyncMock(return_value=json.dumps(dict(state=STATE, bond=[], memories='invalid')))
            with patch.object(self.llm, 'chat_complete', complete):
                results = await self.llm.prepare_turn_result(self.card, {}, {}, [], '我是用户', [], {'memories': []})
            self.assertIsNotNone(results['memory'].error)
            self.assertIsNone(results['bond'].error)
            self.assertEqual(results['state'].value, STATE)
            payload = json.loads(complete.call_args.args[0][1]['content'])
            self.assertEqual(payload['current_user_message'], '我是用户')
            self.assertNotIn('assistant_reply', payload)
            self.assertTrue(complete.call_args.kwargs['require_complete'])
            self.assertEqual(complete.call_args.kwargs['max_tokens'], 4096)
        asyncio.run(scenario())

    def test_bad_envelope_and_truncation_fail_all_stages(self):
        async def scenario():
            for body in ('[]', '{"memories": []'):
                with patch.object(self.llm, 'chat_complete', AsyncMock(return_value=body)):
                    results = await self.llm.prepare_turn_result(self.card, {}, {}, [], 'hello', [], {})
                self.assertTrue(all(result.error for result in results.values()))
        asyncio.run(scenario())

    def test_shared_result_is_used_once_and_reply_is_never_user_evidence(self):
        async def scenario():
            text = '我住在泉州。'
            memory = dict(operation='add', memory_type='stable_user_info', memory_scope='global', subject='user',
                          content=text, evidence_text=text, confidence=.98, importance=.9)
            prepared = AsyncMock(return_value=dict(memory=ModelResult([memory]), state=ModelResult(STATE), bond=ModelResult([])))
            payload = SendMessageRequest(visitor_id=self.session.visitor_id, session_id=self.session.session_id,
                                         message=text, request_key='once')
            with patch.object(self.llm, 'prepare_turn_result', prepared), \
                 patch.object(self.llm, 'chat_complete', AsyncMock(return_value='你已经搬去了北京。')), \
                 patch.object(self.llm, 'embed_texts_result', AsyncMock(return_value=ModelResult([]))), \
                 patch.object(self.llm, 'extract_memories_result', side_effect=AssertionError('reanalyzed')), \
                 patch.object(self.llm, 'score_character_state_result', side_effect=AssertionError('reanalyzed')), \
                 patch.object(self.llm, 'extract_relationship_events_result', side_effect=AssertionError('reanalyzed')):
                outcome = await self.service.sender.execute(payload)
                self.assertFalse(self.service.memory.list_memories(self.session.session_id))
                slot = next(s for s in outcome.response.prompt_slots if s.key == 'turn.interpretation')
                self.assertTrue(slot.included)
                self.assertIn(text, slot.content)
                await self.service.postprocess_runner.run(outcome.postprocess)
                await self.service.postprocess_runner.run(outcome.postprocess)
                replay = await self.service.sender.execute(payload)
            self.assertIsNone(replay.postprocess)
            self.assertEqual(prepared.await_count, 1)
            memories = self.service.memory.list_memories(self.session.session_id)
            self.assertEqual([m.content for m in memories], [text])
            diag = json.loads(self.store.get_session(self.session.session_id)['postprocess_diagnostics_json'])
            self.assertEqual(diag['analysis_source'], 'prepared_turn')
            self.assertEqual(diag['status'], 'succeeded')
        asyncio.run(scenario())

    def test_source_mismatch_cannot_write(self):
        async def scenario():
            prepared = PreparedTurn('different-session', 'source', 'hello', {},
                                    ModelResult([]), ModelResult(STATE), ModelResult([]))
            with self.assertRaisesRegex(ValueError, 'source mismatch'):
                await self.service.postprocess.run(self.session.visitor_id, self.session.session_id,
                    'source', self.card.id, 'hello', 'reply', [], [], prepared_turn=prepared)
        asyncio.run(scenario())

    def test_response_projection_excludes_unsupported_events_and_paraphrases(self):
        accepted = dict(event_type='repair', stance='assertion', target='current_relationship',
                        boundary_fit='consistent', evidence_grade='explicit', evidence_text='我接受这次调整')
        memory = dict(memory_type='open_thread', operation='add', content='用户已把便利贴夹好了',
                      evidence_text='请写便利贴')
        prepared = PreparedTurn('s', 'm', '我接受这次调整，请写便利贴', {}, ModelResult([memory]), ModelResult(STATE),
            ModelResult([accepted, dict(accepted, event_type='trust_signal', stance='hypothetical')]))
        context = prepared.response_context()
        self.assertIn('"type": "repair"', context)
        self.assertNotIn('trust_signal', context)
        self.assertNotIn('用户已把便利贴夹好了', context)

    def test_cancelled_preparation_does_not_commit_reply_or_memory(self):
        async def scenario():
            with patch.object(self.llm, 'prepare_turn_result', side_effect=asyncio.CancelledError), \
                 patch.object(self.llm, 'embed_texts_result', AsyncMock(return_value=ModelResult([]))):
                with self.assertRaises(asyncio.CancelledError):
                    await self.service.sender.execute(SendMessageRequest(visitor_id=self.session.visitor_id,
                        session_id=self.session.session_id, message='hello', request_key='cancel'))
            receipt = self.store.chat_request(self.session.visitor_id, self.session.session_id, 'cancel')
            self.assertEqual(receipt['status'], 'interrupted')
            self.assertIsNone(receipt['assistant_message_id'])
            self.assertFalse(self.service.memory.list_memories(self.session.session_id))
        asyncio.run(scenario())

    def test_pre_reply_snapshot_cannot_overwrite_a_later_manual_edit(self):
        async def scenario():
            owner, sid, cid = self.session.visitor_id, self.session.session_id, self.card.id
            old = self.store.add_memory(owner, sid, cid, 'stable_user_info', '住在泉州', .95, None,
                                        memory_scope='global', subject='user')
            text = '纠正一下，我现在住佛山。'
            item = dict(operation='replace', target_memory_id=old, memory_type='stable_user_info',
                        memory_scope='global', subject='user', content='住在佛山', evidence_text=text,
                        confidence=.95, importance=.8)
            async def reply(*args, **kwargs):
                self.store.update_memory_item(old, owner, cid, sid, content='人工确认住在厦门')
                return '理解你刚才的更正。'
            prepared = dict(memory=ModelResult([item]), state=ModelResult(STATE), bond=ModelResult([]))
            with patch.object(self.llm, 'prepare_turn_result', AsyncMock(return_value=prepared)), \
                 patch.object(self.llm, 'chat_complete', reply), \
                 patch.object(self.llm, 'embed_texts_result', AsyncMock(return_value=ModelResult([]))):
                outcome = await self.service.sender.execute(SendMessageRequest(visitor_id=owner,
                    session_id=sid, message=text, request_key='stale'))
                await self.service.postprocess_runner.run(outcome.postprocess)
            row = next(m for m in self.service.memory.list_memories(sid) if m.id == old)
            self.assertEqual(row.content, '人工确认住在厦门')
            diag = json.loads(self.store.get_session(sid)['postprocess_diagnostics_json'])
            self.assertEqual(diag['stages']['memory']['status'], 'failed')
            self.assertIn('stale_or_unknown_target', diag['stages']['memory']['rejected_reasons'])
            self.assertEqual(diag['stages']['bond']['status'], 'succeeded')
        asyncio.run(scenario())

    def test_failed_prepared_memory_is_not_reanalyzed_or_reported_as_success(self):
        async def scenario():
            sid, owner = self.session.session_id, self.session.visitor_id
            source = self.store.add_message(sid, owner, self.card.id, 'user', '你好')
            prepared = PreparedTurn(sid, source, '你好', {}, ModelResult([], error='AnalysisFormatError'),
                                    ModelResult(STATE), ModelResult([]))
            with patch.object(self.llm, 'extract_memories_result', side_effect=AssertionError('reanalyzed')):
                await self.service.postprocess.run(owner, sid, source, self.card.id, '你好', '你好', [], [],
                                                   prepared_turn=prepared)
            diag = json.loads(self.store.get_session(sid)['postprocess_diagnostics_json'])
            self.assertEqual(diag['status'], 'partial')
            self.assertEqual(diag['stages']['memory']['error_type'], 'AnalysisFormatError')
            self.assertEqual(diag['stages']['state']['status'], 'succeeded')
        asyncio.run(scenario())

    def test_next_turn_cannot_analyze_before_previous_writes_finish(self):
        async def scenario():
            prepared = dict(memory=ModelResult([]), state=ModelResult(STATE), bond=ModelResult([]))
            payload = dict(visitor_id=self.session.visitor_id, session_id=self.session.session_id, message='你好')
            with patch.object(self.llm, 'prepare_turn_result', AsyncMock(return_value=prepared)) as analyze, \
                 patch.object(self.llm, 'chat_complete', AsyncMock(return_value='你好')), \
                 patch.object(self.llm, 'embed_texts_result', AsyncMock(return_value=ModelResult([]))):
                first = await self.service.sender.execute(SendMessageRequest(**payload, request_key='first'))
                # Receipt replay is still available while its writes are queued.
                self.assertIsNone((await self.service.sender.execute(SendMessageRequest(**payload, request_key='first'))).postprocess)
                with self.assertRaisesRegex(ChatRequestConflict, '仍在更新'):
                    await self.service.sender.execute(SendMessageRequest(**payload, request_key='second'))
                self.assertEqual(analyze.await_count, 1)
                self.assertIsNone(self.store.chat_request(self.session.visitor_id, self.session.session_id, 'second'))
                await self.service.postprocess_runner.run(first.postprocess)
                second = await self.service.sender.execute(SendMessageRequest(**payload, request_key='second'))
                self.assertEqual(analyze.await_count, 2)
                await self.service.postprocess_runner.run(second.postprocess)
        asyncio.run(scenario())

    def test_runner_failure_releases_pending_pane_without_losing_saved_reply(self):
        async def scenario():
            prepared = dict(memory=ModelResult([]), state=ModelResult(STATE), bond=ModelResult([]))
            owner, sid = self.session.visitor_id, self.session.session_id
            cases = [('queued', asyncio.CancelledError), ('running', asyncio.CancelledError), ('queued', RuntimeError)]
            with patch.object(self.llm, 'prepare_turn_result', AsyncMock(return_value=prepared)), \
                 patch.object(self.llm, 'chat_complete', AsyncMock(return_value='已收到你的消息。')), \
                 patch.object(self.llm, 'embed_texts_result', AsyncMock(return_value=ModelResult([]))):
                for index, (phase, failure) in enumerate(cases):
                    with self.subTest(phase=phase, failure=failure):
                        key = f'runner-failure-{index}'
                        outcome = await self.service.sender.execute(SendMessageRequest(
                            visitor_id=owner, session_id=sid, message='你好', request_key=key))
                        if phase == 'running':
                            self.store.set_postprocess_diagnostics(sid, dict(status='running',
                                user_message_id=outcome.postprocess.user_message_id,
                                stages=dict(memory=dict(status='succeeded', changed_count=1), state=dict(status='running'))))
                        with patch.object(self.service.postprocess, 'run', AsyncMock(side_effect=failure)):
                            if failure is asyncio.CancelledError:
                                with self.assertRaises(asyncio.CancelledError):
                                    await self.service.postprocess_runner.run(outcome.postprocess)
                            else:
                                await self.service.postprocess_runner.run(outcome.postprocess)
                        expected = 'interrupted' if failure is asyncio.CancelledError else 'failed'
                        receipt = self.store.chat_request(owner, sid, key)
                        self.assertEqual(receipt['status'], 'succeeded')
                        self.assertEqual(receipt['postprocess_status'], expected)
                        diag = json.loads(self.store.get_session(sid)['postprocess_diagnostics_json'])
                        self.assertEqual(diag['status'], expected)
                        if phase == 'running':
                            self.assertEqual(diag['stages']['memory']['status'], 'succeeded')
                            self.assertEqual(diag['stages']['state']['status'], expected)
                        self.assertIsNotNone(self.store.get_message(receipt['assistant_message_id']))
                        self.store.interrupt_chat_requests()
                        self.assertEqual(json.loads(self.store.get_session(sid)['postprocess_diagnostics_json'])['status'], expected)
                next_turn = await self.service.sender.execute(SendMessageRequest(
                    visitor_id=owner, session_id=sid, message='下一条', request_key='after-runner-failure'))
                self.service.postprocess_runner.registration_failed(outcome.postprocess, 'LateRegistrationFailure')
                latest = json.loads(self.store.get_session(sid)['postprocess_diagnostics_json'])
                self.assertEqual(latest['user_message_id'], next_turn.postprocess.user_message_id)
                self.assertEqual(latest['status'], 'queued')
                await self.service.postprocess_runner.run(next_turn.postprocess)
        asyncio.run(scenario())
