"""One obligation can have legacy copies, but completion must be all-or-none."""
import json
from unittest.mock import patch

from fastapi.testclient import TestClient
from campus_lite.api import create_app
from campus_lite.characters import CharacterStore
from campus_lite.features.relationship.memory import MemoryService
from campus_lite.llm_parts.parsing import LlmParsingMixin
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class CommitmentMemoryTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.test_root / 'commitments.db'
        self.store = Storage(self.path)
        self.memory = MemoryService(self.store)
        self.visitor, _ = self.store.resolve_visitor('synthetic')
        self.card = CharacterStore().get('lin_wanzhi')
        self.sid = self.store.create_or_get_session(self.visitor, self.card.id)

    def add(self, kind, text, subject='user', scope=None):
        return self.store.add_memory(self.visitor, self.sid, self.card.id, kind, text, .9, None,
                                     memory_scope=scope, subject=subject)

    def context(self):
        return self.memory.extraction_context(self.sid, '海报发完', self.card)

    def complete(self, ids, context=None, **changes):
        text = '海报初稿已经发完，不用再提醒。'
        source = self.store.add_message(self.sid, self.visitor, self.card.id, 'user', text)
        item = dict(operation='complete', memory_type='open_thread', content='', confidence=.95,
                    importance=.7, evidence_text=text, subject='user', target_memory_ids=ids) | changes
        parsed = LlmParsingMixin()._parse_memory_json(json.dumps([item]))
        return self.memory.apply_extracted(self.visitor, self.sid, self.card.id, source, parsed,
                                           self.context() if context is None else context)

    def status(self):
        return {m.id: m.status for m in self.memory.list_memories(self.sid)}

    def test_both_legacy_copies_leave_every_retrieval_path_with_history(self):
        relation = self.add('relationship_progress', '用户承诺发海报初稿，目前尚未履行')
        task = self.add('open_thread', '海报初稿尚待发送')
        unrelated = self.add('open_thread', '海报修改版尚待发送')
        for mid in (relation, task):
            self.store.upsert_embedding('memory', mid, 'stub', [1., 0.])
        result = self.complete([relation, task])
        self.assertEqual(result.changed_count, 2)
        self.assertEqual(result.rejected, [])
        self.assertEqual(self.status(), {relation: 'completed', task: 'completed', unrelated: 'active'})
        for records in (self.memory.profile(self.sid), self.memory.recall(self.sid, '海报'),
                        self.memory.recall(self.sid, '海报', query_vector=[1., 0.], embedding_provider='stub')):
            self.assertFalse({relation, task} & {m.id for m in records})
        for mid in (relation, task):
            history = self.store.memory_history(mid)
            self.assertEqual(history[0]['action'], 'complete')
            self.assertEqual(history[0]['snapshot']['status'], 'active')
        with self.store.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM embeddings').fetchone()[0], 0)
            self.assertEqual(conn.execute('SELECT count(*) FROM memory_fts WHERE memory_id IN (?, ?)', (relation, task)).fetchone()[0], 0)
        reopened = MemoryService(Storage(self.path))
        self.assertEqual({m.id for m in reopened.recall(self.sid, '海报')}, {unrelated})

    def test_single_legacy_completion_remains_compatible(self):
        mid = self.add('relationship_progress', '海报初稿未履行')
        result = self.complete(None, target_memory_id=mid, memory_type='relationship_progress')
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.status()[mid], 'completed')

    def test_stale_sibling_prevents_partial_completion(self):
        first = self.add('open_thread', '初稿尚待发送')
        second = self.add('relationship_progress', '初稿承诺未履行')
        snapshot = self.context()
        self.store.update_memory_item(second, self.visitor, self.card.id, self.sid, content='用户手动修正为终稿')
        result = self.complete([first, second], snapshot)
        self.assertEqual(result.rejected, ['stale_or_unknown_target'])
        self.assertTrue(all(s == 'active' for s in self.status().values()))
        self.assertEqual(self.store.memory_history(first), [])

    def test_write_failure_rolls_back_every_copy_and_history(self):
        first = self.add('open_thread', '初稿尚待发送')
        second = self.add('relationship_progress', '初稿承诺未履行')
        original = self.store.change_memory
        def fail_second(mid, *args, **kwargs):
            if mid == second:
                raise RuntimeError('injected write failure')
            return original(mid, *args, **kwargs)
        with patch.object(self.store, 'change_memory', side_effect=fail_second):
            with self.assertRaises(RuntimeError):
                self.complete([first, second])
        self.assertEqual(self.status(), {first: 'active', second: 'active'})
        self.assertEqual(self.store.memory_history(first), [])

    def test_other_character_target_invalidates_whole_group(self):
        own = self.add('open_thread', '当前角色约定')
        other = self.store.create_or_get_session(self.visitor, 'gu_yao')
        hidden = self.store.add_memory(self.visitor, other, 'gu_yao', 'relationship_progress', '另一角色约定', .9, None)
        context = self.context()
        context['memories'].append(dict(id=hidden, revision=1))
        result = self.complete([own, hidden], context)
        self.assertEqual(result.rejected, ['stale_or_unknown_target'])
        self.assertEqual(self.status()[own], 'active')

    def test_non_task_or_roleplay_target_invalidates_whole_group(self):
        own = self.add('open_thread', '现实海报约定')
        fact = self.add('user_preference', '用户喜欢海报设计')
        fictional = self.add('open_thread', '剧本海报约定', subject='roleplay')
        for mid, reason in [(fact, 'incompatible_target'), (fictional, 'incompatible_subject')]:
            result = self.complete([own, mid])
            self.assertEqual(result.rejected, [reason])
            self.assertTrue(all(s == 'active' for s in self.status().values()))

    def test_unknown_subject_cannot_complete_roleplay_target(self):
        mid = self.add('open_thread', '剧本海报约定', subject='roleplay')
        self.assertEqual(self.complete([mid], subject='unknown').rejected, ['incompatible_subject'])

    def test_malformed_or_oversized_group_is_not_silently_trimmed(self):
        mid = self.add('open_thread', '海报未发送')
        for ids in [[], mid, [mid, 4], [mid, ''], [mid] * 41]:
            self.assertEqual(self.complete(ids).rejected, ['invalid_completion_targets'])
            self.assertEqual(self.status()[mid], 'active')
        self.assertEqual(self.complete([mid], target_memory_id='different').rejected, ['invalid_completion_targets'])

    def test_duplicate_ids_and_replay_do_not_duplicate_history(self):
        mid = self.add('open_thread', '海报未发送')
        context = self.context()
        self.assertEqual(self.complete([mid, mid], context).changed_count, 1)
        self.assertEqual(self.complete([mid], context).changed_count, 0)
        self.assertEqual(len(self.store.memory_history(mid)), 1)

    def test_many_copies_fit_one_operation_instead_of_five_item_truncation(self):
        ids = [self.add('open_thread', f'同一约定旧副本{i}') for i in range(7)]
        self.assertEqual(self.complete(ids).changed_count, 7)
        self.assertTrue(all(s == 'completed' for s in self.status().values()))

    def test_current_user_evidence_is_required_for_whole_group(self):
        ids = [self.add('open_thread', '海报未发送'), self.add('relationship_progress', '约定未履行')]
        for changes in [dict(evidence_text='助手声称完成'), dict(evidence_text=''), dict(confidence=.7)]:
            self.assertEqual(self.complete(ids, **changes).changed_count, 0)
        self.assertTrue(all(s == 'active' for s in self.status().values()))

    def test_role_wide_task_requires_user_evidence_and_confidence(self):
        text = '聊点别的'
        source = self.store.add_message(self.sid, self.visitor, self.card.id, 'user', text)
        for evidence, confidence in [('', .9), ('助手建议海报下周发', .9), (text, .7)]:
            result = self.memory.apply_extracted(self.visitor, self.sid, self.card.id, source, [dict(
                operation='add', memory_type='open_thread', content='下周发海报', evidence_text=evidence,
                subject='user', memory_scope='character', confidence=confidence, importance=.7)])
            self.assertEqual(result.rejected, ['ungrounded_change'])
        self.assertEqual(self.memory.list_memories(self.sid), [])

    def test_character_commitment_survives_session_change_without_role_leak(self):
        text = '我答应下次把海报发给你'
        source = self.store.add_message(self.sid, self.visitor, self.card.id, 'user', text)
        result = self.memory.apply_extracted(self.visitor, self.sid, self.card.id, source, [dict(
            operation='add', memory_type='open_thread', content=text, evidence_text=text,
            subject='user', memory_scope='character', confidence=.9, importance=.7)])
        mid = result.records[0][0]
        with self.store.connect() as conn:
            conn.execute('INSERT INTO sessions(id, visitor_id, character_id) VALUES (?, ?, ?)',
                         ('new_session', self.visitor, self.card.id))
        self.assertIn(mid, {m.id for m in self.memory.recall('new_session', '海报')})
        other = self.store.create_or_get_session(self.visitor, 'gu_yao')
        self.assertNotIn(mid, {m.id for m in self.memory.recall(other, '海报')})

    def test_manual_legacy_completion_and_non_task_rejection(self):
        legacy = self.add('relationship_progress', '旧约定尚未履行')
        preference = self.add('user_preference', '喜欢茶')
        with TestClient(create_app(storage=self.store)) as client:
            path = f'/api/sessions/{self.sid}/memory/items/'
            self.assertEqual(client.patch(path + legacy, json=dict(status='completed', expected_revision=1)).status_code, 200)
            self.assertEqual(client.patch(path + preference, json=dict(status='completed', expected_revision=1)).status_code, 422)
