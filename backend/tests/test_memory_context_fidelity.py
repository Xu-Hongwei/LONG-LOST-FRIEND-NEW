"""Obsolete transcript summaries cannot compete with current memory."""
import asyncio
import json

from campus_lite.api import create_app
from campus_lite.composer import ComposeInput, ContextComposer
from campus_lite.schemas import CreateSessionRequest, SendMessageRequest
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class MemoryContextFidelityTest(OfflineTestCase):
    def test_send_ignores_legacy_summary_keeps_history_and_does_not_rebuild_summary(self):
        class Model:
            provider = {'name': 'offline'}
            async def embed_texts(self, texts): return []
            def embedding_provider_name(self): return None
            async def chat_complete(self, messages):
                self.messages = messages
                return '当前兴趣是公共钟表。'
            async def extract_memories(self, *args): return []
            async def score_character_state(self, *args): return None
            async def extract_relationship_events(self, *args): return []

        async def scenario():
            path = self.test_root / 'context.db'
            store = Storage(path)
            model = Model()
            service = create_app(storage=store, llm=model).state.chat_service
            a, b = [service.create_session(CreateSessionRequest(visitor_id='synthetic', character_id=cid))
                    for cid in ('lin_wanzhi', 'gu_yao')]
            old = store.add_memory(a.visitor_id, a.session_id, a.character_id, 'user_preference',
                                   '用户喜欢旧公交站牌', .95, None, memory_scope='global', subject='user')
            stale = '废弃摘要唯一标记：用户当前喜欢旧公交站牌'
            store.set_summary(b.session_id, stale)
            store.add_message(b.session_id, b.visitor_id, b.character_id, 'user', '去年整理过旧公交站牌')
            store.add_message(b.session_id, b.visitor_id, b.character_id, 'assistant', '当时聊过那份整理。')
            context = service.memory.extraction_context(a.session_id, '公共钟表', service.characters.get(a.character_id))
            text = '我现在不再收集旧公交站牌了，当前只收集公共钟表。'
            source = store.add_message(a.session_id, a.visitor_id, a.character_id, 'user', text)
            applied = service.memory.apply_extracted(a.visitor_id, a.session_id, a.character_id, source,
                [dict(operation='replace', memory_type='user_preference', content='错误概括', evidence_text=text,
                      confidence=.95, importance=.85, subject='user', preference_horizon='durable',
                      preference_target='general', memory_scope='global', target_memory_id=old)], context)
            self.assertEqual(applied.changed_count, 1)
            service = create_app(storage=Storage(path), llm=model).state.chat_service
            result = await service.sender.execute(SendMessageRequest(visitor_id=b.visitor_id,
                session_id=b.session_id, message='我现在主要收集什么？', request_key='fidelity'))
            prompt = '\n'.join(m['content'] for m in model.messages)
            self.assertNotIn('废弃摘要唯一标记', prompt)
            self.assertIn(text, prompt)
            self.assertIn('去年整理过旧公交站牌', prompt)  # Actual history is not deleted.
            self.assertIn('有效记忆与较早历史冲突', prompt)
            self.assertIn('用户偏好原话', prompt)
            await service.postprocess_runner.run(result.postprocess)
            row = service.storage.get_session(b.session_id)
            self.assertEqual(row['recent_summary'], stale)  # Preserve legacy data for inspection.
            self.assertFalse(json.loads(row['postprocess_diagnostics_json'])['summary_updated'])
            slots = json.loads(row['last_prompt_slots'])
            self.assertNotIn('memory.recent_summary', [s['key'] for s in slots])
        asyncio.run(scenario())

    def test_old_summary_cannot_reenter_composer_even_when_memory_is_empty(self):
        store = Storage(self.test_root / 'empty.db')
        card = create_app(storage=store).state.chat_service.characters.get('lin_wanzhi')
        composer = ContextComposer()
        slots = composer.compose(ComposeInput(character=card, recent_messages=[], user_message='你好',
            memories=[], recent_summary='旧摘要里的已撤销偏好'))
        self.assertNotIn('旧摘要里的已撤销偏好', str(composer.render_messages(slots)))
