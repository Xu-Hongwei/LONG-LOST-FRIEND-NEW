import asyncio
import copy
import json
from types import SimpleNamespace

from campus_lite.characters import CharacterStore
from campus_lite.bond import CharacterBondService
from campus_lite.state import CharacterStateService
from campus_lite.novel import NovelService
from campus_lite.storage import Storage
from campus_lite.schemas import NovelProjectCreateRequest
from campus_lite.features.novel.concurrency import NovelOperationGuard, NovelConflictError
from campus_lite.features.novel.plan_review import CHECKS
from campus_lite.features.novel.plan_repair import CHAPTER_FIELDS, SCENE_FIELDS
from campus_lite.storage_parts.common import JSON_LIMITS
from unittest.mock import patch
from test_support import OfflineTestCase


class NovelPlanReviewTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.test_root / "review.db")
        card = CharacterStore().get("lin_wanzhi")
        visitor, _ = self.storage.resolve_visitor("review")
        session = self.storage.create_or_get_session(visitor, card.id)
        self.service = NovelService(CharacterStateService(self.storage), CharacterBondService(self.storage), self.storage)
        self.outline = "第一章发现借阅凭条；第二章电话预约档案馆；第三章查明缺页来历。"
        self.project = self.service.create_project(card, visitor, session, [], [], [], NovelProjectCreateRequest(outline=self.outline))
        self.candidate = copy.deepcopy(self.project.story_canvas)
        self.candidate["chapters"][0]["goal"] = "核对旅行手记后发现借阅凭条。"
        self.valid = {"checks": {k: True for k in CHECKS}, "uncertain": False, "issues": [],
                      "coverage": [{"outline_quote": "发现借阅凭条", "chapter_order": 1, "plan_quote": "发现借阅凭条"}]}

    def llm(self, response=None, error=False, mutate=False):
        async def complete(messages, **kwargs):
            self.messages = messages
            if mutate:
                self.storage.update_novel_project(self.project.id, {"title": "并发作者修改"})
            if error:
                raise TimeoutError()
            return json.dumps(self.valid if response is None else response, ensure_ascii=False)
        return SimpleNamespace(configured=lambda: True, chat_complete=complete)

    def review(self, llm):
        return asyncio.run(self.service._review_canvas_plan(llm, self.storage.get_novel_project(self.project.id), self.candidate, [1]))

    def test_valid_evidence_passes(self):
        self.assertEqual(self.review(self.llm())["status"], "passed")

    def test_missing_checks_string_booleans_and_fabricated_evidence_do_not_pass(self):
        cases = [{}, {**self.valid, "checks": {k: "true" for k in CHECKS}},
                 {**self.valid, "coverage": []}, {**self.valid, "uncertain": True},
                 {**self.valid, "coverage": [{"outline_quote": "不存在的大纲句子", "chapter_order": 1, "plan_quote": "发现借阅凭条"}]}]
        for response in cases:
            with self.subTest(response=response):
                self.assertNotEqual(self.review(self.llm(response))["status"], "passed")

    def test_timeout_is_not_a_pass(self):
        self.assertEqual(self.review(self.llm(error=True))["status"], "unavailable")

    def test_invalid_quote_retries_review_without_rewriting_plan(self):
        wrong = {**self.valid, 'coverage': [{'outline_quote': '发现凭条', 'chapter_order': 1, 'plan_quote': '发现凭条'}]}
        self.assertTrue(self.run_pipeline([wrong, self.valid]))
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.candidate['diagnostics']['plan_review']['evidence_retry'], 1)
        self.assertEqual(self.candidate['diagnostics']['plan_review']['repair']['attempts'], 0)

    def test_extra_context_coverage_does_not_reject_valid_window_evidence(self):
        extra = {**self.valid, 'coverage': [*self.valid['coverage'], {'chapter_order': 2, 'outline_quote': '无关', 'plan_quote': '无关'}]}
        self.assertEqual(self.review(self.llm(extra))['status'], 'passed')

    def test_protocol_retry_is_bounded_and_does_not_adopt_bad_quotes(self):
        self.assertFalse(self.run_pipeline([{}, {}]))
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.candidate['diagnostics']['plan_review']['reason'], 'invalid_evidence')

    def test_existing_but_unrelated_quotes_are_not_evidence_of_coverage(self):
        self.candidate["chapters"][0]["goal"] = "后院偶遇神秘人，带着疑惑回到书店。"
        response = {**self.valid, "coverage": [{"outline_quote": "电话预约档案馆", "chapter_order": 1,
                                              "plan_quote": self.candidate["chapters"][0]["goal"]}]}
        self.assertEqual(self.review(self.llm(response))["status"], "needs_revision")

    def test_pending_proposal_uses_summary_when_detailed_scenes_do_not_fit(self):
        original = json.loads(self.storage.get_novel_project(self.project.id)["story_canvas_json"])
        self.candidate["scenes"][0]["tension"] = "很长的候选场景" * 3000
        limit = len(json.dumps(original, ensure_ascii=False)) + 6000
        with patch.dict(JSON_LIMITS, {"story_canvas_json": limit}):
            self.assertFalse(self.run_pipeline([self.negative(), {}]))
        saved = json.loads(self.storage.get_novel_project(self.project.id)["story_canvas_json"])
        self.assertEqual(saved["chapters"], original["chapters"])
        self.assertIn("storage_note", saved["pending_plan"])
        self.assertNotIn("event_pool", saved["pending_plan"]["proposal"])

    def test_review_uses_saved_prose_not_stale_summary(self):
        self.storage.update_novel_chapter(self.project.chapters[0].id,
                                         {"body": "已预约周五西门。", "summary": "旧摘要周四东门。"}, "manual")
        asyncio.run(self.service._review_canvas_plan(self.llm(), self.storage.get_novel_project(self.project.id), self.candidate, [2]))
        self.assertIn("已预约周五西门", self.messages[-1]["content"])
        self.assertNotIn("旧摘要周四东门", self.messages[-1]["content"])

    def test_rejected_proposal_is_saved_without_changing_active_plan_or_chapters(self):
        before = self.storage.get_novel_project(self.project.id)
        rows = [dict(r) for r in self.storage.list_novel_chapters(self.project.id)]
        guard = NovelOperationGuard(self.storage, self.project.id, before["revision"])
        guard.claim()
        drift = {**self.valid, "checks": {**self.valid["checks"], "outline_coverage": False},
                 "issues": ["第二章神秘人支线取代电话预约，第三章送地图未落实查档。"], "coverage": []}
        self.candidate["chapters"][1]["goal"] = "后院偶遇神秘人"
        accepted = asyncio.run(self.service._accept_canvas_plan(self.llm(drift), before, self.candidate, [1, 2, 3], guard))
        self.assertFalse(accepted)
        saved = json.loads(self.storage.get_novel_project(self.project.id)["story_canvas_json"])
        self.assertEqual(saved["chapters"], self.project.story_canvas["chapters"])
        self.assertIn("pending_plan", saved)
        self.assertEqual([dict(r) for r in self.storage.list_novel_chapters(self.project.id)], rows)
        self.assertEqual(self.storage.get_novel_project(self.project.id)["outline"], self.outline)

    def test_concurrent_edit_prevents_even_pending_proposal_write(self):
        before = self.storage.get_novel_project(self.project.id)
        guard = NovelOperationGuard(self.storage, self.project.id, before["revision"])
        guard.claim()
        with self.assertRaises(NovelConflictError):
            asyncio.run(self.service._accept_canvas_plan(self.llm({}, mutate=True), before, self.candidate, [1], guard))
        self.assertNotIn("pending_plan", json.loads(self.storage.get_novel_project(self.project.id)["story_canvas_json"]))

    def test_initial_build_and_rolling_fallback_do_not_replace_author_plan_without_review(self):
        offline = SimpleNamespace(configured=lambda: False, last_chat_error=None)
        for action in (lambda: self.service.build_canvas(offline, self.project.id),
                       lambda: self.service.extend_canvas(offline, self.project.id, 1, 2)):
            result = asyncio.run(action())
            self.assertEqual(result.story_canvas["chapters"], self.project.story_canvas["chapters"])
            self.assertEqual(result.story_canvas["pending_plan"]["report"]["status"], "unavailable")

    def repair_patch(self):
        node = self.candidate["chapters"][0]
        return {"chapters": [{"chapter_order": 1, **{key: str(node.get(key) or "") for key in CHAPTER_FIELDS}}],
                "scenes": [{"id": s["id"], **{key: s.get(key, "") for key in SCENE_FIELDS}}
                           for s in self.candidate["scenes"] if s["chapter_id"] == node["id"]]}

    def negative(self):
        return {**self.valid, "checks": {**self.valid["checks"], "outline_coverage": False}, "issues": ["补足发现借阅凭条"], "coverage": []}

    def run_pipeline(self, responses):
        self.calls = 0
        async def complete(messages, **kwargs):
            value = responses[self.calls]
            self.calls += 1
            if callable(value): value = value()
            if isinstance(value, Exception): raise value
            return json.dumps(value, ensure_ascii=False)
        llm = SimpleNamespace(configured=lambda: True, chat_complete=complete)
        project = self.storage.get_novel_project(self.project.id)
        guard = NovelOperationGuard(self.storage, self.project.id, project["revision"])
        guard.claim()
        return asyncio.run(self.service._accept_canvas_plan(llm, project, self.candidate, [1], guard))

    def test_repair_is_reviewed_before_acceptance_and_preserves_other_plans(self):
        before = copy.deepcopy(self.candidate["chapters"][1:])
        fixed = self.repair_patch()
        fixed["chapters"][0]["goal"] = "核对旅行手记，发现借阅凭条并记下编号。"
        self.assertTrue(self.run_pipeline([self.negative(), fixed, self.valid]))
        self.assertEqual(self.calls, 3)
        self.assertEqual(self.candidate["chapters"][0]["goal"], fixed["chapters"][0]["goal"])
        self.assertEqual(self.candidate["chapters"][1:], before)
        self.assertEqual(self.candidate["diagnostics"]["plan_review"]["repair"]["attempts"], 1)

    def test_failed_second_review_stops_after_one_repair(self):
        self.assertFalse(self.run_pipeline([self.negative(), self.repair_patch(), self.negative()]))
        self.assertEqual(self.calls, 3)
        saved = json.loads(self.storage.get_novel_project(self.project.id)["story_canvas_json"])
        self.assertEqual(saved["chapters"], self.project.story_canvas["chapters"])
        self.assertEqual(saved["pending_plan"]["report"]["repair"]["attempts"], 1)

    def test_review_outage_does_not_start_repair(self):
        self.assertFalse(self.run_pipeline([TimeoutError()]))
        self.assertEqual(self.calls, 1)

    def test_repair_timeout_does_not_start_another_attempt(self):
        self.assertFalse(self.run_pipeline([self.negative(), TimeoutError()]))
        self.assertEqual(self.calls, 2)

    def test_final_review_outage_keeps_repaired_proposal_inactive(self):
        self.assertFalse(self.run_pipeline([self.negative(), self.repair_patch(), TimeoutError()]))
        self.assertEqual(self.calls, 3)
        self.assertEqual(self.candidate["diagnostics"]["plan_review"]["status"], "unavailable")

    def test_repair_cannot_expand_scope_or_inject_body(self):
        for mutation in ("order", "body", "scene", "duplicate"):
            fixed = self.repair_patch()
            if mutation == "order": fixed["chapters"][0]["chapter_order"] = 2
            if mutation == "body": fixed["chapters"][0]["body"] = "不允许写正文"
            if mutation == "scene": fixed["scenes"][0]["id"] = "outside"
            if mutation == "duplicate": fixed["chapters"].append(copy.deepcopy(fixed["chapters"][0]))
            before = copy.deepcopy(self.candidate)
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                self.service._apply_plan_repair(self.candidate, [1], fixed)
            self.assertEqual(self.candidate, before)

    def test_author_locked_plan_is_never_repaired(self):
        self.candidate["chapters"][0]["planning"] = {"locked": True}
        self.assertFalse(self.run_pipeline([self.negative()]))
        self.assertEqual(self.calls, 1)

    def test_existing_prose_is_never_repaired(self):
        self.storage.update_novel_chapter(self.project.chapters[0].id, {"body": "已保存正文"}, "manual")
        self.assertFalse(self.run_pipeline([self.negative()]))
        self.assertEqual(self.calls, 1)

    def test_concurrent_edit_during_repair_discards_result(self):
        def concurrent():
            self.storage.update_novel_project(self.project.id, {"title": "作者的新标题"})
            return self.repair_patch()
        with self.assertRaises(NovelConflictError):
            self.run_pipeline([self.negative(), concurrent])
        self.assertNotIn("pending_plan", json.loads(self.storage.get_novel_project(self.project.id)["story_canvas_json"]))
