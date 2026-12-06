"""Explicit task participants and scoped historical evidence never widen private memory."""
import json
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from campus_lite.api import create_app
from campus_lite.schemas import CreateSessionRequest, MemoryHistoryEntry
from campus_lite.storage import Storage
from campus_lite.features.relationship.service import RelationshipService
from test_support import OfflineTestCase


class TaskHistoryTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.test_root / 'tasks.db'
        self.storage = Storage(self.path)
        self.service = create_app(storage=self.storage).state.chat_service
        self.memory = self.service.memory
        self.sessions = {key: self.service.create_session(CreateSessionRequest(visitor_id='owner', character_id=cid))
                         for key, cid in [('a', 'lin_wanzhi'), ('b', 'gu_yao'), ('c', 'shen_yan')]}
        self.a, self.b = self.sessions['a'], self.sessions['b']
        self.bname = self.service.characters.get(self.b.character_id).name

    def context(self, session, text):
        return self.memory.extraction_context(session.session_id, text, self.service.characters.get(session.character_id))

    def apply(self, session, text, items, context=None):
        source = self.storage.add_message(session.session_id, session.visitor_id, session.character_id, 'user', text)
        return self.memory.apply_extracted(session.visitor_id, session.session_id, session.character_id,
            source, items, context if context is not None else self.context(session, text))

    def task(self, shared=False):
        text = f'明天寄蓝封面的资料，请把这件待办共享给{self.bname}。' if shared else '明天寄蓝封面的资料，目前还没有寄。'
        item = dict(operation='add', memory_type='open_thread', subject='user', memory_scope='session',
                    content='明天寄蓝封面的资料', evidence_text=text, confidence=.95, importance=.8)
        if shared:
            item['share_with_character_ids'] = [self.b.character_id]
        result = self.apply(self.a, text, [item])
        self.assertEqual(result.rejected, [])
        return result.records[0][0]

    def operation(self, op, mid, text, **extra):
        return dict(operation=op, memory_type='open_thread', subject='user', target_memory_id=mid,
                    evidence_text=text, confidence=.95, importance=.8, **extra)

    def test_shared_task_is_one_record_and_completion_is_visible_to_both(self):
        mid = self.task(shared=True)
        for session in (self.a, self.b):
            rows = self.memory.recall(session.session_id, '蓝封面的资料')
            self.assertEqual([m.id for m in rows], [mid])
            self.assertEqual({p['id'] for p in rows[0].task_participants}, {self.a.character_id, self.b.character_id})
        text = '蓝封面的资料已寄出，这个任务完成了。'
        result = self.apply(self.b, text, [self.operation('complete', mid, text)])
        self.assertEqual(result.changed_count, 1)
        for session in (self.a, self.b):
            self.assertEqual(self.memory.list_memories(session.session_id)[0].status, 'completed')
            self.assertEqual(self.memory.recall(session.session_id, '蓝封面的资料'), [])
            self.assertIn('已完成；共享', self.memory.tasks.context(session.session_id, '蓝封面资料还有什么要处理？'))
        self.assertEqual(self.memory.list_memories(self.sessions['c'].session_id), [])
        other = self.service.create_session(CreateSessionRequest(visitor_id='other-owner', character_id=self.b.character_id))
        self.assertEqual(self.memory.list_memories(other.session_id), [])
        with self.storage.connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM memories').fetchone()[0], 1)
        api_service = RelationshipService(storage=self.storage, memory=self.memory, llm=None)
        history = api_service.get_memory_history(self.b.session_id, mid)
        self.assertEqual(len(history), 1)  # Complete snapshot visible; pre-share private snapshot hidden.
        self.assertEqual(len(MemoryHistoryEntry.model_validate(history[0]).snapshot.task_participants), 2)

    def test_private_sibling_is_never_implicitly_completed(self):
        shared = self.task(shared=True)
        private = self.storage.add_memory('owner', self.b.session_id, self.b.character_id, 'open_thread',
            '另一次独立寄蓝封面资料', .95, None, subject='user', memory_scope='session')
        text = '共享的蓝封面资料已寄出。'
        self.apply(self.a, text, [self.operation('complete', shared, text)])
        row = next(m for m in self.memory.list_memories(self.b.session_id) if m.id == private)
        self.assertEqual(row.status, 'active')

    def test_shared_task_cannot_be_duplicated_by_switching_its_scope(self):
        mid = self.task(shared=True)
        text = '明天寄蓝封面的资料'
        item = dict(operation='add', memory_type='open_thread', subject='user', memory_scope='session',
                    content=text, evidence_text=text, confidence=.95, importance=.8)
        self.assertEqual(self.apply(self.b, text, [item]).rejected, ['duplicate_snapshot_add'])
        cancel = '蓝封面资料不寄了，取消这项任务。'
        result = self.apply(self.b, cancel, [self.operation('retract', mid, cancel)])
        self.assertEqual(result.changed_count, 1)
        for session in (self.a, self.b):
            self.assertEqual(self.memory.list_memories(session.session_id)[0].status, 'retracted')
            self.assertIn('已取消；共享', self.memory.tasks.context(session.session_id, '资料任务'))

    def test_sharing_existing_task_does_not_expose_its_private_history(self):
        mid = self.task()
        self.storage.update_memory_item(mid, 'owner', self.a.character_id, self.a.session_id, content='寄蓝封面资料，不包含私人地址')
        text = f'把寄蓝封面资料这件任务共享给{self.bname}。'
        result = self.apply(self.a, text, [self.operation('share', mid, text, share_with_character_ids=[self.b.character_id])])
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.memory.list_memories(self.b.session_id)[0].id, mid)
        history = self.memory.history.recall(self.b.session_id, '以前提过什么寄蓝封面资料的任务？')
        self.assertEqual(history['items'], [])
        # Sharing current content is not permission to read the creator's private user messages.
        self.assertNotIn('明天寄蓝封面的资料', json.dumps(history, ensure_ascii=False))
        api_service = RelationshipService(storage=self.storage, memory=self.memory, llm=None)
        self.assertEqual(api_service.get_memory_history(self.b.session_id, mid), [])
        self.assertGreater(len(api_service.get_memory_history(self.a.session_id, mid)), 0)

    def test_unshare_removes_access_but_preserves_the_task_and_its_owner(self):
        mid = self.task(shared=True)
        text = f'撤回这件资料任务对{self.bname}的共享。'
        result = self.apply(self.a, text, [self.operation('unshare', mid, text, share_with_character_ids=[self.b.character_id])])
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.memory.list_memories(self.b.session_id), [])
        self.assertEqual(self.memory.history.recall(self.b.session_id, '以前共享过资料任务吗？')['items'], [])
        self.assertEqual(self.memory.list_memories(self.a.session_id)[0].status, 'active')
        self.assertEqual(self.memory.list_memories(self.a.session_id)[0].task_participants, [])

    def test_completed_shared_task_can_still_have_access_revoked(self):
        mid = self.task(shared=True)
        text = '蓝封面资料寄完了。'
        self.apply(self.b, text, [self.operation('complete', mid, text)])
        text = f'撤回这件已完成任务对{self.bname}的共享。'
        result = self.apply(self.a, text, [self.operation('unshare', mid, text, share_with_character_ids=[self.b.character_id])])
        self.assertEqual(result.rejected, [])
        self.assertEqual(self.memory.list_memories(self.b.session_id), [])
        self.assertEqual(self.memory.list_memories(self.a.session_id)[0].status, 'completed')
        self.assertIn('当前可访问的共享任务总数：0', self.memory.tasks.context(self.b.session_id, '目前能查看哪些共享雨伞记录？'))

    def test_missing_names_unknown_ids_and_non_tasks_cannot_be_shared(self):
        mid = self.task()
        cases = [
            ('共享给另一边', [self.b.character_id], 'unconfirmed_task_participant'),
            (f'共享给{self.bname}', ['private-foreign-id'], 'unconfirmed_task_participant'),
            (f'共享给{self.bname}', [], 'invalid_task_participants'),
        ]
        for text, ids, error in cases:
            with self.subTest(error=error):
                result = self.apply(self.a, text, [self.operation('share', mid, text, share_with_character_ids=ids)])
                self.assertEqual(result.rejected, [error])
        text = f'共享给{self.bname}'
        item = self.operation('share', mid, text, share_with_character_ids=[self.b.character_id])
        item['memory_type'] = 'user_preference'
        self.assertEqual(self.apply(self.a, text, [item]).rejected, ['invalid_shared_task'])
        self.assertEqual(self.memory.list_memories(self.b.session_id), [])

    def test_sharing_evidence_is_independent_of_task_evidence_and_must_be_real(self):
        fact = '明天要寄紫封面资料。'
        sharing = f'请把这项任务共享给{self.bname}。'
        item = dict(operation='add', memory_type='open_thread', subject='user', memory_scope='session',
                    content='寄紫封面资料', evidence_text=fact, confidence=.95, importance=.8,
                    share_with_character_ids=[self.b.character_id], sharing_evidence_text=sharing)
        self.assertEqual(self.apply(self.a, fact, [item]).rejected, ['ungrounded_task_sharing'])
        result = self.apply(self.a, fact + sharing, [item])
        self.assertEqual(result.rejected, [])
        self.assertEqual(self.memory.list_memories(self.b.session_id)[0].id, result.records[0][0])

    def test_stale_share_and_forged_foreign_target_are_rejected(self):
        mid = self.task()
        text = f'资料任务共享给{self.bname}'
        context = self.context(self.a, text)
        self.storage.update_memory_item(mid, 'owner', self.a.character_id, self.a.session_id, content='新的任务说明')
        item = self.operation('share', mid, text, share_with_character_ids=[self.b.character_id])
        self.assertEqual(self.apply(self.a, text, [item], context).rejected, ['stale_or_unknown_target'])
        other = self.service.create_session(CreateSessionRequest(visitor_id='outsider', character_id=self.a.character_id))
        self.assertEqual(self.apply(other, text, [item], self.context(self.a, text)).rejected, ['stale_or_unknown_target'])

    def test_restart_preserves_shared_identity_without_migrating_private_tasks(self):
        private = self.task()
        # Different content avoids the writer's intentional duplicate-add guard.
        text = f'准备红封面资料，共享给{self.bname}'
        item = self.operation('add', '', text, content='准备红封面资料', share_with_character_ids=[self.b.character_id])
        result = self.apply(self.a, text, [item])
        shared = result.records[0][0]
        restarted = create_app(storage=Storage(self.path)).state.chat_service.memory
        self.assertEqual([m.id for m in restarted.list_memories(self.b.session_id)], [shared])
        self.assertNotIn(private, [m.id for m in restarted.list_memories(self.b.session_id)])

    def test_history_contains_old_revisions_but_effective_recall_does_not(self):
        text = '我现在住泉州。'
        source = self.storage.add_message(self.a.session_id, 'owner', self.a.character_id, 'user', text)
        mid = self.storage.add_memory('owner', self.a.session_id, self.a.character_id, 'stable_user_info', text,
                                      .98, source, subject='user', memory_scope='global')
        self.storage.update_memory_item(mid, 'owner', self.a.character_id, self.a.session_id, content='我现在住佛山。')
        self.assertNotIn(text, [m.content for m in self.memory.recall(self.b.session_id, '住哪里')])
        found = self.memory.history.recall(self.b.session_id, '最早说过住哪里？')
        self.assertIn(text, [m['content'] for m in found['items']])
        self.assertEqual(found['coverage'], 'bounded_not_exhaustive')

    def test_history_filters_private_sessions_other_roles_and_other_visitors(self):
        for session, owner, text in [(self.a, 'owner', '只在甲侧说过的蓝标记'),
                                     (self.b, 'owner', '只在乙侧说过的蓝标记')]:
            self.storage.add_message(session.session_id, owner, session.character_id, 'user', text)
        other = self.service.create_session(CreateSessionRequest(visitor_id='outsider', character_id=self.a.character_id))
        self.storage.add_message(other.session_id, other.visitor_id, other.character_id, 'user', '另一访客的蓝标记')
        found = json.dumps(self.memory.history.recall(self.a.session_id, '以前说过什么蓝标记？'), ensure_ascii=False)
        self.assertIn('只在甲侧', found)
        self.assertNotIn('只在乙侧', found)
        self.assertNotIn('另一访客', found)
        self.assertIsNone(self.memory.history.recall(self.a.session_id, '今天好啊'))

    def test_history_keeps_quotes_and_conditions_intact_and_never_restores_tasks(self):
        text = '我只是举例说“周三去寄资料”，并没有真的约定周三去寄。'
        self.storage.add_message(self.a.session_id, 'owner', self.a.character_id, 'user', text)
        found = self.memory.history.recall(self.a.session_id, '我以前提过周三去寄资料吗？')
        self.assertIn(text, [m['content'] for m in found['items']])
        self.assertEqual(self.memory.list_memories(self.a.session_id), [])
        empty = self.memory.history.recall(self.b.session_id, '我以前提过周三去寄资料吗？')
        self.assertEqual(empty['items'], [])
        self.assertIn('不能断言从未', empty['rule'])

    def test_historical_roleplay_is_labeled_and_never_becomes_a_profile(self):
        mid = self.storage.add_memory('owner', self.a.session_id, self.a.character_id, 'stable_user_info',
            '扮演虚构的医生', .9, None, subject='roleplay', memory_scope='session')
        self.storage.update_memory_item(mid, 'owner', self.a.character_id, self.a.session_id, content='扮演虚构的画家')
        result = self.memory.history.recall(self.a.session_id, '最初扮演什么身份？')
        self.assertIn('扮演身份，不是现实用户资料', self.memory.history.render(result))
        self.assertEqual(self.memory.profile(self.a.session_id), [])

    def test_completed_state_survives_same_text_history_and_timestamp(self):
        mid = self.task(shared=True)
        text = '蓝封面的资料已经寄出。'
        self.apply(self.b, text, [self.operation('complete', mid, text)])
        # SQLite timestamps have second precision; completion can share a timestamp
        # with the archived active version and its original user message.
        with self.storage.connect() as conn:
            conn.execute("UPDATE messages SET created_at='2026-01-01 00:00:00'")
            conn.execute("UPDATE memories SET updated_at='2026-01-01 00:00:00'")
        found = self.memory.history.recall(self.b.session_id, '以前完成过蓝封面的资料任务吗？')
        self.assertTrue(any(item.get('memory_id') == mid and item.get('status') == 'completed'
                            for item in found['items']), found)
        self.assertIn('当前已保存状态：已完成', self.memory.history.render(found))

    def test_identical_task_text_does_not_merge_distinct_records_or_statuses(self):
        shared = self.task(shared=True)
        private = self.storage.add_memory('owner', self.b.session_id, self.b.character_id,
            'open_thread', '明天寄蓝封面的资料', .95, None, subject='user', memory_scope='session')
        for mid, status in [(shared, 'completed'), (private, 'retracted')]:
            row = self.storage.memory_visible_in_session(mid, 'owner', self.b.character_id, self.b.session_id)
            self.storage.change_memory(mid, 'owner', self.b.character_id, self.b.session_id,
                                       row['revision'], dict(status=status), 'manual_edit')
        found = self.memory.history.recall(self.b.session_id, '以前寄蓝封面的资料任务？')
        ended = {(item['memory_id'], item['status']) for item in found['items']
                 if item['kind'] == 'inactive_memory'}
        self.assertEqual(ended, {(shared, 'completed'), (private, 'retracted')})

    def test_task_status_context_does_not_turn_roleplay_into_real_user_tasks(self):
        for subject, text in [('roleplay', '船长明天前往火星'), ('unknown', '明天调查月球')]:
            self.storage.add_memory('owner', self.a.session_id, self.a.character_id,
                'open_thread', text, .95, None, subject=subject, memory_scope='session')
        context = self.memory.tasks.context(self.a.session_id, '还有哪些未完成任务？')
        self.assertIn('扮演身份，不是现实用户待办', context)
        self.assertIn('主体未确认，不能当作现实用户待办', context)

    def test_manual_type_edit_can_remove_shared_visibility_without_failing(self):
        mid = self.task(shared=True)
        with patch.object(self.service.llm, 'embed_texts', AsyncMock(return_value=[])) as embed, \
             TestClient(create_app(storage=self.storage, llm=self.service.llm)) as client:
            response = client.patch(f'/api/sessions/{self.b.session_id}/memory/items/{mid}',
                json=dict(memory_type='manual_note', content='只保留在创建角色侧的备注', expected_revision=2))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['memories'], [])
        embed.assert_not_awaited()
        self.assertEqual(self.memory.list_memories(self.a.session_id)[0].content, '只保留在创建角色侧的备注')

    def test_extraction_snapshot_preserves_same_text_task_ids_for_explicit_group_completion(self):
        shared = self.task(shared=True)
        private = self.storage.add_memory('owner', self.b.session_id, self.b.character_id,
            'open_thread', '明天寄蓝封面的资料', .95, None, subject='user', memory_scope='character')
        text = '共享和我这里私人的两份蓝封面资料都寄完了，两项都完成。'
        snapshot = self.context(self.b, text)
        self.assertTrue({shared, private}.issubset({row['id'] for row in snapshot['memories']}))
        self.assertIn('boundaries', snapshot['character_constraints'])
        item = self.operation('complete', shared, text, target_memory_ids=[shared, private])
        result = self.apply(self.b, text, [item], snapshot)
        self.assertEqual(result.changed_count, 2)
        self.assertEqual(result.rejected, [])
