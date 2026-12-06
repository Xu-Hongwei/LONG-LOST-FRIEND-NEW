"""Scoring invariants, durable provenance and game-like progression pacing."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from campus_lite.characters import CharacterStore
from campus_lite.features.relationship.bond import CharacterBondService
from campus_lite.features.relationship.bond_policy import CONTEXT_FIELDS, DIMENSIONS, ZERO, score_events
from campus_lite.storage import Storage
from test_support import OfflineTestCase


def event(kind='trust_signal', text='我信任你', **changes):
    return dict(event_type=kind, evidence_text=text, evidence_grade='explicit', **CONTEXT_FIELDS) | changes


class BondPolicyTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.test_root / 'bond.db')
        self.visitor, _ = self.storage.resolve_visitor('synthetic')
        self.card = CharacterStore().get('lin_wanzhi')
        self.session = self.storage.create_or_get_session(self.visitor, self.card.id)
        self.service = CharacterBondService(self.storage)
        self.service.ensure_bond(self.visitor, self.card.id, self.card)
        self.initial = self.service.get_bond(self.visitor, self.card.id, self.card)

    def turn(self, events, day=1, source=None, previous=None, session=None):
        session = session or self.session
        text = '；'.join(e['evidence_text'] for e in events) or '今天天气怎样'
        if source is None:
            source = self.storage.add_message(session, self.visitor, self.card.id, 'user', text)
            with self.storage.connect() as conn:
                conn.execute('UPDATE messages SET created_at=? WHERE id=?', (f'2026-12-{day:02}T12:00:00+00:00', source))
        return self.service.update_from_events(visitor_id=self.visitor, session_id=session,
            source_message_ids=[source], character=self.card, previous=previous or self.initial,
            extracted=events, evidence_context=text)

    def test_preferences_and_distress_are_context_without_points(self):
        result, diag = self.turn([event('preference_confirmed', '请先听我说'), event('emotional_disclosure', '我很难过')])
        self.assertEqual(diag['applied_delta'], ZERO)
        self.assertEqual(diag['scored_events_count'], 0)
        self.assertEqual(result['condition_code'], 'steady')
        self.assertEqual(result['interaction_preferences'], self.initial['interaction_preferences'])
        self.assertEqual(result['trust_notes'], self.initial['trust_notes'])

    def test_non_current_or_missing_semantic_fields_fail_closed(self):
        for field, value in [('stance', 'quotation'), ('stance', 'hypothetical'), ('stance', 'withdrawn'),
                             ('target', 'personal_fact'), ('target', 'roleplay'), ('target', 'third_party'),
                             ('boundary_fit', 'conflicting'), ('boundary_fit', 'unclear'), ('stance', '')]:
            with self.subTest(field=field, value=value):
                result, diag = self.turn([event(**{field: value})])
                self.assertEqual(diag['accepted_events_count'], 0)
                self.assertEqual(result, self.initial)

    def test_daily_limit_and_seven_day_exact_evidence_cooldown(self):
        first, _ = self.turn([event()])
        same_day, diag = self.turn([event(text='你很可靠')])
        self.assertEqual(first['trust_level'], same_day['trust_level'])
        self.assertEqual(diag['event_decisions'][0]['reason'], 'daily_event_limit')
        repeated, diag = self.turn([event()], day=2)
        self.assertEqual(first['trust_level'], repeated['trust_level'])
        self.assertEqual(diag['event_decisions'][0]['reason'], 'repeated_evidence')
        after_week, _ = self.turn([event()], day=8)
        self.assertAlmostEqual(after_week['trust_level'], .34)

    def test_same_turn_positive_type_limit_and_negative_precedence(self):
        events = [event(text='可靠'), event(text='值得信赖'), event('shared_context', '我们做完了')]
        delta = score_events(events, [], self.initial, '2026-12-01T00:00:00Z')
        self.assertEqual(delta, dict(ZERO, trust_level=.02, closeness_level=.01))
        events += [event('negative_feedback', '我很失望'), event('boundary_violation', '你反复越界'),
                   event('boundary_violation', '又发生一次')]
        delta = score_events(events, [], self.initial, '2026-12-01T00:00:00Z')
        self.assertEqual(delta, dict(trust_level=-.05, closeness_level=-.02, boundary_safety=-.06))
        self.assertTrue(all(e['evaluation']['reason'] == 'positive_growth_paused' for e in events[:3]))

    def test_acceptance_punctuation_replay_does_not_promote_or_spend_next_days_quota(self):
        first, _ = self.turn([event(text='我信任你这次解释中区分用途的判断'),
                              event('shared_context', '刚才我们把文件命名的讨论完成了')])
        # Old v2 persisted events have no source fingerprint. They still compare
        # using canonical evidence without resetting their daily quotas/history.
        with self.storage.connect() as conn:
            conn.execute("UPDATE relationship_events SET evaluation_json=json_remove(evaluation_json,'$.source_fingerprints')")
        repeated, diag = self.turn([event(text='我信任你这次解释中区分用途的判断。'),
                                   event('shared_context', '刚才我们把文件命名的讨论完成了。')], day=2)
        self.assertEqual(diag['applied_delta'], ZERO)
        self.assertTrue(all(e['reason'] == 'repeated_evidence' for e in diag['event_decisions']))
        self.assertEqual(repeated['stage_code'], 'initial')
        fresh, diag = self.turn([event(text='我信任你对切片规则的说明'),
                                event('shared_context', '切片规则的讨论已经完成')], day=2)
        self.assertEqual(diag['applied_delta'], dict(ZERO, trust_level=.02, closeness_level=.01))
        self.assertEqual(fresh['stage_code'], 'familiar')

    def test_identical_source_with_different_excerpts_is_still_a_repeat_after_restart(self):
        text = '你解释得很清楚，我愿意信任你的判断。'
        def send(excerpt, day):
            source = self.storage.add_message(self.session, self.visitor, self.card.id, 'user', text)
            with self.storage.connect() as conn:
                conn.execute('UPDATE messages SET created_at=? WHERE id=?', (f'2026-12-{day:02} 12:00:00', source))
            return self.turn([event(text=excerpt, source_fingerprints=['untrusted-model-value'])], source=source)
        send('我愿意信任你的判断', 1)
        self.service = CharacterBondService(Storage(self.storage.db_path))
        _, diag = send('你解释得很清楚，我愿意信任你的判断。', 2)
        self.assertEqual(diag['applied_delta'], ZERO)
        self.assertEqual(diag['event_decisions'][0]['reason'], 'repeated_evidence')
        self.assertNotIn('untrusted-model-value', diag['event_decisions'][0]['source_fingerprints'])
        after_week, diag = send('你解释得很清楚，我愿意信任你的判断。', 8)
        self.assertAlmostEqual(after_week['trust_level'], .34)
        self.assertEqual(diag['event_decisions'][0]['reason'], 'applied')

    def test_evidence_identity_preserves_numbers_and_internal_symbols(self):
        from campus_lite.features.relationship.bond_policy import key
        self.assertEqual(key('“Ｉ trust you。”'), key('i trust you'))
        self.assertNotEqual(key('1.5小时'), key('15小时'))
        self.assertNotEqual(key('C++'), key('C'))
        self.assertNotEqual(key('不信任你'), key('信任你'))

    def test_relabeling_same_source_cannot_farm_a_different_dimension(self):
        first, _ = self.turn([event(text='我们完成了讨论，我信任你的判断')])
        repeated, diag = self.turn([event('shared_context', '我们完成了讨论，我信任你的判断')], day=2)
        self.assertEqual(diag['applied_delta'], ZERO)
        self.assertEqual(diag['event_decisions'][0]['reason'], 'repeated_evidence')
        self.assertEqual(repeated['closeness_level'], first['closeness_level'])
        fresh, diag = self.turn([event('shared_context', '今天完成了另一份预算讨论')], day=2)
        self.assertEqual(diag['applied_delta']['closeness_level'], .01)
        _, diag = self.turn([event('shared_context', '我们完成了讨论，我信任你的判断')], day=8)
        self.assertEqual(diag['applied_delta']['closeness_level'], .01)

    def test_stored_deltas_equal_actual_change_at_numeric_bounds(self):
        previous = dict(self.initial, trust_level=.995, boundary_safety=.01, closeness_level=.01)
        self.storage.upsert_character_bond(self.visitor, self.card.id, previous)
        result, diag = self.turn([event()])
        self.assertEqual(diag['applied_delta']['trust_level'], .005)
        stored = self.storage.list_relationship_events(self.visitor, self.card.id)[0]
        self.assertEqual(stored['applied_delta'], diag['applied_delta'])
        self.assertEqual(stored['evaluation']['policy_version'], 2)
        result, diag = self.turn([event('boundary_violation', '侵犯边界')])
        self.assertEqual(diag['applied_delta']['closeness_level'], -.01)
        self.assertEqual(diag['applied_delta']['boundary_safety'], -.01)
        self.assertEqual(result['boundary_safety'], 0.)

    def test_harm_persists_beyond_history_window_and_restart(self):
        harmed, _ = self.turn([event('boundary_violation', '你越过了我的边界')])
        for index in range(30):
            self.turn([event('preference_confirmed', f'偏好{index}')])
        self.service = CharacterBondService(Storage(self.storage.db_path))
        result, diag = self.turn([event(text='我又信任你了')], day=2)
        self.assertTrue(diag['progression_frozen'])
        self.assertEqual(result['condition_code'], 'strained')
        self.assertEqual(result['trust_level'], harmed['trust_level'])
        result, _ = self.turn([event('negative_feedback', '还是有些失望')])
        self.assertEqual(result['condition_code'], 'strained')

    def test_repair_requires_harm_and_does_not_reward_trust_or_promote(self):
        _, diag = self.turn([event('repair', '我接受这次调整')])
        self.assertEqual(diag['accepted_events_count'], 0)
        harmed, _ = self.turn([event('boundary_violation', '你伤害了我')])
        repaired, diag = self.turn([event('repair', '现在你改了，我接受这次修复')])
        self.assertEqual(repaired['condition_code'], 'repairing')
        self.assertEqual(repaired['trust_level'], harmed['trust_level'])
        self.assertEqual(diag['applied_delta'], dict(ZERO, boundary_safety=.02))
        self.assertFalse(diag['stage_changed'])
        _, diag = self.turn([event(text='重新信任')])
        self.assertEqual(diag['applied_delta'], ZERO)

    def test_same_turn_harm_cannot_be_cancelled_by_repair(self):
        self.turn([event('negative_feedback', '失望')])
        result, diag = self.turn([event('boundary_violation', '继续越界'), event('repair', '算了')])
        self.assertEqual(result['condition_code'], 'strained')
        self.assertIn('repair_without_resolved_harm', diag['rejected_event_reasons'])

    def test_repeated_repair_can_resolve_new_harm_without_bonus(self):
        for index in range(2):
            self.turn([event('boundary_violation', f'越界{index}')])
            result, diag = self.turn([event('repair', '我接受这次修复')])
            self.assertEqual(result['condition_code'], 'repairing')
            if index:
                self.assertEqual(diag['applied_delta'], ZERO)

    def test_empty_and_rejected_turn_replays_do_not_advance_settling(self):
        for events in [[], [event(stance='quotation')]]:
            self.storage.upsert_character_bond(self.visitor, self.card.id, dict(self.initial, condition_code='warming'))
            text = '；'.join(e['evidence_text'] for e in events) or '今天天气怎样'
            source = self.storage.add_message(self.session, self.visitor, self.card.id, 'user', text)
            once, _ = self.turn(events, source=source)
            replay, _ = self.turn(events, source=source)
            self.assertEqual(once['condition_settle_turns'], 1)
            self.assertEqual({k: v for k, v in replay.items() if k != 'updated_at'},
                             {k: v for k, v in once.items() if k != 'updated_at'})

    def test_ledger_and_events_rollback_with_bond(self):
        with patch.object(self.storage, 'finish_relationship_turn', side_effect=RuntimeError('injected')):
            with self.assertRaises(RuntimeError):
                self.turn([event()])
        self.assertEqual(self.service.get_bond(self.visitor, self.card.id, self.card), self.initial)
        self.assertEqual(self.storage.list_relationship_events(self.visitor, self.card.id), [])
        with self.storage.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM relationship_turns').fetchone()[0], 0)

    def test_stale_snapshot_cannot_overwrite_other_turn_dimensions(self):
        self.turn([event()])
        result, _ = self.turn([event('shared_context', '共同完成了清单')], previous=self.initial)
        self.assertEqual(result['trust_level'], .32)
        self.assertEqual(result['closeness_level'], .21)

    def test_concurrent_sessions_share_daily_limit(self):
        other_session = 'another_session'
        with self.storage.connect() as conn:
            conn.execute('INSERT INTO sessions(id, visitor_id, character_id) VALUES (?, ?, ?)',
                         (other_session, self.visitor, self.card.id))
        barrier = Barrier(2)
        def write(index):
            barrier.wait(timeout=5)
            return self.turn([event(text=f'信任{index}')], session=[self.session, other_session][index])
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(write, range(2)))
        result = self.service.get_bond(self.visitor, self.card.id)
        self.assertEqual(result['trust_level'], .32)
        self.assertEqual(len(self.storage.list_relationship_events(self.visitor, self.card.id)), 2)

    def test_genuine_evidence_on_multiple_days_reaches_familiar(self):
        for day in (1, 2):
            result, _ = self.turn([event(text=f'认可可靠表现{day}'), event('shared_context', f'完成共同约定{day}')], day)
        self.assertEqual(result['stage_code'], 'familiar')
        self.assertEqual(len(result['milestones']), 1)

    def test_stage_thresholds_need_v2_days_and_cannot_skip(self):
        history = []
        for day in range(1, 11):
            item = event(text=f'信任{day}', source_message_ids=[f'm{day}'])
            score_events([item], [], self.initial, f'2026-12-{day:02}T00:00:00Z')
            history.append(item)
        advance = self.service._next_stage
        self.assertEqual(advance('initial', .9, .9, .9, [], False), 'initial')
        self.assertEqual(advance('initial', .9, .9, .9, history, False), 'familiar')
        self.assertEqual(advance('familiar', .9, .9, .9, history[:4], False), 'familiar')
        self.assertEqual(advance('familiar', .9, .9, .9, history[:5], False), 'trusted')
        self.assertEqual(advance('trusted', .9, .9, .9, history[:9], False), 'trusted')
        self.assertEqual(advance('trusted', .9, .9, .9, history, False), 'close')
        self.assertEqual(advance('trusted', .9, .9, .9, history, True), 'trusted')

    def test_utc_day_boundaries_and_strong_evidence(self):
        first = event()
        score_events([first], [], self.initial, '2026-12-01T23:30:00Z')
        second = event(text='可靠', evidence_grade='strong')
        score_events([second], [first], self.initial, '2026-12-02T07:31:00+08:00')
        self.assertEqual(second['evaluation']['reason'], 'daily_event_limit')
        score_events([second], [first], self.initial, '2026-12-02T08:01:00+08:00')
        self.assertEqual(second['applied_delta']['trust_level'], .01)

    def test_english_boundary_confirmation_is_not_keyword_gated(self):
        _, diag = self.turn([event('boundary_respected', 'You stopped asking when I asked you to.')])
        self.assertEqual(diag['applied_delta']['boundary_safety'], .02)

    def test_context_only_turn_cannot_unlock_stage_from_old_scores(self):
        history = []
        for day in range(1, 6):
            item = event(text=f'可靠{day}')
            score_events([item], [], self.initial, f'2026-12-{day:02}T00:00:00Z')
            history.append(item)
        previous = dict(self.initial, stage_code='familiar', trust_level=.9, boundary_safety=.9)
        result, changed, _ = self.service.apply_events(previous, [event('preference_confirmed', '先听再说')], history, ZERO)
        self.assertFalse(changed)
        self.assertEqual(result['stage_code'], 'familiar')

    def test_nonfinite_scores_fall_back_and_old_stage_is_preserved(self):
        clean = self.service.normalize_bond(dict(self.initial, trust_level=float('nan'),
                       closeness_level=float('inf'), stage_code='trusted'))
        self.assertEqual(clean['trust_level'], .3)
        self.assertEqual(clean['closeness_level'], .2)
        self.assertEqual(clean['stage_code'], 'trusted')
