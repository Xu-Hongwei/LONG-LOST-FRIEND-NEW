"""Non-novel data invariants using isolated SQLite and controlled model waits."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from campus_lite.storage import Storage
from campus_lite.features.relationship.memory import MemoryService
from campus_lite.features.relationship.service import RelationshipService
from campus_lite.schemas import MemoryItemPatchRequest
from test_support import OfflineTestCase


class DataConsistencyTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.test_root / 'consistency.db')
        self.visitor, _ = self.storage.resolve_visitor('visitor')
        self.session = self.storage.create_or_get_session(self.visitor, 'character')
        self.memory = MemoryService(self.storage)

    def add_memory(self, content='likes apples', importance=0.5):
        return self.storage.add_memory(self.visitor, self.session, 'character', 'user_preference', content, 0.8, None, importance)

    def candidates(self):
        return self.storage.vector_memory_candidates(self.visitor, 'character', self.session, 'stub')

    def test_parallel_initialization_returns_one_session_and_one_new_visitor(self):
        for trial in range(5):
            gate = Barrier(8)
            def initialize(_):
                gate.wait(timeout=10)
                visitor, created = self.storage.resolve_visitor(f'parallel-{trial}')
                return created, self.storage.create_or_get_session(visitor, 'character')
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(initialize, range(8)))
            self.assertEqual(sum(created for created, _ in results), 1)
            self.assertEqual(len({session for _, session in results}), 1)

    def test_existing_duplicate_sessions_are_preserved_and_selected_stably(self):
        with self.storage.connect() as conn:
            conn.execute('INSERT INTO sessions (id, visitor_id, character_id) VALUES (?, ?, ?)', ('legacy', self.visitor, 'character'))
        self.assertEqual(self.storage.create_or_get_session(self.visitor, 'character'), 'legacy')
        self.assertIsNotNone(self.storage.get_session(self.session))
        self.assertIsNotNone(self.storage.get_session('legacy'))

    def test_zero_bond_scores_survive_persistence_and_missing_fields_keep_defaults(self):
        fields = ['resonance_base', 'trust_level', 'closeness_level', 'boundary_safety']
        self.storage.upsert_character_bond(self.visitor, 'character', dict.fromkeys(fields, 0.0))
        row = self.storage.get_character_bond(self.visitor, 'character')
        self.assertEqual([row[key] for key in fields], [0.0] * 4)
        self.storage.upsert_character_bond(self.visitor, 'other', {'trust_level': None})
        row = self.storage.get_character_bond(self.visitor, 'other')
        self.assertEqual([row[key] for key in fields], [.3, .3, .2, .6])

    def test_zero_importance_survives_list_and_unrelated_patch(self):
        memory_id = self.add_memory(importance=0)
        self.assertEqual(self.memory.list_memories(self.session)[0].importance, 0)
        self.storage.update_memory_item(memory_id, self.visitor, 'character', self.session, confidence=.9)
        self.assertEqual(self.memory.list_memories(self.session)[0].importance, 0)

    def test_extracted_zero_scores_are_not_replaced(self):
        self.memory.add_extracted(self.visitor, self.session, 'character', None, [
            {'memory_type': 'user_preference', 'content': 'likes tea', 'confidence': 0, 'importance': 0}])
        item = self.memory.list_memories(self.session)[0]
        self.assertEqual((item.confidence, item.importance), (0, 0))

    def test_embedding_failure_removes_old_vector_but_preserves_keyword_content(self):
        memory_id = self.add_memory()
        self.storage.upsert_embedding('memory', memory_id, 'stub', [1., 0.])
        class Llm:
            async def embed_texts(self, texts): return []
            def embedding_provider_name(self): return 'stub'
        service = RelationshipService(storage=self.storage, memory=self.memory, llm=Llm())
        asyncio.run(service.patch_memory_item(self.session, memory_id, MemoryItemPatchRequest(content='hates apples')))
        self.assertEqual(self.candidates(), [])
        self.assertEqual(self.memory.list_memories(self.session)[0].content, 'hates apples')
        with self.storage.connect() as conn:
            row = conn.execute('SELECT content FROM memory_fts WHERE memory_id = ?', (memory_id,)).fetchone()
        self.assertEqual(row['content'], 'hates apples')

    def test_late_embedding_cannot_overwrite_newer_edit_or_recreate_deleted_vector(self):
        memory_id = self.add_memory()
        async def scenario():
            entered, release = asyncio.Event(), asyncio.Event()
            class Llm:
                async def embed_texts(self, texts):
                    if texts == ['first edit']:
                        entered.set()
                        await release.wait()
                        return [[1., 0.]]
                    return [[0., 1.]]
                def embedding_provider_name(self): return 'stub'
            service = RelationshipService(storage=self.storage, memory=self.memory, llm=Llm())
            old = asyncio.create_task(service.patch_memory_item(self.session, memory_id, MemoryItemPatchRequest(content='first edit')))
            await asyncio.wait_for(entered.wait(), 3)
            await service.patch_memory_item(self.session, memory_id, MemoryItemPatchRequest(content='second edit'))
            release.set()
            await asyncio.wait_for(old, 3)
        asyncio.run(scenario())
        row = self.candidates()[0]
        self.assertEqual((row['content'], json.loads(row['vector_json'])), ('second edit', [0., 1.]))
        self.storage.delete_memory_item(memory_id, self.visitor, 'character', self.session)
        self.memory.store_embeddings([(memory_id, 'second edit')], [[1., 0.]], 'stub')
        with self.storage.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM embeddings WHERE owner_id = ?', (memory_id,)).fetchone()[0], 0)

    def test_metadata_patch_retains_vector_and_content_change_invalidates_all_providers(self):
        memory_id = self.add_memory()
        for provider in ['stub', 'other']:
            self.storage.upsert_embedding('memory', memory_id, provider, [1., 0.])
        self.storage.update_memory_item(memory_id, self.visitor, 'character', self.session, importance=0)
        self.assertEqual(len(self.candidates()), 1)
        self.storage.update_memory_item(memory_id, self.visitor, 'character', self.session, content='new text')
        with self.storage.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM embeddings WHERE owner_id = ?', (memory_id,)).fetchone()[0], 0)

    def test_extracted_content_refresh_invalidates_vector_and_rejects_old_result(self):
        memory_id = self.add_memory('likes apples')
        self.storage.upsert_embedding('memory', memory_id, 'stub', [1., 0.])
        # Same normalized key, but different embedding input.
        updated_id = self.add_memory('likes apples!')
        self.assertEqual(updated_id, memory_id)
        self.memory.store_embeddings([(memory_id, 'likes apples')], [[1., 0.]], 'stub')
        self.assertEqual(self.candidates(), [])
