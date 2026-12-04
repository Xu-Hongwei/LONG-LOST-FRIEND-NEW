import asyncio
from unittest.mock import patch

from fastapi import BackgroundTasks, HTTPException
from fastapi.testclient import TestClient

from campus_lite.api import create_app
from campus_lite.llm import LlmClient
from campus_lite.schemas import SendMessageRequest
from campus_lite.storage import Storage
from campus_lite.storage_parts.chat_requests import ChatRequestConflict
from test_support import OfflineTestCase


class ChatRequestsTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.test_root / 'chat.db')
        self.llm = LlmClient()
        self.app = create_app(storage=self.storage, llm=self.llm)
        self.service = self.app.state.chat_service
        from campus_lite.schemas import CreateSessionRequest
        self.session = self.service.create_session(CreateSessionRequest(visitor_id='owner', character_id='lin_wanzhi'))

    def payload(self, key='one', text='hello', **kwargs):
        return SendMessageRequest(visitor_id=self.session.visitor_id, session_id=self.session.session_id, message=text, request_key=key, **kwargs)

    def users(self):
        return [m for m in self.storage.session_messages(self.session.session_id) if m['role'] == 'user']

    def test_duplicate_and_http_query_are_owner_scoped(self):
        with TestClient(self.app) as client:
            body = self.payload().model_dump()
            first = client.post('/api/chat/send', json=body)
            second = client.post('/api/chat/send', json=body)
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json(), second.json())
            self.assertEqual(len(self.users()), 1)
            url = f'/api/sessions/{self.session.session_id}/requests/one'
            self.assertEqual(client.get(url, params={'visitor_id': 'other'}).status_code, 404)
            status = client.get(url, params={'visitor_id': self.session.visitor_id}).json()
            self.assertEqual(status['status'], 'succeeded')
            self.assertEqual(status['response'], first.json())
            self.assertEqual(client.post('/api/chat/send', json={**body, 'message': 'changed'}).status_code, 409)

    def test_concurrent_same_key_replays_and_other_key_conflicts(self):
        async def scenario():
            entered, release = asyncio.Event(), asyncio.Event()
            calls = []
            async def generate(*args):
                calls.append(1); entered.set(); await release.wait(); return 'reply'
            with patch.object(self.llm, 'chat_complete', generate):
                first_bg, duplicate_bg = BackgroundTasks(), BackgroundTasks()
                first = asyncio.create_task(self.service.send_message(self.payload(), first_bg))
                await asyncio.wait_for(entered.wait(), 2)
                duplicate = await self.service.send_message(self.payload(), duplicate_bg)
                self.assertEqual(duplicate.status, 'processing')
                with self.assertRaises(HTTPException) as conflict:
                    await self.service.send_message(self.payload('two'), BackgroundTasks())
                self.assertEqual(conflict.exception.status_code, 409)
                release.set(); result = await first
                replay = await self.service.send_message(self.payload(), duplicate_bg)
                self.assertEqual(result, replay)
                self.assertEqual(len(first_bg.tasks), 1)
                self.assertEqual(len(duplicate_bg.tasks), 0)
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(self.users()), 1)
        asyncio.run(scenario())

    def test_different_sessions_can_generate_concurrently(self):
        async def scenario():
            from campus_lite.schemas import CreateSessionRequest
            other = self.service.create_session(CreateSessionRequest(visitor_id=self.session.visitor_id, character_id='gu_yao'))
            entered, release = asyncio.Event(), asyncio.Event()
            calls = []
            async def generate(*args):
                calls.append(1)
                if len(calls) == 2: entered.set()
                await release.wait(); return 'reply'
            with patch.object(self.llm, 'chat_complete', generate):
                jobs = [asyncio.create_task(self.service.send_message(p, BackgroundTasks())) for p in
                        (self.payload(), self.payload().model_copy(update={'session_id': other.session_id}))]
                await asyncio.wait_for(entered.wait(), 2)
                release.set(); await asyncio.gather(*jobs)
        asyncio.run(scenario())

    def test_failure_after_user_write_retries_same_user_message(self):
        async def scenario():
            with patch.object(self.llm, 'embed_texts', side_effect=RuntimeError('offline failure')):
                with self.assertRaises(RuntimeError):
                    await self.service.send_message(self.payload(), BackgroundTasks())
            status = self.service.request_status(self.session.visitor_id, self.session.session_id, 'one')
            self.assertEqual(status['status'], 'failed')
            result = await self.service.send_message(self.payload(retry_attempt=status['attempt_id']), BackgroundTasks())
            self.assertEqual(result.message.role, 'assistant')
            self.assertEqual(len(self.users()), 1)
        asyncio.run(scenario())

    def test_completion_failure_rolls_back_reply_and_receipt_together(self):
        async def scenario():
            before = len(self.storage.session_messages(self.session.session_id))
            background = BackgroundTasks()
            with patch.object(self.storage, 'complete_chat_request', side_effect=RuntimeError('commit failure')):
                with self.assertRaises(RuntimeError):
                    await self.service.send_message(self.payload(), background)
            self.assertEqual(background.tasks, [])
            self.assertEqual(len(self.storage.session_messages(self.session.session_id)), before + 1)
            self.assertEqual(self.service.request_status(self.session.visitor_id, self.session.session_id, 'one')['status'], 'failed')
        asyncio.run(scenario())

    def test_cancel_restart_and_stale_attempt_do_not_publish(self):
        async def scenario():
            entered = asyncio.Event()
            async def generate(*args):
                entered.set(); await asyncio.Event().wait()
            with patch.object(self.llm, 'chat_complete', generate):
                task = asyncio.create_task(self.service.send_message(self.payload(), BackgroundTasks()))
                await asyncio.wait_for(entered.wait(), 2); task.cancel()
                with self.assertRaises(asyncio.CancelledError): await task
            old = self.service.request_status(self.session.visitor_id, self.session.session_id, 'one')
            self.assertEqual(old['status'], 'interrupted')
            new, claimed = self.storage.claim_chat_request(self.session.visitor_id, self.session.session_id, 'one', 'hello', old['attempt_id'])
            self.assertTrue(claimed)
            with self.assertRaises(ChatRequestConflict):
                self.storage.check_chat_attempt(self.session.session_id, 'one', old['attempt_id'])
            with TestClient(self.app):
                self.assertEqual(self.service.request_status(self.session.visitor_id, self.session.session_id, 'one')['status'], 'interrupted')
            self.assertEqual(len(self.users()), 1)
        asyncio.run(scenario())

    def test_restart_marks_postprocess_interrupted_and_keeps_reply(self):
        result = asyncio.run(self.service.send_message(self.payload(), BackgroundTasks()))
        with TestClient(self.app):
            state = self.service.request_status(self.session.visitor_id, self.session.session_id, 'one')
            self.assertEqual(state['status'], 'succeeded')
            self.assertEqual(state['postprocess_status'], 'interrupted')
            self.assertEqual(state['response']['message']['id'], result.message.id)
            pane = self.storage.get_session(self.session.session_id)
            import json
            self.assertEqual(json.loads(pane['postprocess_diagnostics_json'])['status'], 'interrupted')

    def test_legacy_request_and_schema_upgrade_preserve_messages(self):
        asyncio.run(self.service.send_message(self.payload().model_copy(update={'request_key': None}), BackgroundTasks()))
        before = self.storage.session_messages(self.session.session_id)
        with self.storage.connect() as conn:
            conn.execute('DROP TABLE chat_requests')
            conn.execute('DELETE FROM schema_migrations WHERE version=5')
        reopened = Storage(self.storage.db_path)
        self.assertEqual(reopened.session_messages(self.session.session_id), before)
        with reopened.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM schema_migrations WHERE version=5').fetchone()[0], 1)

    def test_processing_http_contract_and_claim_rollback(self):
        with TestClient(self.app) as client:
            row, _ = self.storage.claim_chat_request(self.session.visitor_id, self.session.session_id, 'one', 'hello')
            response = client.post('/api/chat/send', json=self.payload().model_dump())
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()['attempt_id'], row['attempt_id'])
            self.assertEqual(len(self.users()), 1)
        with self.assertRaises(RuntimeError):
            with self.storage.transaction():
                self.storage.interrupt_chat_requests()
                self.storage.claim_chat_request(self.session.visitor_id, self.session.session_id, 'rollback', 'new')
                raise RuntimeError('rollback')
        self.assertIsNone(self.storage.chat_request(self.session.visitor_id, self.session.session_id, 'rollback'))
        self.assertEqual(len(self.users()), 1)

    def test_old_failed_turn_cannot_be_retried_after_a_new_turn(self):
        first, _ = self.storage.claim_chat_request(self.session.visitor_id, self.session.session_id, 'one', 'hello')
        self.storage.stop_chat_request(self.session.session_id, 'one', first['attempt_id'], 'failed')
        asyncio.run(self.service.send_message(self.payload('two'), BackgroundTasks()))
        with self.assertRaises(ChatRequestConflict):
            self.storage.claim_chat_request(self.session.visitor_id, self.session.session_id, 'one', 'hello', first['attempt_id'])
