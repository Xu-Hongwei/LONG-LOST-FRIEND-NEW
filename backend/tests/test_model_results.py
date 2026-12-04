import asyncio
import json
from unittest.mock import patch

import httpx
from fastapi import BackgroundTasks

from campus_lite.api import create_app
from campus_lite.characters import CharacterStore
from campus_lite.llm import LlmClient
from campus_lite.llm_parts.results import ModelResult, model_result
from campus_lite.schemas import CreateSessionRequest, SendMessageRequest
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class ModelResultsTest(OfflineTestCase):
    def client(self):
        client = LlmClient()
        client.provider = {'name': 'test', 'model': 'test', 'api_key': 'fake', 'base_url': 'http://test', 'timeout_ms': 1000}
        return client

    def test_failure_then_empty_success_has_independent_diagnostics(self):
        async def scenario():
            client = self.client()
            with patch.object(client, 'chat_complete', side_effect=[TimeoutError('offline'), '[]']):
                failed = await model_result(client, 'extract_memories', 'one', 'reply')
                succeeded = await model_result(client, 'extract_memories', 'two', 'reply')
            self.assertEqual(failed.error, 'TimeoutError')
            self.assertEqual(failed.value, [])
            self.assertIsNone(succeeded.error)
            self.assertEqual(succeeded.value, [])
            self.assertFalse(hasattr(client, 'last_chat_error'))
        asyncio.run(scenario())

    def test_embedding_http_results_do_not_share_error_state(self):
        async def scenario():
            client = self.client()
            client.embedding_provider = dict(client.provider)
            failed, release = asyncio.Event(), asyncio.Event()
            async def handler(request):
                if json.loads(request.content)['input'] == ['bad']:
                    failed.set()
                    return httpx.Response(503)
                await failed.wait(); await release.wait()
                return httpx.Response(200, json={'data': [{'index': 0, 'embedding': [1, 2]}]})
            original = httpx.AsyncClient
            with patch('httpx.AsyncClient', side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw)):
                good = asyncio.create_task(client.embed_texts_result(['good']))
                bad = await client.embed_texts_result(['bad'])
                release.set(); result = await good
                self.assertEqual(bad.error, 'HTTPStatusError')
                self.assertEqual(bad.value, [])
                self.assertIsNone(result.error)
                self.assertEqual(result.value, [[1., 2.]])
                self.assertFalse(hasattr(client, 'last_embedding_error'))
        asyncio.run(scenario())

    def test_parallel_character_drafts_keep_their_own_partial_status(self):
        async def scenario():
            client = self.client()
            barrier = asyncio.Event()
            calls = []
            async def complete(messages, **kwargs):
                calls.append(1)
                if len(calls) == 4: barrier.set()
                await asyncio.wait_for(barrier.wait(), 2)
                if 'bad-draft' in messages[1]['content'] and 'STYLE AND SEED PACK' in messages[0]['content']:
                    raise TimeoutError('pack unavailable')
                return '{"character": {"name": "generated name"}}'
            with patch.object(client, 'chat_complete', complete):
                bad, good = await asyncio.gather(client.generate_character_draft_result('bad-draft'), client.generate_character_draft_result('good-draft'))
            self.assertEqual(bad.diagnostics['source'], 'partial')
            self.assertEqual(bad.diagnostics['pack_error'], 'TimeoutError')
            self.assertEqual(good.diagnostics['source'], 'remote')
            self.assertEqual(good.diagnostics['pack_error'], '')
            self.assertIsNone(good.error)
            self.assertFalse(hasattr(client, 'last_character_draft_diagnostics'))
        asyncio.run(scenario())

    def test_two_sessions_keep_embedding_errors_across_chat_wait(self):
        async def scenario():
            client = self.client()
            storage = Storage(self.test_root / 'chat.db')
            service = create_app(storage=storage, llm=client).state.chat_service
            a = service.create_session(CreateSessionRequest(visitor_id='owner', character_id='lin_wanzhi'))
            b = service.create_session(CreateSessionRequest(visitor_id='owner', character_id='gu_yao'))
            barrier = asyncio.Event()
            chats = []
            async def embed(texts):
                return ModelResult([], error='TimeoutError' if texts == ['bad'] else None)
            async def complete(*args):
                chats.append(1)
                if len(chats) == 2: barrier.set()
                await asyncio.wait_for(barrier.wait(), 2)
                return 'reply'
            with patch.object(client, 'embed_texts_result', embed), patch.object(client, 'chat_complete', complete):
                responses = await asyncio.gather(*(service.send_message(SendMessageRequest(visitor_id=a.visitor_id,
                    session_id=s.session_id, message=text, request_key='one'), BackgroundTasks()) for s, text in ((a, 'bad'), (b, 'good'))))
            self.assertEqual(responses[0].diagnostics['embedding_error'], 'TimeoutError')
            self.assertIsNone(responses[1].diagnostics['embedding_error'])
        asyncio.run(scenario())

    def test_relationship_stage_failure_does_not_taint_later_stages(self):
        async def scenario():
            client = self.client()
            storage = Storage(self.test_root / 'relationship.db')
            service = create_app(storage=storage, llm=client).state.chat_service
            session = service.create_session(CreateSessionRequest(visitor_id='owner', character_id='lin_wanzhi'))
            message = storage.add_message(session.session_id, session.visitor_id, session.character_id, 'user', 'hello')
            with patch.object(client, 'extract_memories_result', return_value=ModelResult([], error='TimeoutError')), \
                 patch.object(client, 'score_character_state_result', return_value=ModelResult(None)), \
                 patch.object(client, 'extract_relationship_events_result', return_value=ModelResult([])):
                await service.postprocess.run(session.visitor_id, session.session_id, message, session.character_id,
                    'hello', 'reply', [], [], {}, {})
            diagnostics = json.loads(storage.get_session(session.session_id)['postprocess_diagnostics_json'])
            self.assertEqual(diagnostics['stages']['memory']['status'], 'failed')
            self.assertEqual(diagnostics['stages']['state']['status'], 'succeeded')
            self.assertEqual(diagnostics['stages']['bond']['status'], 'succeeded')
        asyncio.run(scenario())

    def test_value_adapters_and_unconfigured_results_preserve_fallbacks(self):
        async def scenario():
            client = LlmClient()
            self.assertEqual(await client.embed_texts(['hello']), [])
            self.assertEqual((await client.embed_texts_result(['hello'])).error, 'not_configured')
            self.assertEqual(await client.extract_memories('hello', 'reply'), [])
            self.assertEqual((await client.extract_memories_result('hello', 'reply')).error, 'not_configured')
            card = await client.generate_character_draft('quiet partner')
            result = await client.generate_character_draft_result('quiet partner')
            self.assertEqual(card, result.value)
            self.assertEqual(result.diagnostics['source'], 'fallback')
            self.assertEqual(result.error, 'llm_not_configured')
            with patch.object(client, 'chat_complete', side_effect=asyncio.CancelledError):
                client.provider = {'name': 'test'}
                with self.assertRaises(asyncio.CancelledError):
                    await client.extract_memories_result('hello', 'reply')
        asyncio.run(scenario())
