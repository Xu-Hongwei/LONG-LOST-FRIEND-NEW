"""Preference duration is admission policy; lifetime comes from persisted expiry."""
from datetime import timedelta
import json

from campus_lite.characters import CharacterStore
from campus_lite.features.relationship.bond import CharacterBondService
from campus_lite.features.relationship.memory import MemoryService
from campus_lite.features.relationship.memory_policy import parse_time
from campus_lite.llm_parts.parsing import LlmParsingMixin
from campus_lite.llm_parts.relationship_prompt import bond_analysis_context
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class PreferenceMemoryTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.test_root / 'preferences.db'
        self.store = Storage(self.path)
        self.memory = MemoryService(self.store)
        self.visitor, _ = self.store.resolve_visitor('synthetic')
        self.card = CharacterStore().get('lin_wanzhi')
        self.sid = self.store.create_or_get_session(self.visitor, self.card.id)
        self.other = self.store.create_or_get_session(self.visitor, 'gu_yao')

    def apply(self, text='我喜欢绿茶', context=None, source_time=None, **changes):
        source = self.store.add_message(self.sid, self.visitor, self.card.id, 'user', text)
        if source_time:
            with self.store.connect() as conn:
                conn.execute('UPDATE messages SET created_at=? WHERE id=?', (source_time, source))
        item = dict(operation='add', memory_type='user_preference', content=text, evidence_text=text,
                    confidence=.95, importance=.8, subject='user', memory_scope='global',
                    preference_horizon='durable', preference_target='general') | changes
        parsed = LlmParsingMixin()._parse_memory_json(json.dumps([item]))
        return self.memory.apply_extracted(self.visitor, self.sid, self.card.id, source, parsed, context)

    def items(self):
        return {m.id: m for m in self.memory.list_memories(self.sid)}

    def snapshot(self, text='绿茶'):
        return self.memory.extraction_context(self.sid, text, self.card)

    def test_missing_turn_uncertain_or_invalid_duration_cannot_persist(self):
        for horizon in [None, '', 'turn', 'uncertain', 'forever', [], {}]:
            result = self.apply('这题只输出三行', preference_horizon=horizon)
            self.assertEqual(result.rejected, ['non_reusable_preference'])
        self.assertEqual(self.items(), {})

    def test_pronoun_correction_keeps_current_quote_and_visible_old_reference(self):
        old = '我日常喜欢喝无糖豆浆'
        mid = self.apply(old).records[0][0]
        current = '我并不讨厌甜饮，只是日常更常选原来告诉你的那种'
        result = self.apply(current, operation='replace', target_memory_id=mid, context=self.snapshot())
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.items()[mid].content, current)
        refs = self.memory.history.preference_references(self.other, self.memory.profile(self.other))
        self.assertEqual(refs, {mid: [old]})
        self.assertEqual(self.snapshot()['preference_references'], refs)
        stranger, _ = self.store.resolve_visitor('stranger')
        stranger_session = self.store.create_or_get_session(stranger, self.card.id)
        self.assertEqual(self.memory.history.preference_references(stranger_session, list(self.items().values())), {})
        self.apply('撤销这个偏好', operation='retract', target_memory_id=mid, context=self.snapshot())
        self.assertEqual(self.memory.history.preference_references(self.sid, list(self.items().values())), {})

    def test_private_old_preference_is_not_exposed_when_current_scope_widens(self):
        mid = self.apply('我在你这里喜欢喝秘密配方', memory_scope='character').records[0][0]
        self.apply('原来那种可以向所有角色提起', operation='replace', target_memory_id=mid,
                   context=self.snapshot(), memory_scope='global')
        current = list(self.items().values())
        self.assertEqual(self.memory.history.preference_references(self.other, current), {})
        self.assertEqual(self.memory.history.preference_references(self.sid, current)[mid], ['我在你这里喜欢喝秘密配方'])

    def test_explicit_replacement_does_not_restore_old_preference(self):
        mid = self.apply('我喜欢咖啡').records[0][0]
        self.apply('现在只喜欢绿茶', operation='replace', target_memory_id=mid, context=self.snapshot())
        self.assertEqual(self.memory.history.preference_references(self.sid, list(self.items().values())), {})

    def test_temporary_preferences_do_not_depend_on_query_and_expire(self):
        mid = self.apply('接下来72小时不做比喻', preference_horizon='temporary', ttl_hours=72).records[0][0]
        self.assertEqual([m.id for m in self.memory.temporary_preferences(self.sid)], [mid])
        self.assertEqual(self.memory.temporary_preferences(self.other), [])
        with self.store.connect() as conn:
            conn.execute("UPDATE memories SET expires_at='2020-01-01T00:00:00Z' WHERE id=?", (mid,))
        self.assertEqual(self.memory.temporary_preferences(self.sid), [])
        context = self.memory.history.recall(self.sid, '昨天的临时要求还在生效吗')
        self.assertTrue(any(item.get('memory_id') == mid and item['status'] == 'expired' for item in context['items']))

    def test_durable_preference_keeps_scope_without_expiry(self):
        mid = self.apply(ttl_hours=2).records[0][0]
        self.assertIsNone(self.items()[mid].expires_at)
        self.assertIn(mid, {m.id for m in self.memory.profile(self.other)})
        only = self.apply('以后你叫我北辰', memory_scope='character').records[0][0]
        self.assertNotIn(only, {m.id for m in self.memory.list_memories(self.other)})

    def test_temporary_preference_is_session_only_and_not_profile(self):
        text = '接下来两小时少问问题'
        mid = self.apply(text, preference_horizon='temporary', ttl_hours=2).records[0][0]
        row = self.items()[mid]
        self.assertEqual(row.memory_scope, 'session')
        self.assertEqual(parse_time(row.expires_at) - parse_time(row.source_created_at), timedelta(hours=2))
        self.assertNotIn(mid, {m.id for m in self.memory.profile(self.sid)})
        self.assertIn(mid, {m.id for m in self.memory.recall(self.sid, text)})
        self.assertEqual(self.memory.list_memories(self.other), [])
        with self.store.connect() as conn:
            conn.execute('INSERT INTO sessions(id,visitor_id,character_id) VALUES (?,?,?)', ('second', self.visitor, self.card.id))
        self.assertEqual(self.memory.list_memories('second'), [])

    def test_expiry_uses_source_time_and_caps_ttl_instead_of_processing_clock(self):
        for index, (ttl, expected) in enumerate([(None, 24), (999, 168), (-4, 1), (True, 24)]):
            mid = self.apply(f'临时偏好{index}', preference_horizon='temporary', ttl_hours=ttl,
                             source_time='2020-01-01 00:00:00').records[0][0]
            row = self.items()[mid]
            self.assertEqual(parse_time(row.expires_at) - parse_time(row.source_created_at), timedelta(hours=expected))
            self.assertEqual(row.status, 'expired')

    def test_expired_preference_leaves_text_vector_and_profile_after_restart(self):
        text = '临时安静'
        mid = self.apply(text, preference_horizon='temporary', source_time='2020-01-01 00:00:00').records[0][0]
        self.store.upsert_embedding('memory', mid, 'stub', [1., 0.])
        memory = MemoryService(Storage(self.path))
        self.assertEqual(memory.profile(self.sid), [])
        self.assertEqual(memory.recall(self.sid, text), [])
        self.assertEqual(memory.recall(self.sid, text, query_vector=[1., 0.], embedding_provider='stub'), [])
        self.assertEqual(memory.list_memories(self.sid)[0].status, 'expired')

    def test_temporary_exception_cannot_replace_durable_preference(self):
        mid = self.apply('我喜欢你详细解释', memory_scope='character').records[0][0]
        result = self.apply('今天先简短一点', operation='replace', target_memory_id=mid,
                            context=self.snapshot(), preference_horizon='temporary', ttl_hours=24)
        self.assertEqual(result.rejected, ['temporary_overrides_durable'])
        temp = self.apply('今天先简短一点', preference_horizon='temporary').records[0][0]
        self.assertIsNone(self.items()[mid].expires_at)
        self.assertIsNotNone(self.items()[temp].expires_at)
        self.assertEqual([m.id for m in self.memory.profile(self.sid)], [mid])

    def test_session_durable_preference_is_also_protected_from_temporary_replacement(self):
        mid = self.apply(memory_scope='session').records[0][0]
        result = self.apply('今天想喝水', operation='replace', target_memory_id=mid,
                            context=self.snapshot(), preference_horizon='temporary')
        self.assertEqual(result.rejected, ['temporary_overrides_durable'])

    def test_explicit_correction_and_retraction_of_legacy_preference_still_work(self):
        mid = self.store.add_memory(self.visitor, self.sid, self.card.id, 'user_preference', '喜欢咖啡', .9, None, subject='user')
        result = self.apply('我现在不喜欢咖啡了，只喜欢绿茶', operation='replace', target_memory_id=mid, context=self.snapshot())
        self.assertEqual(result.changed_count, 1)
        result = self.apply('请撤销这个偏好', operation='retract', target_memory_id=mid,
                            context=self.snapshot(), preference_horizon=None)
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.memory.profile(self.sid), [])

    def test_temporary_restore_remains_temporary_and_cannot_widen_scope(self):
        mid = self.apply('暂时少追问', preference_horizon='temporary', source_time='2020-01-01 00:00:00').records[0][0]
        result = self.apply('接下来两小时仍请少追问', operation='restore', target_memory_id=mid,
                            context=self.snapshot(), preference_horizon='temporary', ttl_hours=2)
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.items()[mid].status, 'active')
        self.assertEqual(self.items()[mid].memory_scope, 'session')
        self.assertIsNotNone(self.items()[mid].expires_at)

    def test_manual_reactivation_does_not_make_temporary_preference_permanent(self):
        mid = self.apply('临时简短', preference_horizon='temporary', source_time='2020-01-01 00:00:00').records[0][0]
        self.store.update_memory_item(mid, self.visitor, self.card.id, self.sid, status='active', expected_revision=1)
        self.assertEqual(self.items()[mid].status, 'active')
        self.assertIsNotNone(self.items()[mid].expires_at)
        self.assertEqual(self.memory.profile(self.sid), [])

    def test_stale_correction_keeps_manual_edit(self):
        mid = self.apply().records[0][0]
        context = self.snapshot()
        self.store.update_memory_item(mid, self.visitor, self.card.id, self.sid, content='手动确认喜欢水')
        result = self.apply('改成喜欢咖啡', operation='replace', target_memory_id=mid, context=context)
        self.assertEqual(result.rejected, ['stale_or_unknown_target'])
        self.assertEqual(self.items()[mid].content, '手动确认喜欢水')

    def test_legacy_bond_preference_cannot_reenter_reply_or_analysis_context(self):
        bond = CharacterBondService(self.store)
        previous = dict(bond.default_bond(self.card), interaction_preferences='旧错误偏好：所有问题都只回答没有')
        self.store.upsert_character_bond(self.visitor, self.card.id, previous)
        loaded = bond.get_bond(self.visitor, self.card.id, self.card)
        self.assertNotIn('所有问题都只回答没有', bond.bond_to_prompt(loaded))
        self.assertNotIn('interaction_preferences', bond_analysis_context(loaded))
        self.assertIn('interaction_preferences', loaded)  # API compatibility, not a prompt source.

    def test_character_target_overrides_wrong_global_scope_and_other_target_is_not_written(self):
        mid = self.apply('只在你这里喜欢听原因', preference_target='current_character').records[0][0]
        self.assertEqual(self.items()[mid].memory_scope, 'character')
        self.assertEqual(self.memory.recall(self.other, '原因'), [])
        for target, reason in [('other_character', 'other_character_preference'), (None, 'unknown_preference_target')]:
            result = self.apply('和另一个角色先看结论', preference_target=target)
            self.assertEqual(result.rejected, [reason])
        self.assertEqual(len(self.items()), 1)

    def test_correcting_global_preference_narrows_owner_and_survives_restart(self):
        # A global record may originally have been created by the OTHER character.
        mid = self.store.add_memory(self.visitor, self.other, 'gu_yao', 'user_preference',
                                    '先看结论', .95, None, subject='user', memory_scope='global')
        self.store.upsert_embedding('memory', mid, 'stub', [1., 0.])
        result = self.apply('只在你这里先看结论', operation='replace', target_memory_id=mid,
                            context=self.snapshot(), preference_target='current_character')
        self.assertEqual(result.changed_count, 1)
        self.store.upsert_embedding('memory', mid, 'stub', [1., 0.])
        memory = MemoryService(Storage(self.path))
        self.assertEqual(memory.list_memories(self.sid)[0].memory_scope, 'character')
        self.assertEqual(memory.list_memories(self.other), [])
        self.assertEqual(memory.profile(self.other), [])
        self.assertEqual(memory.recall(self.other, '结论'), [])
        self.assertEqual(memory.recall(self.other, '结论', query_vector=[1., 0.], embedding_provider='stub'), [])
        history = self.store.memory_history(mid)
        self.assertEqual(history[0]['snapshot']['memory_scope'], 'global')

    def test_general_target_cannot_widen_existing_character_preference(self):
        mid = self.apply('只在你这里说详细点', preference_target='current_character').records[0][0]
        result = self.apply('我现在喜欢简短说明', operation='replace', target_memory_id=mid,
                            context=self.snapshot(), preference_target='general', memory_scope='global')
        self.assertEqual(result.changed_count, 1)
        self.assertEqual(self.items()[mid].memory_scope, 'character')

    def test_preference_body_uses_evidence_not_invented_order_counts_or_intensity(self):
        cases = [
            ('和你聊天时，我喜欢听一点原因。', '用户要求先解释再结论，每次必须三句话'),
            ('平时请简短一些。', '用户要求所有问题只回答一句'),
            ('谈到工作时少问私人问题，其他话题不受限。', '用户禁止任何提问'),
            ('以后先给结论，再给两条依据。', '用户偏好简短回答'),
        ]
        for text, invented in cases:
            result = self.apply(text, content=invented, preference_target='current_character')
            row = self.items()[result.records[0][0]]
            self.assertEqual(row.content, text)
            self.assertEqual(result.records[0][1], text)  # Embedding input also stays faithful.
            self.assertEqual(row.evidence_text, text)

    def test_correction_uses_quote_and_restore_cannot_rewrite_it(self):
        mid = self.apply('平时喜欢咖啡').records[0][0]
        text = '现在不喜欢咖啡了，只喜欢绿茶'
        result = self.apply(text, content='用户只喜欢早上喝绿茶，不能加糖', operation='replace',
                            target_memory_id=mid, context=self.snapshot())
        self.assertEqual(result.records, [(mid, text)])
        self.apply('撤销这个偏好', operation='retract', target_memory_id=mid, context=self.snapshot())
        result = self.apply('恢复刚才撤销的那个偏好', operation='restore', target_memory_id=mid,
                            content='必须每天喝三杯绿茶', context=self.snapshot())
        self.assertEqual(result.records, [(mid, text)])
        self.assertEqual(self.items()[mid].revision, 4)

    def test_long_preference_evidence_is_rejected_instead_of_truncating_conditions(self):
        text = '我喜欢解释' + '一' * 420 + '但不是每次都要'
        result = self.apply(text)
        self.assertEqual(result.rejected, ['preference_evidence_too_long'])
        self.assertEqual(self.items(), {})
        # At the supported boundary the condition at the end must remain intact.
        accepted = '我喜欢解释' + '一' * 408 + '但不是每次都要'
        self.assertEqual(len(accepted), 420)
        mid = self.apply(accepted, content='每次都详细解释').records[0][0]
        self.assertEqual(self.items()[mid].content, accepted)
