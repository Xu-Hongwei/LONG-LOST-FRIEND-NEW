"""Lifecycle behavior, legacy migration and asynchronous extraction guardrails."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from campus_lite.api import create_app
from campus_lite.characters import CharacterStore
from campus_lite.features.relationship.memory import MemoryService
from campus_lite.llm import LlmClient
from campus_lite.schemas import CreateSessionRequest
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class MemoryLifecycleTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.test_root / 'lifecycle.db'
        self.store = Storage(self.path)
        self.visitor, _ = self.store.resolve_visitor('owner')
        self.card = CharacterStore().get('lin_wanzhi')
        self.sid = self.store.create_or_get_session(self.visitor, self.card.id)
        self.other = self.store.create_or_get_session(self.visitor, 'gu_yao')
        self.memory = MemoryService(self.store)

    def source(self, text):
        return self.store.add_message(self.sid, self.visitor, self.card.id, 'user', text)

    def proposal(self, text='我喜欢咖啡', **changes):
        return dict(operation='add', memory_type='user_preference', content=text,
                    confidence=.9, importance=.8, evidence_text=text, subject='user', memory_scope='global', preference_horizon='durable', preference_target='general') | changes

    def apply(self, text, item, context=None):
        return self.memory.apply_extracted(self.visitor, self.sid, self.card.id, self.source(text), [item], context)

    def add(self, text='我喜欢咖啡', **changes):
        result = self.apply(text, self.proposal(text, **changes))
        self.assertEqual(result.changed_count, 1, result.rejected)
        return result.records[0][0]

    def context(self, query='咖啡'):
        return self.memory.extraction_context(self.sid, query, self.card)

    def change(self, target, text, operation='replace', context=None, **changes):
        snapshot = self.context(text) if context is None else context
        return self.apply(text, self.proposal(text, operation=operation, target_memory_id=target, **changes), snapshot)

    def test_explicit_correction_replaces_current_fact_and_preserves_history(self):
        target = self.add()
        self.store.upsert_embedding('memory', target, 'stub', [1., 0.])
        result = self.change(target, '我不再喝咖啡了，现在只喝茶')
        self.assertEqual(result.changed_count, 1)
        self.assertEqual([m.content for m in self.memory.profile(self.sid)], ['我不再喝咖啡了，现在只喝茶'])
        history = self.store.memory_history(target)
        self.assertEqual(history[0]['snapshot']['content'], '我喜欢咖啡')
        self.assertEqual(history[0]['action'], 'replace')
        self.assertEqual(self.store.vector_memory_candidates(self.visitor, self.card.id, self.sid, 'stub'), [])

    def test_additive_preferences_remain_independent(self):
        first = self.add()
        second = self.add('我也喜欢茶')
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.memory.profile(self.sid)), 2)

    def test_retracted_memory_is_excluded_from_all_prompt_readers(self):
        target = self.add('coffee')
        self.store.upsert_embedding('memory', target, 'stub', [1., 0.])
        self.assertEqual(self.change(target, '不再记住这个偏好', operation='retract').changed_count, 1)
        self.assertEqual(self.memory.profile(self.sid), [])
        self.assertEqual(self.memory.recall(self.sid, 'coffee', query_vector=[1., 0.], embedding_provider='stub'), [])
        self.assertEqual(self.memory.list_memories(self.sid)[0].status, 'retracted')
        self.store.upsert_embedding('memory', target, 'stub', [1., 0.], expected_content='coffee')
        with self.store.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM embeddings WHERE owner_id=?', (target,)).fetchone()[0], 0)

    def test_role_specific_preference_is_not_visible_to_another_character(self):
        self.add('我只喜欢林晚栀叫我小朋友', memory_scope='character')
        self.assertEqual(self.memory.list_memories(self.other), [])
        self.add('我喜欢茶', memory_scope='global')
        self.assertEqual([m.content for m in self.memory.profile(self.other)], ['我喜欢茶'])

    def test_roleplay_and_uncertain_subject_cannot_be_promoted_to_global(self):
        self.add('现在我扮演来自火星的船长', subject='roleplay', memory_type='stable_user_info')
        self.add('可能喜欢这个称呼', subject='unknown')
        self.assertEqual(self.memory.list_memories(self.other), [])
        items = self.memory.list_memories(self.sid)
        self.assertTrue(all(item.memory_scope == 'session' for item in items))
        self.assertNotIn('现在我扮演来自火星的船长', [m.content for m in self.memory.profile(self.sid)])

    def test_omitted_scope_and_subject_default_to_current_session(self):
        item = self.proposal()
        del item['subject'], item['memory_scope']
        self.apply('我喜欢咖啡', item)
        self.assertEqual(self.memory.list_memories(self.other), [])

    def test_restart_preserves_explicit_session_scope_and_revision(self):
        target = self.add(subject='roleplay')
        before = self.memory.list_memories(self.sid)[0]
        reopened = MemoryService(Storage(self.path)).list_memories(self.sid)[0]
        self.assertEqual(reopened, before)
        self.assertEqual(reopened.id, target)

    def test_manual_narrowing_uses_the_current_character_and_session(self):
        target = self.add()
        self.store.update_memory_item(target, self.visitor, 'gu_yao', self.other, memory_scope='character')
        self.assertEqual(self.memory.list_memories(self.sid), [])
        self.assertEqual(self.memory.list_memories(self.other)[0].id, target)
        Storage(self.path)
        self.assertEqual(self.memory.list_memories(self.sid), [])

    def test_migration_preserves_old_content_scopes_and_backfills_emotion_once(self):
        stable = self.store.add_memory(self.visitor, self.sid, self.card.id, 'user_preference', 'legacy preference', .9, None)
        emotion = self.store.add_memory(self.visitor, self.sid, self.card.id, 'recent_emotion', '旧情绪', .7, None)
        with self.store.connect() as conn:
            conn.execute("UPDATE memories SET memory_scope='session' WHERE id=?", (stable,))
            conn.execute("UPDATE memories SET created_at='2020-01-01 00:00:00' WHERE id=?", (emotion,))
            conn.execute('DROP TABLE memory_history')
            for column in ['status', 'subject', 'expires_at', 'evidence_text', 'revision']:
                conn.execute(f'ALTER TABLE memories DROP COLUMN {column}')
            conn.execute("DELETE FROM schema_migrations WHERE name='memory_lifecycle_v1'")
        migrated = Storage(self.path)
        items = {m.id: m for m in MemoryService(migrated).list_memories(self.sid)}
        self.assertEqual(items[stable].content, 'legacy preference')
        self.assertEqual(items[stable].memory_scope, 'session')
        self.assertEqual(items[emotion].status, 'expired')
        self.assertEqual(items[emotion].expires_at, '2020-01-02 00:00:00')
        with migrated.connect() as conn:
            conn.execute('UPDATE memories SET expires_at=NULL WHERE id=?', (emotion,))
        Storage(self.path)
        with migrated.connect() as conn:
            self.assertIsNone(conn.execute('SELECT expires_at FROM memories WHERE id=?', (emotion,)).fetchone()[0])

    def test_expired_emotion_is_visible_as_history_but_not_recalled(self):
        target = self.add('心情难过', memory_type='recent_emotion', ttl_hours=999)
        with self.store.connect() as conn:
            conn.execute("UPDATE memories SET expires_at='2020-01-02 00:00:00' WHERE id=?", (target,))
        self.store.upsert_embedding('memory', target, 'stub', [1., 0.])
        self.assertEqual(self.memory.recall(self.sid, '心情难过', query_vector=[1., 0.], embedding_provider='stub'), [])
        self.assertEqual(self.memory.list_memories(self.sid)[0].status, 'expired')

    def test_emotion_expiration_uses_source_time_and_caps_ttl(self):
        source = self.source('昨天难过')
        with self.store.connect() as conn:
            conn.execute("UPDATE messages SET created_at='2020-01-01 00:00:00' WHERE id=?", (source,))
        self.memory.add_extracted(self.visitor, self.sid, self.card.id, source,
            [self.proposal('昨天难过', memory_type='recent_emotion', ttl_hours=1000)])
        item = self.memory.list_memories(self.sid)[0]
        self.assertEqual(item.expires_at, '2020-01-02 00:00:00')
        self.assertEqual(item.status, 'expired')

    def test_open_commitment_survives_time_until_explicit_completion(self):
        target = self.add('答应下次把照片发来', memory_type='open_thread')
        with self.store.connect() as conn:
            conn.execute("UPDATE memories SET created_at='2020-01-01 00:00:00' WHERE id=?", (target,))
        self.assertIn(target, [m.id for m in self.memory.recall(self.sid, '照片')])
        result = self.change(target, '照片已经发完了', operation='complete', memory_type='open_thread', content='')
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.memory.recall(self.sid, '照片'), [])
        self.assertEqual(self.memory.list_memories(self.sid)[0].status, 'completed')

    def test_temporary_thread_expires_but_does_not_change_long_term_ttl(self):
        text = '现在选晚饭，两小时后这项待办作废。'
        short = self.add(text, memory_type='open_thread', ttl_hours=2,
                         task_expiry='explicit_discard', expiry_evidence_text=text)
        long = self.add('我喜欢茶', ttl_hours=2)
        items = {m.id: m for m in self.memory.list_memories(self.sid)}
        self.assertIsNotNone(items[short].expires_at)
        self.assertIsNone(items[long].expires_at)

    def test_unknown_target_ungrounded_evidence_and_wrong_type_are_rejected(self):
        target = self.add()
        for target_id, changes in [('invented', {}), (target, dict(evidence_text='助手说的')),
                                   (target, dict(memory_type='stable_user_info'))]:
            result = self.change(target_id, '改成茶', **changes)
            self.assertEqual(result.changed_count, 0)
        self.assertEqual(self.memory.profile(self.sid)[0].content, '我喜欢咖啡')

    def test_roleplay_correction_cannot_overwrite_real_user_fact(self):
        target = self.add('我来自杭州', memory_type='stable_user_info')
        result = self.change(target, '游戏里我来自火星', subject='roleplay', memory_type='stable_user_info')
        self.assertEqual(result.rejected, ['incompatible_subject'])
        self.assertEqual(self.memory.profile(self.other)[0].content, '我来自杭州')

    def test_other_character_or_other_visitor_cannot_be_targeted(self):
        target = self.add('只在这个角色面前使用的称呼', memory_scope='character')
        context = self.context()
        source = self.store.add_message(self.other, self.visitor, 'gu_yao', 'user', '取消称呼')
        result = self.memory.apply_extracted(self.visitor, self.other, 'gu_yao', source,
            [self.proposal('取消称呼', operation='retract', target_memory_id=target)], context)
        self.assertEqual(result.changed_count, 0)
        wrong, _ = self.store.resolve_visitor('other-owner')
        self.assertEqual(self.memory.apply_extracted(wrong, self.sid, self.card.id, source, [], context).rejected, ['session_unavailable'])

    def test_manual_edit_invalidates_inflight_correction_snapshot(self):
        target = self.add()
        context = self.context()
        self.store.update_memory_item(target, self.visitor, self.card.id, self.sid, content='手动确认喝水')
        result = self.change(target, '模型迟到的茶', context=context)
        self.assertEqual(result.rejected, ['stale_or_unknown_target'])
        self.assertEqual(self.memory.profile(self.sid)[0].content, '手动确认喝水')

    def test_deleted_snapshot_cannot_be_recreated_by_late_add(self):
        target = self.add()
        context = self.context()
        self.store.delete_memory_item(target, self.visitor, self.card.id, self.sid)
        result = self.apply('我喜欢咖啡', self.proposal(), context)
        self.assertEqual(result.changed_count, 0)
        self.assertEqual(self.memory.list_memories(self.sid), [])

    def test_replayed_change_does_not_duplicate_history(self):
        target = self.add()
        context = self.context()
        self.change(target, '改成茶', context=context)
        self.change(target, '改成茶', context=context)
        self.assertEqual(len(self.store.memory_history(target)), 1)

    def test_retracted_record_is_not_resurrected_by_add(self):
        target = self.add()
        self.change(target, '撤销这个偏好', operation='retract')
        self.apply('我喜欢咖啡', self.proposal())
        self.assertEqual(self.memory.profile(self.sid), [])

    def test_expired_emotion_can_be_explicitly_reconfirmed_with_new_expiry(self):
        target = self.add('我很难过', memory_type='recent_emotion')
        with self.store.connect() as conn:
            conn.execute("UPDATE memories SET expires_at='2020-01-01 00:00:00' WHERE id=?", (target,))
        context = self.context('我很难过')
        self.assertEqual(context['memories'][0]['status'], 'expired')
        result = self.change(target, '我今天还是很难过', operation='restore', memory_type='recent_emotion', content='')
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.memory.list_memories(self.sid)[0].status, 'active')
        self.assertEqual(self.store.memory_history(target)[0]['snapshot']['status'], 'expired')

    def test_restore_requires_clear_new_evidence_and_keeps_existing_scope(self):
        target = self.add('这个角色可以叫我小朋友', memory_scope='character')
        self.change(target, '先撤销这个称呼', operation='retract')
        self.assertEqual(self.change(target, '提起以前的称呼', operation='restore', confidence=.8).changed_count, 0)
        result = self.change(target, '可以重新叫我小朋友了', operation='restore', content='')
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.memory.list_memories(self.other), [])

    def test_change_failure_rolls_back_snapshot_and_content(self):
        target = self.add()
        original = self.store._archive_memory
        def fail(conn, *args):
            original(conn, *args)
            raise OSError('offline failure')
        with patch.object(self.store, '_archive_memory', fail):
            with self.assertRaises(OSError):
                self.change(target, '改成茶')
        self.assertEqual(self.store.memory_history(target), [])
        self.assertEqual(self.memory.profile(self.sid)[0].content, '我喜欢咖啡')

    def test_api_status_history_conflict_and_restore(self):
        target = self.add('下次寄照片', memory_type='open_thread')
        path = f'/api/sessions/{self.sid}/memory/items/{target}'
        with TestClient(create_app(storage=self.store)) as client:
            result = client.patch(path, json=dict(status='completed', expected_revision=1))
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()['memories'][0]['status'], 'completed')
            self.assertEqual(client.patch(path, json=dict(status='active', expected_revision=1)).status_code, 409)
            history = client.get(path + '/history').json()
            self.assertEqual(history[0]['snapshot']['status'], 'active')
            self.assertEqual(client.patch(path, json=dict(status='active', expected_revision=2)).status_code, 200)
            self.assertEqual(client.get(f'/api/sessions/{self.other}/memory/items/{target}/history').status_code, 404)

    def test_metadata_edit_preserves_long_preference_content_and_evidence(self):
        text = '我喜欢详细说明，' + '包括背景和例子，' * 38 + '但下班后不要这样。'
        self.assertGreater(len(text), 280)
        self.assertLessEqual(len(text), 420)
        for resend_content in (False, True):
            with self.subTest(resend_content=resend_content):
                target = self.add(str(resend_content) + text)
                before = self.store.memory_visible_in_session(target, self.visitor, self.card.id, self.sid)
                self.store.upsert_embedding('memory', target, 'stub', [1., 0.])
                kwargs = dict(importance=.6)
                if resend_content:
                    # The memory panel submits the full form even for a weight edit.
                    kwargs['content'] = before['content']
                self.store.update_memory_item(target, self.visitor, self.card.id, self.sid, **kwargs)
                after = self.store.memory_visible_in_session(target, self.visitor, self.card.id, self.sid)
                for key in ('content', 'source_message_id', 'evidence_text'):
                    self.assertEqual(after[key], before[key], key)
                with self.store.connect() as conn:
                    self.assertEqual(conn.execute('SELECT count(*) FROM embeddings WHERE owner_id=?', (target,)).fetchone()[0], 1)

    def test_api_embeds_the_entire_saved_long_content_after_manual_edit(self):
        target = self.add()
        text = '我喜欢详细说明，' + '包括背景和例子，' * 38 + '但下班后不要这样。'
        llm = LlmClient()
        with patch.object(llm, 'embed_texts', AsyncMock(return_value=[[1., 0.]])) as embed, \
             patch.object(llm, 'embedding_provider_name', return_value='stub'), \
             TestClient(create_app(storage=self.store, llm=llm)) as client:
            response = client.patch(f'/api/sessions/{self.sid}/memory/items/{target}',
                                    json=dict(content=text, expected_revision=1))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['memories'][0]['content'], text)
        embed.assert_awaited_once_with([text])
        row = self.store.memory_visible_in_session(target, self.visitor, self.card.id, self.sid)
        self.assertIsNone(row['source_message_id'])
        self.assertEqual(row['evidence_text'], '')
        with self.store.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM embeddings WHERE owner_id=?', (target,)).fetchone()[0], 1)

    def test_due_dates_and_ungrounded_expiry_cannot_expire_unfinished_tasks(self):
        cases = [
            ('明天要归还白色雨伞，目前未还。', {}),
            ('周五前交红色封面的稿件。', dict(task_expiry='due_date', expiry_evidence_text='周五前')),
            ('明天要寄蓝色封面资料。', dict(task_expiry='explicit_discard', expiry_evidence_text='两小时后这项待办作废')),
        ]
        for text, extra in cases:
            with self.subTest(text=text):
                mid = self.add(text, memory_type='open_thread', ttl_hours=24, **extra)
                row = self.store.memory_visible_in_session(mid, self.visitor, self.card.id, self.sid)
                self.assertIsNone(row['expires_at'])
                self.assertEqual(row['status'], 'active')

    def test_explicit_task_expiry_survives_model_parsing_and_is_grounded(self):
        text = '两小时内选好晚饭，两小时后这个待办作废。'
        item = self.proposal(text, memory_type='open_thread', ttl_hours=2,
                             task_expiry='explicit_discard', expiry_evidence_text=text)
        parsed = LlmClient()._parse_memory_json(json.dumps([item], ensure_ascii=False))[0]
        result = self.apply(text, parsed)
        self.assertEqual(result.changed_count, 1)
        row = self.store.memory_visible_in_session(result.records[0][0], self.visitor, self.card.id, self.sid)
        self.assertIsNotNone(row['expires_at'])

    def test_postprocess_passes_snapshot_and_applies_completed_event(self):
        target = self.add('下次寄照片', memory_type='open_thread')
        client = LlmClient()
        client.provider = dict(name='offline', model='test', api_key='fake', base_url='http://test', timeout_ms=1000)
        app = create_app(storage=self.store, llm=client)
        source = self.source('照片寄完了')
        captured = []
        async def extract(user, reply, memory_context=None):
            captured.append(memory_context)
            return [self.proposal(user, operation='complete', target_memory_id=target, memory_type='open_thread', content='')]
        async def scenario():
            with patch.object(client, 'extract_memories', extract), \
                 patch.object(client, 'score_character_state', AsyncMock(return_value=None)), \
                 patch.object(client, 'extract_relationship_events', AsyncMock(return_value=[])):
                await app.state.chat_service.postprocess.run(self.visitor, self.sid, source, self.card.id, '照片寄完了', '收到', [], [])
        asyncio.run(scenario())
        self.assertIn(target, [m['id'] for m in captured[0]['memories']])
        self.assertEqual(self.memory.list_memories(self.sid)[0].status, 'completed')
        diag = json.loads(self.store.get_session(self.sid)['postprocess_diagnostics_json'])
        self.assertEqual(diag['stages']['memory']['changed_count'], 1)
        self.assertEqual(diag['changed_count'], 1)
