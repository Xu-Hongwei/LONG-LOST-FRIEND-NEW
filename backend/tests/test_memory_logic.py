"""Memory admission, event provenance and bounded conversational context."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from campus_lite.characters import CharacterStore
from campus_lite.composer import ComposeInput, ContextBudgetExceeded, ContextComposer, MAX_CONTEXT_BUDGET
from campus_lite.features.relationship.bond import CharacterBondService
from campus_lite.features.relationship.memory import MemoryService
from campus_lite.llm_parts.parsing import LlmParsingMixin
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class MemoryLogicTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.test_root / 'memory-logic.db')
        self.visitor, _ = self.storage.resolve_visitor('owner')
        self.card = CharacterStore().get('lin_wanzhi')
        self.session = self.storage.create_or_get_session(self.visitor, self.card.id)
        self.memory = MemoryService(self.storage)
        self.bond = CharacterBondService(self.storage)
        self.composer = ContextComposer()

    def message(self, text, role='user'):
        return self.storage.add_message(self.session, self.visitor, self.card.id, role, text)

    def extract(self, message, **changes):
        item = dict(memory_type='user_preference', content='用户喜欢茶', confidence=.9,
                    importance=.8, evidence_text='我喜欢茶', preference_horizon='durable', preference_target='general') | changes
        return self.memory.add_extracted(self.visitor, self.session, self.card.id, message, [item])

    def compose(self, **changes):
        data = dict(character=self.card, recent_messages=[], user_message='你好',
                    memories=[], recent_summary='', profile_memories=[], recall_memories=[])
        return self.composer.compose(ComposeInput(**(data | changes)))

    def event(self, message, evidence, previous=None, context=None):
        return self.bond.update_from_events(visitor_id=self.visitor, session_id=self.session,
            source_message_ids=[message], character=self.card,
            previous=previous or self.bond.get_bond(self.visitor, self.card.id, self.card),
            extracted=[dict(stance='assertion', target='current_relationship', boundary_fit='consistent', event_type='trust_signal', evidence_grade='explicit', evidence_text=evidence)],
            evidence_context=evidence if context is None else context)

    def test_parser_preserves_zero_and_defaults_only_missing_values(self):
        items = LlmParsingMixin()._parse_memory_json(json.dumps([
            dict(memory_type='user_preference', content='zero', confidence=0, importance=0),
            dict(memory_type='open_thread', content='missing')]))
        self.assertEqual((items[0]['confidence'], items[0]['importance']), (0, 0))
        self.assertEqual((items[1]['confidence'], items[1]['importance']), (.6, .5))

    def test_bad_numeric_item_does_not_discard_valid_sibling(self):
        for value in ['bad', float('nan'), float('inf')]:
            with self.subTest(value=value):
                items = LlmParsingMixin()._clean_memory_items([
                    dict(memory_type='user_preference', content='bad', confidence=value),
                    dict(memory_type='open_thread', content='valid', confidence=.7)])
                self.assertEqual([item['content'] for item in items], ['valid'])

    def test_missing_type_on_cancel_comes_from_exact_visible_snapshot(self):
        text = '我答应周末整理相册，尚未完成'
        mid = self.extract(self.message(text), memory_type='open_thread', content=text,
                           evidence_text=text, subject='user', memory_scope='session')[0][0]
        context = self.memory.extraction_context(self.session, '取消相册', self.card)
        cancel = '取消整理相册这件事，不做了'
        source = self.message(cancel)
        raw = dict(operation='retract', target_memory_id=mid, subject='user',
                   confidence=.95, importance=.7, evidence_text=cancel)
        parsed = LlmParsingMixin()._parse_memory_json(json.dumps([raw]), context)
        self.assertEqual(parsed[0]['memory_type'], 'open_thread')
        result = self.memory.apply_extracted(self.visitor, self.session, self.card.id, source, parsed, context)
        self.assertEqual(result.rejected, [])
        self.assertEqual(self.memory.list_memories(self.session)[0].status, 'retracted')
        repeated = self.memory.apply_extracted(self.visitor, self.session, self.card.id, source, parsed, context)
        self.assertEqual(repeated.rejected, ['stale_or_unknown_target'])

    def test_missing_type_is_not_inferred_for_unknown_targets_or_content_writes(self):
        from campus_lite.llm_parts.parsing import AnalysisFormatError
        context = dict(memories=[dict(id='known', memory_type='open_thread')])
        for changes in [dict(operation='retract', target_memory_id='unknown'),
                        dict(operation='add', target_memory_id='known', content='新内容'),
                        dict(operation='replace', target_memory_id='known', content='新内容'),
                        dict(operation='complete', target_memory_id='known', target_memory_ids=['unknown']),
                        dict(operation='retract', target_memory_id='known', memory_type='invented')]:
            with self.subTest(changes=changes), self.assertRaises(AnalysisFormatError):
                LlmParsingMixin()._parse_memory_json(json.dumps([changes]), context)

    def test_long_term_memory_requires_scores_and_current_user_evidence(self):
        source = self.message('我喜欢茶')
        for changes in [dict(confidence=0), dict(importance=0), dict(confidence=.79),
                        dict(evidence_text=''), dict(evidence_text='我喜欢咖啡')]:
            with self.subTest(changes=changes):
                self.assertEqual(self.extract(source, **changes), [])
        self.assertEqual(self.memory.profile(self.session), [])
        self.assertEqual(len(self.extract(source)), 1)
        self.assertEqual(self.memory.profile(self.session)[0].source_message_id, source)

    def test_model_json_evidence_survives_parser_and_reaches_storage(self):
        source = self.message('我喜欢茶')
        items = LlmParsingMixin()._parse_memory_json(json.dumps([
            dict(memory_type='user_preference', preference_horizon='durable', preference_target='general', content='用户喜欢茶', confidence=.9,
                 importance=.8, evidence_text='我喜欢茶')]))
        stored = self.memory.add_extracted(self.visitor, self.session, self.card.id, source, items)
        self.assertEqual(len(stored), 1)

    def test_assistant_missing_and_other_session_sources_cannot_ground_profile(self):
        other = self.storage.create_or_get_session(self.visitor, 'other-character')
        wrong = self.storage.add_message(other, self.visitor, 'other-character', 'user', '我喜欢茶')
        for source in [None, 'missing', self.message('我喜欢茶', 'assistant'), wrong]:
            self.assertEqual(self.extract(source), [])

    def test_unconfirmed_assistant_suggestion_does_not_create_a_task(self):
        self.assertEqual(len(self.extract(None, memory_type='open_thread', confidence=.6,
                         evidence_text='', content='当前会话待确认周末去看展')), 0)
        self.assertEqual(self.memory.profile(self.session), [])

    def test_user_confirmed_pending_task_has_grounded_source(self):
        text = '我答应下周整理采购清单'
        source = self.message(text)
        records = self.extract(source, memory_type='open_thread', content=text, evidence_text=text,
                               confidence=.9, subject='user', memory_scope='session')
        self.assertEqual(len(records), 1)
        self.assertEqual(self.memory.list_memories(self.session)[0].evidence_text, text)

    def test_current_turn_evidence_excludes_old_user_and_assistant_text(self):
        old = '我信任你'
        first, _ = self.event(self.message(old), old)
        current = self.message('今天吃什么')
        context = self.bond._evidence_context([dict(role='user', content=old)], '今天吃什么', old)
        second, diagnostic = self.event(current, old, context=context)
        self.assertEqual(diagnostic['accepted_events_count'], 0)
        self.assertEqual(second['trust_level'], first['trust_level'])
        self.assertEqual(len(self.storage.list_relationship_events(self.visitor, self.card.id)), 1)

    def test_forged_context_cannot_override_source_message(self):
        _, diagnostic = self.event(self.message('今天吃什么'), '我信任你')
        self.assertEqual(diagnostic['rejected_event_reasons'], {'evidence_not_in_source': 1})

    def test_missing_assistant_and_other_session_sources_cannot_ground_bond(self):
        other = self.storage.create_or_get_session(self.visitor, 'other-character')
        wrong = self.storage.add_message(other, self.visitor, 'other-character', 'user', '我信任你')
        for source in ['missing', self.message('我信任你', 'assistant'), wrong]:
            _, diagnostic = self.event(source, '我信任你')
            self.assertEqual(diagnostic['rejected_event_reasons'], {'evidence_not_in_source': 1})

    def test_concurrent_replays_apply_one_delta(self):
        text = '我信任你'
        source = self.message(text)
        initial = self.bond.ensure_bond(self.visitor, self.card.id, self.card)
        barrier = Barrier(4)
        def replay(_):
            barrier.wait(timeout=10)
            return self.event(source, text, previous=initial)[1]['accepted_events_count']
        with ThreadPoolExecutor(max_workers=4) as pool:
            counts = list(pool.map(replay, range(4)))
        self.assertEqual(sum(counts), 1)
        current = self.bond.get_bond(self.visitor, self.card.id, self.card)
        self.assertAlmostEqual(current['trust_level'], initial['trust_level'] + .02)

    def test_same_source_is_idempotent_and_repeated_confirmation_does_not_farm_points(self):
        text = '我信任你'
        source = self.message(text)
        initial = self.bond.default_bond(self.card)
        first, _ = self.event(source, text, previous=initial)
        persisted = self.bond.get_bond(self.visitor, self.card.id, self.card)
        second, diagnostic = self.event(source, text, previous=initial)
        self.assertEqual(second, persisted)
        self.assertEqual(diagnostic['rejected_event_reasons'], {'duplicate_source': 1})
        third, diagnostic = self.event(self.message(text), text)
        self.assertEqual(diagnostic['accepted_events_count'], 1)
        self.assertAlmostEqual(third['trust_level'], first['trust_level'])

    def test_deduplication_is_not_limited_to_recent_24_events(self):
        source = self.message('我信任你')
        self.event(source, '我信任你')
        for index in range(25):
            text = f'我信任你的承诺{index}'
            self.event(self.message(text), text)
        _, diagnostic = self.event(source, '我信任你')
        self.assertEqual(diagnostic['rejected_event_reasons'], {'duplicate_source': 1})

    def test_event_write_failure_rolls_back_bond_and_allows_retry(self):
        text = '我信任你'
        source = self.message(text)
        self.bond.ensure_bond(self.visitor, self.card.id, self.card)
        before = self.bond.get_bond(self.visitor, self.card.id, self.card)
        with patch.object(self.storage, 'add_relationship_event', side_effect=OSError('write failed')):
            with self.assertRaises(OSError):
                self.event(source, text)
        self.assertEqual(self.bond.get_bond(self.visitor, self.card.id, self.card), before)
        self.assertFalse(self.storage.relationship_source_recorded(self.visitor, self.card.id, source))
        _, diagnostic = self.event(source, text)
        self.assertEqual(diagnostic['accepted_events_count'], 1)

    def test_explicit_empty_recall_stays_empty_and_profile_is_not_duplicated(self):
        self.extract(self.message('我喜欢茶'))
        profile = self.memory.profile(self.session)
        slots = self.compose(memories=profile, profile_memories=profile, recall_memories=[])
        recalled = next(slot.content for slot in slots if slot.key == 'memory.recall')
        self.assertNotIn('用户喜欢茶', recalled)
        slots = self.compose(memories=profile, profile_memories=profile, recall_memories=profile)
        self.assertEqual(self.composer.render_messages(slots)[0]['content'].count('我喜欢茶'), 1)

    def test_omitted_lists_preserve_legacy_caller_fallback(self):
        self.extract(self.message('我喜欢茶'))
        slots = self.compose(memories=self.memory.profile(self.session), profile_memories=None, recall_memories=None)
        self.assertIn('我喜欢茶', self.composer.render_messages(slots)[0]['content'])

    def test_memory_items_are_budgeted_individually_and_references_are_labeled(self):
        self.extract(self.message('我喜欢茶'))
        item = self.memory.profile(self.session)[0]
        long = item.model_copy(update=dict(id='long', content='很长的相关信息' * 500, evidence_text=''))
        slots = self.compose(recall_memories=[long, item], preference_references={item.id: ['我原先喜欢绿茶']})
        self.assertFalse(next(s.included for s in slots if s.key == 'memory.recall'))
        kept = next(s for s in slots if s.key == 'memory.recall.1')
        self.assertTrue(kept.included)
        self.assertIn('我喜欢茶', kept.content)
        self.assertIn('不自动恢复旧偏好', kept.content)

    def test_temporary_preference_is_present_once_with_expiry_under_history_pressure(self):
        self.extract(self.message('我喜欢茶'))
        item = self.memory.profile(self.session)[0].model_copy(update=dict(memory_scope='session', expires_at='2099-01-01T00:00:00Z'))
        history = [dict(role='user' if i % 2 == 0 else 'assistant', content='旧消息' * 100) for i in range(12)]
        slots = self.compose(recent_messages=history, recall_memories=[item], profile_memories=[item], temporary_preferences=[item])
        rendered = self.composer.render_messages(slots)[0]['content']
        self.assertEqual(rendered.count('我喜欢茶'), 1)
        self.assertIn('有效至：2099', rendered)
        self.assertEqual(self.composer.render_messages(slots)[-3:-1], history[-2:])

    def test_long_history_keeps_latest_complete_turn_and_manual_boundary(self):
        history = [dict(role='user' if i % 2 == 0 else 'assistant', content=f'{i}：' + '这是最近的对话。' * 25) for i in range(10)]
        slots = self.compose(recent_messages=history, manual_note='不要再问我的学校')
        messages = self.composer.render_messages(slots)
        self.assertEqual(messages[-3:-1], history[-2:])
        self.assertIn('不要再问我的学校', messages[0]['content'])
        self.assertNotIn('chat.recent_messages', messages[0]['content'])
        self.assertLessEqual(4 + sum(slot.token_budget for slot in slots if slot.included), MAX_CONTEXT_BUDGET)
        for index in range(5):
            turn = [s.included for s in slots if s.key.startswith(f'chat.recent_messages.{index}.')]
            self.assertEqual(len(set(turn)), 1)

    def test_large_card_cannot_force_budget_overflow(self):
        card = self.card.model_copy(update=dict(bio='背景' * 600, personality='性格' * 1000, system_prompt='设定' * 1000))
        slots = self.compose(character=card)
        self.assertLessEqual(4 + sum(slot.token_budget for slot in slots if slot.included), MAX_CONTEXT_BUDGET)
        self.assertTrue(next(s.included for s in slots if s.key == 'persona.identity'))
        self.assertTrue(next(s.included for s in slots if s.key == 'persona.boundaries'))
        self.assertTrue(any(not s.included for s in slots))

    def test_long_previous_answer_fits_without_truncating_required_turn(self):
        history = [dict(role='user', content='请展开解释日志的用途'),
                   dict(role='assistant', content='日志' * 800)]
        slots = self.compose(recent_messages=history, user_message='那提示信息呢？')
        self.assertEqual(self.composer.render_messages(slots)[-3:-1], history)
        self.assertLessEqual(4 + sum(s.token_budget for s in slots if s.included), MAX_CONTEXT_BUDGET)

    def test_builtin_cards_keep_latest_turn_within_budget(self):
        history = [dict(role='user', content='我们周末去看展'), dict(role='assistant', content='好，我记得这个约定。')]
        for card in CharacterStore().list_cards():
            with self.subTest(card=card.id):
                slots = self.compose(character=card, recent_messages=history)
                self.assertEqual(self.composer.render_messages(slots)[-3:-1], history)
                self.assertLessEqual(4 + sum(slot.token_budget for slot in slots if slot.included), MAX_CONTEXT_BUDGET)

    def test_required_content_is_rejected_instead_of_silently_truncated(self):
        for changes in [dict(user_message='字' * 4000), dict(manual_note='字' * 4000),
                        dict(recent_messages=[dict(role='user', content='字' * 4000), dict(role='assistant', content='好')])]:
            with self.subTest(changes=list(changes)), self.assertRaises(ContextBudgetExceeded):
                self.compose(**changes)

    def test_long_ascii_token_is_not_treated_as_one_word(self):
        with self.assertRaises(ContextBudgetExceeded):
            self.compose(user_message='a' * 16000)
