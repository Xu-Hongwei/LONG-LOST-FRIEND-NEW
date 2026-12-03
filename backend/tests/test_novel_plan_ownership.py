"""Author edits and rolling plans share one save contract, in isolated storage."""
import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from campus_lite.app import create_app
from campus_lite.characters import CharacterStore
from campus_lite.bond import CharacterBondService
from campus_lite.state import CharacterStateService
from campus_lite.novel import NovelService
from campus_lite.schemas import NovelProjectCreateRequest
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class NovelPlanOwnershipTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.test_root / "ownership.db")
        card = CharacterStore().get("lin_wanzhi")
        visitor, _ = self.storage.resolve_visitor("ownership")
        session = self.storage.create_or_get_session(visitor, card.id)
        self.service = NovelService(CharacterStateService(self.storage), CharacterBondService(self.storage), self.storage)
        self.project = self.service.create_project(card, visitor, session, [], [], [], NovelProjectCreateRequest())
        self.client = TestClient(create_app(storage=self.storage))
        self.first = self.project.chapters[0].id

    def canvas(self):
        return json.loads(self.storage.get_novel_project(self.project.id)["story_canvas_json"])

    def save(self, chapter_patch, canvas=None):
        response = self.client.patch(f"/api/novel/chapters/{self.first}/draft", json={
            "project": {"story_canvas": canvas or self.canvas()}, "chapter": chapter_patch})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def prepare_six_chapters(self):
        canvas = self.canvas()
        for order in range(len(canvas["chapters"]) + 1, 7):
            node = copy.deepcopy(canvas["chapters"][0])
            node.update(id=f"canvas_ch_{order}", chapter_order=order, title=f"远期章节{order}", goal=f"第{order}章的安排", event_pool_id="", scene_ids=[f"scene_{order}_1"])
            node.pop("event_contract", None)
            canvas["chapters"].append(node)
            canvas["scenes"].append({"id": f"scene_{order}_1", "chapter_id": node["id"], "scene_order": 1,
                                     "current_scene": f"远期地点{order}"})
        self.storage.update_novel_project(self.project.id, {"story_canvas": canvas})
        self.service._sync_chapters_from_canvas(self.project.id, canvas)
        return canvas

    def extend(self):
        llm = SimpleNamespace(configured=lambda: False, last_chat_error=None)
        return asyncio.run(self.service.extend_canvas(llm, self.project.id, 1, 2))

    def test_editor_save_preserves_explicit_empty_scene_constraints(self):
        self.save({"goal": "查档", "scene_card": {"required_facts": ["必须留在书店"], "surface_event": "旧事件"}})
        result = self.save({"goal": "", "scene_card": {"required_facts": [], "surface_event": "", "tension": "", "ending_beat": ""}})
        node = result["story_canvas"]["chapters"][0]
        scene = result["story_canvas"]["scenes"][0]
        chapter = result["chapters"][0]
        self.assertEqual(node["goal"], "")
        self.assertEqual(node["trigger_event"], "")
        self.assertEqual(scene["required_facts"], [])
        self.assertEqual(chapter["scene_card"]["required_facts"], [])
        self.assertEqual(chapter["scene_card"]["surface_event"], "")
        self.assertTrue(node["planning"]["locked"])

    def test_direct_chapter_patch_updates_canonical_plan(self):
        response = self.client.patch(f"/api/novel/chapters/{self.first}", json={"goal": "先打电话预约"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.canvas()["chapters"][0]["goal"], "先打电话预约")

    def test_manual_chapter_creation_enters_the_protected_canvas(self):
        response = self.client.post(f"/api/novel/projects/{self.project.id}/chapters", json={"title": "作者新增章", "goal": "见档案员"})
        self.assertEqual(response.status_code, 200)
        node = self.canvas()["chapters"][1]
        self.assertEqual(node["goal"], "见档案员")
        self.assertTrue(node["planning"]["locked"])
        self.assertEqual(self.extend().story_canvas["chapters"][1], node)

    def test_unchanged_editor_does_not_undo_canvas_edit(self):
        chapter = self.storage.get_novel_chapter(self.first)
        canvas = self.canvas()
        canvas["chapters"][0]["goal"] = "作者在画布设置的新目标"
        result = self.save({"goal": chapter["goal"]}, canvas)
        self.assertEqual(result["chapters"][0]["goal"], "作者在画布设置的新目标")

    def test_project_canvas_edit_updates_scene_and_chapter_together(self):
        canvas = self.canvas()
        canvas["chapters"][0]["trigger_event"] = "档案员交来凭条"
        response = self.client.patch(f"/api/novel/projects/{self.project.id}", json={"story_canvas": canvas})
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["chapters"][0]["scene_card"]["surface_event"], "档案员交来凭条")
        self.assertTrue(result["story_canvas"]["chapters"][0]["planning"]["locked"])

    def test_rolling_keeps_author_plan_and_all_outside_window(self):
        canvas = self.prepare_six_chapters()
        second = self.storage.list_novel_chapters(self.project.id)[1]
        response = self.client.patch(f"/api/novel/chapters/{second['id']}", json={"goal": "作者确认的第二章"})
        self.assertEqual(response.status_code, 200)
        before = self.canvas()
        rows_before = {int(r["chapter_order"]): dict(r) for r in self.storage.list_novel_chapters(self.project.id)}
        result = self.extend()
        after = result.story_canvas
        self.assertEqual(len(after["chapters"]), 6)
        self.assertEqual(after["diagnostics"]["replanned_orders"], [3])
        for order in (1, 2, 4, 5, 6):
            self.assertEqual(after["chapters"][order - 1], before["chapters"][order - 1])
            self.assertEqual(dict(self.storage.list_novel_chapters(self.project.id)[order - 1]), rows_before[order])
        kept_ids = {before["chapters"][i - 1]["id"] for i in (1, 2, 4, 5, 6)}
        self.assertEqual([s for s in after["scenes"] if s["chapter_id"] in kept_ids],
                         [s for s in before["scenes"] if s["chapter_id"] in kept_ids])

    def test_written_future_chapter_is_not_replanned(self):
        self.prepare_six_chapters()
        second = self.storage.list_novel_chapters(self.project.id)[1]
        self.storage.update_novel_chapter(second["id"], {"body": "已有正文"}, "manual")
        before = self.canvas()["chapters"][1]
        result = self.extend()
        self.assertEqual(result.story_canvas["chapters"][1], before)
        self.assertEqual(self.storage.get_novel_chapter(second["id"])["body"], "已有正文")

    def test_body_edit_marks_future_plan_for_review_without_replacing_it(self):
        before = self.canvas()["chapters"][1]
        self.save({"body": "改为周五下午三点到西门。"})
        after = self.canvas()["chapters"][1]
        self.assertTrue(after["planning"]["needs_review"])
        self.assertEqual(after["goal"], before["goal"])

    def test_explicit_outline_equal_to_generated_text_is_still_author_owned(self):
        outline = self.storage.get_novel_project(self.project.id)["outline"]
        response = self.client.patch(f"/api/novel/projects/{self.project.id}", json={"outline": outline})
        self.assertEqual(response.status_code, 200)
        self.extend()
        self.assertEqual(self.storage.get_novel_project(self.project.id)["outline"], outline)
        self.assertEqual(self.canvas()["authoring"]["outline_source"], "author")

    def test_empty_author_outline_is_not_regenerated(self):
        self.client.patch(f"/api/novel/projects/{self.project.id}", json={"outline": ""})
        self.extend()
        self.assertEqual(self.storage.get_novel_project(self.project.id)["outline"], "")

    def test_legacy_plans_without_provenance_are_preserved_conservatively(self):
        canvas = self.canvas()
        canvas.pop("authoring")
        self.storage.update_novel_project(self.project.id, {"story_canvas": canvas})
        self.service.mark_chapter_revision_boundary(self.project.id, 1)
        result = self.extend()
        self.assertEqual(result.story_canvas["diagnostics"]["replanned_orders"], [])
        self.assertEqual(result.story_canvas["chapters"][1]["goal"], canvas["chapters"][1]["goal"])
        self.assertTrue(result.story_canvas["chapters"][1]["planning"]["locked"])

    def test_failed_save_rolls_back_both_plan_and_chapter(self):
        before = self.canvas()
        with patch.object(NovelService, "rebuild_novel_state_from_latest_chapters_sync", side_effect=RuntimeError("state failed")):
            with self.assertRaisesRegex(RuntimeError, "state failed"):
                self.save({"goal": "这个修改不应保存"})
        self.assertEqual(self.canvas(), before)
        self.assertEqual(self.storage.get_novel_chapter(self.first)["goal"], self.project.chapters[0].goal)

    def test_unchanged_save_does_not_lock_or_invalidate_plans(self):
        row = self.storage.get_novel_chapter(self.first)
        self.save({"goal": row["goal"], "scene_card": json.loads(row["scene_card_json"])})
        for node in self.canvas()["chapters"]:
            self.assertFalse(node.get("planning", {}).get("locked", False))
            self.assertFalse(node.get("planning", {}).get("needs_review", False))

    def test_changed_event_drops_old_contract_and_keeps_empty_fields_during_generation(self):
        canvas = self.canvas()
        canvas["chapters"][0].update(event_pool_id="old-event", event_contract={"event_id": "old-event", "external_event": "书店顾客打扰"})
        self.storage.update_novel_project(self.project.id, {"story_canvas": canvas})
        self.save({"goal": "电话预约", "scene_card": {"surface_event": "", "required_facts": []}})
        self.assertFalse(self.canvas()["chapters"][0].get("event_contract"))
        row = self.storage.get_novel_chapter(self.first)
        card = self.service._chapter_scene_card(self.storage.get_novel_project(self.project.id), row, [],
                                               self.storage.list_novel_chapters(self.project.id), "", 900)
        self.assertEqual(card["surface_event"], "")
        self.assertEqual(card["required_facts"], [])
