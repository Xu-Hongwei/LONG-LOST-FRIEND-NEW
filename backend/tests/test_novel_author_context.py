"""Author intent and edited prose must reach planning and generation."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from campus_lite.features.novel.chapter_planning import ACTION_FIELDS, REQUIRED_SCENE_FIELDS
from campus_lite.features.novel.concurrency import NovelOperationGuard, NovelConflictError

from campus_lite.characters import CharacterStore
from campus_lite.features.relationship.state import CharacterStateService
from campus_lite.features.relationship.bond import CharacterBondService
from campus_lite.novel import NovelService
from campus_lite.schemas import NovelProjectCreateRequest
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class NovelAuthorContextTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.test_root / 'author.db')
        card = CharacterStore().get('lin_wanzhi')
        visitor, _ = self.storage.resolve_visitor('author-context')
        session = self.storage.create_or_get_session(visitor, card.id)
        self.service = NovelService(CharacterStateService(self.storage), CharacterBondService(self.storage), self.storage)
        self.outline = '第一章发现凭条；第二章预约档案馆；第三章查明缺页来历。'
        self.project = self.service.create_project(card, visitor, session, [], [], [], NovelProjectCreateRequest(outline=self.outline))
        self.first = self.project.chapters[0].id

    def test_author_outline_reaches_initial_event_pool_and_rolling_planners(self):
        p = self.storage.get_novel_project(self.project.id)
        canvas = json.loads(p['story_canvas_json'])
        chapters = self.storage.list_novel_chapters(p['id'])
        sources = [self.service._canvas_source(p, {}, [], canvas),
                   self.service._initial_canvas_source(p, {}, []),
                   self.service._event_pool_delta_source(p, canvas, chapters, 0, 4, ''),
                   self.service._canvas_extend_source(p, canvas, chapters, 0, 2, '')]
        for source in sources:
            with self.subTest(source=source[:50]): self.assertIn(self.outline, source)

    def test_canvas_build_and_extension_preserve_author_outline(self):
        llm = SimpleNamespace(configured=lambda: False, last_chat_error=None)
        asyncio.run(self.service.build_canvas(llm, self.project.id))
        self.assertEqual(self.storage.get_novel_project(self.project.id)['outline'], self.outline)
        asyncio.run(self.service.extend_canvas(llm, self.project.id, 1, 2))
        self.assertEqual(self.storage.get_novel_project(self.project.id)['outline'], self.outline)

    def test_manual_prose_and_restored_manual_prose_reach_next_chapter_without_old_handoff(self):
        anchor = '预约定在星期五下午三点，地点是市档案馆西门。'
        self.storage.update_novel_chapter(self.first, {'body': anchor, 'summary': ''}, 'manual')
        version = self.storage.list_novel_versions(self.first)[0]
        following = self.storage.create_novel_chapter(self.project.id, '到档案馆', '')
        for restored in (False, True):
            if restored:
                self.storage.update_novel_chapter(self.first, {'body': '临时其他文字'}, 'manual')
                self.storage.restore_novel_version(version['id'])
            project = self.storage.get_novel_project(self.project.id)
            state = self.service._novel_state_until(project, 1)
            self.assertEqual(state['last_completed_chapter_order'], 0)
            chapters = self.storage.list_novel_chapters(self.project.id)
            target = self.storage.get_novel_chapter(following)
            source = self.service._chapter_source(project, target, [], chapters, '', 900, {}, [])
            self.assertIn(anchor, source)
            audit_source = self.service._audit_checklist_source(project, target, {}, [], {'body':'草稿'})
            rewrite_source = self.service._rewrite_source(project, target, {}, [], {'body':'草稿'}, {'issues':[]}, 900)
            self.assertIn(anchor, audit_source)
            self.assertIn(anchor, rewrite_source)
            self.assertEqual(self.service._previous_handoff_prompt(state, chapters, target, False), '无')

    def test_mock_and_affected_previous_prose_stay_out_of_trusted_tail(self):
        following = self.storage.create_novel_chapter(self.project.id, 'next', '')
        for source, status in [('mock', 'draft'), ('manual', 'affected')]:
            self.storage.update_novel_chapter(self.first, {'body':'untrusted text', 'status':status}, source)
            chapters = self.storage.list_novel_chapters(self.project.id)
            self.assertEqual(self.service._previous_chapter_tail(chapters, self.storage.get_novel_chapter(following), {'last_completed_chapter_order':0}), '无')

    def test_scene_card_defaults_do_not_use_future_chapter_summary(self):
        self.storage.create_novel_chapter(self.project.id, 'future', '', 'FUTURE-SECRET', 'future body')
        scene = self.service._default_scene_card(self.storage.get_novel_project(self.project.id),
            self.storage.get_novel_chapter(self.first), [], self.storage.list_novel_chapters(self.project.id), '', 900)
        self.assertNotIn('FUTURE-SECRET', json.dumps(scene))

    def test_goal_and_outline_reach_beats_audit_rewrite_and_handoff(self):
        goal = '发现指向档案馆的凭条，记下编号，结尾决定电话预约。'
        self.storage.update_novel_chapter(self.first, {'goal': goal}, 'manual')
        project = self.storage.get_novel_project(self.project.id)
        chapter = self.storage.get_novel_chapter(self.first)
        sources = [self.service._beat_source(project, chapter, [], [], '', 1000, {}),
                   self.service._audit_checklist_source(project, chapter, {}, [], {'body': '去问老板'}),
                   self.service._rewrite_source(project, chapter, {}, [], {'body': '去问老板'}, {}, 1000),
                   self.service._handoff_source(project, chapter, {}, [], {'body': '去问老板'})]
        for source in sources:
            self.assertIn(goal, source)
            self.assertIn(self.outline, source)

    def test_explicit_empty_handoff_does_not_restore_a_planned_hook(self):
        fallback = {'next_must_continue': ['询问老板'], 'happened': [], 'ending_hook': []}
        handoff = self.service._parse_chapter_handoff('{"next_must_continue": []}', fallback)
        self.assertEqual(handoff['next_must_continue'], [])

    def test_empty_remote_beats_are_labeled_as_local_fallback(self):
        llm = SimpleNamespace(configured=lambda: True, chat_complete=AsyncMock(return_value='{"beats": []}'), last_chat_error=None)
        _, source = asyncio.run(self.service._build_scene_beats(llm, self.storage.get_novel_project(self.project.id),
            self.storage.get_novel_chapter(self.first), [], [], '', 1000, {}))
        self.assertEqual(source, 'mock')

    def test_chapter_pacing_limits_do_not_become_future_global_prohibitions(self):
        p = self.storage.get_novel_project(self.project.id)
        c = self.storage.get_novel_chapter(self.first)
        raw = {'happened': ['发现借阅凭条'], 'next_must_continue': ['电话预约档案馆'],
               'continuity_ledger': {'locked_facts': ['已记下编号'], 'forbidden_contradictions': ['不能预约成功', '不能到档案馆']}}
        scene = {'forbidden_progress': ['本章不能预约成功，不能到档案馆。']}
        handoff = self.service._sanitize_chapter_handoff(p, c, scene, {'body': '记下编号', 'title': '凭条'}, raw, {})
        self.assertEqual(handoff['continuity_ledger']['forbidden_contradictions'], [])
        self.assertEqual(handoff['continuity_ledger']['locked_facts'], ['已记下编号'])
        self.assertEqual(handoff['next_must_continue'], ['电话预约档案馆'])
        self.assertEqual(handoff['chapter_constraints']['chapter_order'], 1)

    def test_incomplete_plan_stops_before_beats_and_prose(self):
        llm = SimpleNamespace(configured=lambda: True, chat_complete=AsyncMock())
        with patch.object(self.service, '_complete_chapter_plan', AsyncMock(return_value=(False, '规划未通过'))):
            _, chapter = asyncio.run(self.service.generate_chapter(llm, self.project.id, self.first, '', 1000, True))
        llm.chat_complete.assert_not_awaited()
        self.assertEqual(chapter.body, '')
        self.assertEqual(chapter.scene_card['generation_progress']['stage'], 'failed')

    def test_blank_plan_completion_preserves_author_fields_and_is_used_by_beats(self):
        chapter = self.storage.get_novel_chapter(self.first)
        project = self.storage.get_novel_project(self.project.id)
        updates, cp, _ = self.service.prepare_author_plan_updates(project, {'story_canvas': {'chapters': [], 'scenes': []}},
            chapter, {'goal': '发现借阅凭条', 'scene_card': {'current_scene': '旧书店', 'forbidden_progress': ['不得到档案馆']}})
        self.storage.update_novel_chapter_draft(self.project.id, self.first, updates, cp, 'manual')
        project = self.storage.get_novel_project(self.project.id)
        chapter = self.storage.get_novel_chapter(self.first)
        async def complete(messages, **kwargs):
            template = json.loads(messages[-1]['content'].split('[仅填这些空字段]\n\n')[-1])
            return json.dumps({group: {key: '发现借阅凭条并记录编号' for key in fields} for group, fields in template.items()}, ensure_ascii=False)
        llm = SimpleNamespace(configured=lambda: True, chat_complete=complete)
        guard = NovelOperationGuard(self.storage, project['id'], project['revision']); guard.claim()
        with patch.object(self.service, '_review_canvas_plan', AsyncMock(return_value={'status': 'passed'})):
            ready, _ = asyncio.run(self.service._complete_chapter_plan(llm, project, chapter, 1000, guard))
        self.assertTrue(ready)
        saved = self.storage.get_novel_project(self.project.id)
        node, scene = self.service._canvas_for_chapter(saved, chapter)
        self.assertTrue(all(node.get(k) for k in ACTION_FIELDS))
        self.assertTrue(all(scene.get(k) for k in REQUIRED_SCENE_FIELDS))
        self.assertEqual(scene['current_scene'], '旧书店')
        self.assertEqual(scene['forbidden_progress'], ['不得到档案馆'])
        self.assertEqual(self.storage.get_novel_chapter(self.first)['body'], '')
        self.assertEqual(node['goal'], '发现借阅凭条')
        source = self.service._beat_source(saved, self.storage.get_novel_chapter(self.first), [], [], '', 1000, scene)
        self.assertIn('发现借阅凭条并记录编号', source)

    def test_failed_audit_keeps_generated_draft_without_handoff_or_rolling(self):
        project = self.storage.get_novel_project(self.project.id)
        parsed = {'title': '凭条', 'summary': '决定问老板', 'body': '迟晏收好凭条，决定先去询问老板。', 'source_material_ids': []}
        llm = SimpleNamespace(configured=lambda: True, chat_complete=AsyncMock(return_value=json.dumps(parsed)), last_chat_error=None)
        with patch.object(self.service, '_complete_chapter_plan', AsyncMock(return_value=(True, 'already_complete'))), \
             patch.object(self.service, '_build_scene_beats', AsyncMock(return_value=([], 'remote'))), \
             patch.object(self.service, '_chapter_local_check', return_value={'blockers': [], 'warnings': []}), \
             patch.object(self.service, '_audit_chapter', AsyncMock(return_value={'pass': False, 'review_status': 'unavailable'})), \
             patch.object(self.service, '_build_chapter_handoff', AsyncMock()) as handoff, \
             patch.object(self.service, 'extend_canvas', AsyncMock()) as rolling:
            _, chapter = asyncio.run(self.service.generate_chapter(llm, project['id'], self.first, '', 1000, False))
        self.assertIn('询问老板', chapter.body)
        handoff.assert_not_awaited(); rolling.assert_not_awaited()
        self.assertEqual(chapter.scene_card['postprocess']['reason'], 'review_not_passed')

    def test_rewritten_prose_is_reviewed_again_and_rejection_stops_handoff(self):
        parsed = {'title': '凭条', 'summary': '决定问老板', 'body': '迟晏收好凭条，决定先去询问老板。', 'source_material_ids': []}
        llm = SimpleNamespace(configured=lambda: True, chat_complete=AsyncMock(return_value=json.dumps(parsed)), last_chat_error=None)
        negative = {'pass': False, 'rewrite_required': True, 'review_status': 'needs_revision', 'issues': ['未落实电话预约']}
        with patch.object(self.service, '_complete_chapter_plan', AsyncMock(return_value=(True, 'already_complete'))), \
             patch.object(self.service, '_build_scene_beats', AsyncMock(return_value=([], 'remote'))), \
             patch.object(self.service, '_chapter_local_check', return_value={'blockers': [], 'warnings': []}), \
             patch.object(self.service, '_audit_chapter', AsyncMock(return_value=negative.copy())) as audit, \
             patch.object(self.service, '_build_chapter_handoff', AsyncMock()) as handoff:
            _, chapter = asyncio.run(self.service.generate_chapter(llm, self.project.id, self.first, '', 1000, False))
        self.assertEqual(audit.await_count, 2)
        self.assertEqual(llm.chat_complete.await_count, 2)
        self.assertTrue(chapter.scene_card['chapter_audit']['rewrite_applied'])
        handoff.assert_not_awaited()
