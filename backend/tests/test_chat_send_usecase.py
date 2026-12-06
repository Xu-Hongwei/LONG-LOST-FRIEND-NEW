import asyncio
from contextlib import closing, contextmanager
import json
import sqlite3
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from campus_lite.api import create_app
from campus_lite.features.chat.send_contracts import ChatResourceNotFound, EmptyMessage
from campus_lite.llm import LlmClient
from campus_lite.schemas import ChatRequestStatus, CreateSessionRequest, SendMessageRequest
from campus_lite.storage import Storage
from campus_lite.storage_parts.chat_requests import ChatRequestConflict
from test_support import OfflineTestCase


class ChatSendUsecaseTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.test_root / 'send.db')
        self.llm = LlmClient()
        self.app = create_app(storage=self.storage, llm=self.llm)
        self.service = self.app.state.chat_service
        self.sender = self.service.sender
        self.session = self.service.create_session(CreateSessionRequest(visitor_id='owner', character_id='lin_wanzhi'))

    def payload(self, **changes):
        return SendMessageRequest(**dict(visitor_id=self.session.visitor_id,
            session_id=self.session.session_id, message='hello', request_key='one') | changes)

    def committed_receipt(self):
        # Separate connection proves the result is visible beyond the transaction.
        with closing(sqlite3.connect(self.storage.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            return dict(conn.execute('SELECT * FROM chat_requests WHERE request_key=?', ('one',)).fetchone())

    def test_usecase_returns_committed_task_and_replay_has_no_task(self):
        async def scenario():
            async def complete(*args):
                self.assertIsNone(self.storage._transaction_connection.get())
                self.assertEqual(self.committed_receipt()['status'], 'processing')
                return 'reply'
            with patch.object(self.llm, 'chat_complete', complete), patch.object(self.service.postprocess, 'run', new_callable=AsyncMock) as run:
                outcome = await self.sender.execute(self.payload())
                receipt = self.committed_receipt()
                self.assertEqual(receipt['status'], 'succeeded')
                self.assertEqual(json.loads(receipt['response_json']), outcome.response.model_dump(mode='json'))
                self.assertEqual(outcome.postprocess.assistant_message_id, outcome.response.message.id)
                self.assertEqual(outcome.postprocess.user_message_id, receipt['user_message_id'])
                replay = await self.sender.execute(self.payload())
                self.assertEqual(replay.response, outcome.response)
                self.assertIsNone(replay.postprocess)
                self.assertFalse(run.called)
        asyncio.run(scenario())

    def test_usecase_has_domain_errors_and_typed_pending_result(self):
        async def scenario():
            with self.assertRaises(EmptyMessage):
                await self.sender.execute(self.payload(message='  '))
            with self.assertRaises(ChatResourceNotFound):
                await self.sender.execute(self.payload(visitor_id='other'))
            self.storage.claim_chat_request(self.session.visitor_id, self.session.session_id, 'one', 'hello')
            outcome = await self.sender.execute(self.payload())
            self.assertIsInstance(outcome.response, ChatRequestStatus)
            self.assertEqual(outcome.response.status, 'processing')
            self.assertIsNone(outcome.postprocess)
            with self.assertRaises(ChatRequestConflict):
                await self.sender.execute(self.payload(message='changed'))
        asyncio.run(scenario())

    def test_transaction_exit_failure_never_registers_background_work(self):
        async def scenario():
            original = self.storage.transaction
            @contextmanager
            def fail_completion_commit():
                with original() as conn:
                    yield conn
                    if conn.execute("SELECT 1 FROM chat_requests WHERE status='succeeded'").fetchone():
                        raise RuntimeError('commit rejected')
            class Queue:
                def add_task(queue, *args):
                    self.fail('Uncommitted job was registered')
            before = len(self.storage.session_messages(self.session.session_id))
            with patch.object(self.storage, 'transaction', fail_completion_commit):
                with self.assertRaisesRegex(RuntimeError, 'commit rejected'):
                    await self.service.send_message(self.payload(), Queue())
            receipt = self.committed_receipt()
            self.assertEqual(receipt['status'], 'failed')
            self.assertIsNone(receipt['assistant_message_id'])
            self.assertEqual(receipt['postprocess_status'], 'none')
            self.assertEqual(len(self.storage.session_messages(self.session.session_id)), before + 1)
        asyncio.run(scenario())

    def test_registration_failure_preserves_success_and_records_separate_failure(self):
        async def scenario():
            class RejectQueue:
                calls = 0
                def add_task(queue, runner, task):
                    queue.calls += 1
                    self.assertEqual(self.committed_receipt()['status'], 'succeeded')
                    self.assertIsNone(self.storage._transaction_connection.get())
                    raise RuntimeError('private scheduler message')
            queue = RejectQueue()
            with self.assertLogs('campus_lite.features.chat.send_http', level='ERROR'):
                response = await self.service.send_message(self.payload(), queue)
            replay = await self.service.send_message(self.payload(), queue)
            self.assertEqual(queue.calls, 1)
            self.assertEqual(response, replay)
            receipt = self.committed_receipt()
            self.assertEqual(receipt['status'], 'succeeded')
            self.assertEqual(receipt['postprocess_status'], 'failed')
            self.assertEqual(json.loads(receipt['response_json']), response.model_dump(mode='json'))
            diagnostics = json.loads(self.storage.get_session(self.session.session_id)['postprocess_diagnostics_json'])
            self.assertEqual(diagnostics['reason'], 'registration_failed')
            self.assertEqual(diagnostics['error_type'], 'RuntimeError')
            self.assertNotIn('private scheduler message', json.dumps(diagnostics))
        asyncio.run(scenario())

    def test_registration_failure_recording_error_does_not_roll_back_success(self):
        async def scenario():
            class RejectQueue:
                def add_task(queue, *args):
                    raise RuntimeError('queue unavailable')
            write = self.storage.set_postprocess_diagnostics
            def fail_diagnostic(session, value):
                if value.get('reason') == 'registration_failed':
                    raise OSError('disk unavailable')
                return write(session, value)
            with patch.object(self.storage, 'set_postprocess_diagnostics', fail_diagnostic):
                with self.assertLogs('campus_lite.features.chat.send_http', level='ERROR'):
                    with self.assertRaises(OSError):
                        await self.service.send_message(self.payload(), RejectQueue())
            receipt = self.committed_receipt()
            self.assertEqual((receipt['status'], receipt['postprocess_status']), ('succeeded', 'queued'))
            replay = await self.sender.execute(self.payload())
            self.assertIsNone(replay.postprocess)
            self.assertEqual(replay.response.message.id, receipt['assistant_message_id'])
        asyncio.run(scenario())

    def test_named_task_runner_preserves_finish_failure_and_cancel_states(self):
        async def scenario():
            outcome = await self.sender.execute(self.payload())
            task = outcome.postprocess
            for failure, status in [(None, 'finished'), (RuntimeError('fail'), 'failed'), (asyncio.CancelledError(), 'interrupted')]:
                with self.subTest(status=status), patch.object(self.service.postprocess, 'run', new_callable=AsyncMock) as run:
                    run.side_effect = failure
                    if isinstance(failure, asyncio.CancelledError):
                        with self.assertRaises(asyncio.CancelledError):
                            await self.service.postprocess_runner.run(task)
                    elif failure:
                        with self.assertLogs('campus_lite.features.chat.send', level='ERROR'):
                            await self.service.postprocess_runner.run(task)
                    else:
                        await self.service.postprocess_runner.run(task)
                    self.assertEqual(run.call_args.args, ())
                    self.assertEqual(run.call_args.kwargs['user_message_id'], task.user_message_id)
                    self.assertEqual(run.call_args.kwargs['recent'], task.recent)
                    receipt = self.committed_receipt()
                    self.assertEqual(receipt['postprocess_status'], status)
                    self.assertEqual(receipt['status'], 'succeeded')
        asyncio.run(scenario())

    def test_http_validation_and_failed_status_contract(self):
        with TestClient(self.app) as client:
            for changes, status, detail in [({'message': '  '}, 400, 'Message is empty'),
                    ({'visitor_id': 'other'}, 404, 'Session not found'),
                    ({'session_id': 'missing'}, 404, 'Session not found')]:
                result = client.post('/api/chat/send', json=self.payload(**changes).model_dump())
                self.assertEqual((result.status_code, result.json()['detail']), (status, detail))
            row, _ = self.storage.claim_chat_request(self.session.visitor_id, self.session.session_id, 'one', 'hello')
            self.storage.stop_chat_request(self.session.session_id, 'one', row['attempt_id'], 'failed')
            result = client.post('/api/chat/send', json=self.payload().model_dump())
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json(), {'request_key': 'one', 'status': 'failed',
                'attempt_id': row['attempt_id'], 'postprocess_status': 'none', 'response': None})

    def test_send_preserves_history_roles_without_repeating_current_message(self):
        async def scenario():
            self.storage.add_message(self.session.session_id, self.session.visitor_id, self.session.character_id, 'user', '上次的约定')
            self.storage.add_message(self.session.session_id, self.session.visitor_id, self.session.character_id, 'assistant', '一起去看展')
            with patch.object(self.llm, 'chat_complete', new_callable=AsyncMock, return_value='好的') as complete:
                await self.sender.execute(self.payload(message='就按那个约定'))
            messages = complete.call_args.args[0]
            self.assertEqual(messages[-3:], [
                dict(role='user', content='上次的约定'),
                dict(role='assistant', content='一起去看展'),
                dict(role='user', content='就按那个约定'),
            ])
            self.assertNotIn('就按那个约定', messages[0]['content'])
            self.assertEqual(sum(m['content'] == '就按那个约定' for m in messages), 1)
        asyncio.run(scenario())

    def test_oversize_message_returns_400_without_model_call_or_message_write(self):
        before = self.storage.session_messages(self.session.session_id)
        with TestClient(self.app) as client, patch.object(self.llm, 'chat_complete', new_callable=AsyncMock) as complete, \
                patch.object(self.llm, 'embed_texts', new_callable=AsyncMock) as embed:
            response = client.post('/api/chat/send', json=self.payload(message='字' * 4000).model_dump())
        self.assertEqual(response.status_code, 400)
        self.assertIn('预算', response.json()['detail'])
        self.assertEqual(self.storage.session_messages(self.session.session_id), before)
        self.assertFalse(complete.called)
        self.assertFalse(embed.called)
