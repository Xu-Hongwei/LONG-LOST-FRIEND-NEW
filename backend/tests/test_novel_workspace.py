"""M1 persistence and transition checks. All databases are temporary; no models."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from campus_lite.storage import Storage, StoragePayloadError
from campus_lite.storage_parts.novel_workspace import NovelWorkspaceConflictError, NovelWorkspaceNotFoundError
from test_support import OfflineTestCase


class NovelWorkspaceTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.test_root / "workspace.db"
        self.store = Storage(self.path)
        self.owner, _ = self.store.resolve_visitor("workspace-owner")
        self.other, _ = self.store.resolve_visitor("workspace-other")
        self.pid = self.store.create_novel_workspace(self.owner, "三章调查故事")["id"]
        self.cid = self.chapter("线索")

    def state(self):
        return self.store.get_novel_workspace(self.owner, self.pid)

    def revision(self):
        return self.state()["revision"]

    def head(self, cid=None):
        return next(c for c in self.state()["chapters"] if c["id"] == (cid or self.cid))

    def chapter(self, title):
        return self.store.create_novel_workspace_chapter(self.owner, self.pid, title, expected_revision=self.revision())["chapter_id"]

    def plan(self, cid=None, **updates):
        content = {"goal": "完成电话预约", "end_state": "约定时间并知道材料要求", **updates}
        return self.store.save_novel_workspace_plan(self.owner, self.pid, cid or self.cid, content, expected_revision=self.revision())["plan_id"]

    def select(self, plan_id, cid=None):
        return self.store.select_novel_workspace_plan(self.owner, self.pid, cid or self.cid, plan_id, expected_revision=self.revision())

    def text(self, body="预约已完成。", cid=None):
        return self.store.save_novel_workspace_text(self.owner, self.pid, cid or self.cid, "章节正文", body, expected_revision=self.revision())["version_id"]

    def accept(self, version_id, key="accept-1", cid=None):
        cid = cid or self.cid
        return self.store.accept_novel_workspace_text(self.owner, self.pid, cid, version_id,
            plan_id=self.head(cid)["selected_plan_id"], expected_revision=self.revision(), request_key=key)

    def history(self, cid=None):
        return self.store.list_novel_workspace_history(self.owner, self.pid, cid or self.cid)

    def test_independent_workspace_creates_no_legacy_project_or_session(self):
        with self.store.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM novel_projects").fetchone()[0], 0)
        self.assertEqual(self.state()["owner_id"], self.owner)

    def test_saved_drafts_expose_changed_basis_without_losing_their_content(self):
        self.plan()
        self.text("保留手写正文。")
        self.assertFalse(self.head()["candidate_plan_stale"])
        self.assertFalse(self.head()["working_version_stale"])
        settings = self.state()["settings"]
        settings["worldview"] = "新的世界规则"
        self.store.update_novel_workspace(self.owner, self.pid, "新名称", settings, expected_revision=self.revision())
        head = self.head()
        self.assertTrue(head["candidate_plan_stale"])
        self.assertTrue(head["working_version_stale"])
        self.assertEqual(head["working_version"]["body"], "保留手写正文。")
        self.plan()
        self.assertFalse(self.head()["candidate_plan_stale"])
        self.assertTrue(self.head()["working_version_stale"])
        self.text("保留手写正文。")
        self.assertFalse(self.head()["working_version_stale"])
        self.store.update_novel_workspace(self.owner, self.pid, "只改名称", settings, expected_revision=self.revision())
        self.assertFalse(self.head()["candidate_plan_stale"])
        self.assertFalse(self.head()["working_version_stale"])

    def test_minimal_plan_can_be_selected_without_nine_action_fields(self):
        plan = self.plan()
        self.assertIsNone(self.head()["selected_plan_id"])
        self.select(plan)
        self.assertEqual(self.head()["selected_plan"]["content"]["scenes"], [])
        self.assertFalse(self.head()["plan_stale"])

    def test_explicit_conditions_draft_selection_and_restore_preserve_contract(self):
        legacy = self.plan()
        self.select(legacy)
        original = self.text()
        content = {"completion_mode": "conditions", "end_state": "", "requirements": [{"id": "c1", "text": ""}]}
        incomplete = self.plan(**content)
        with self.assertRaises(StoragePayloadError):
            self.select(incomplete)
        self.assertEqual(self.head()["selected_plan_id"], legacy)
        content["requirements"][0]["text"] = "写下下次申请安排"
        explicit = self.plan(**content)
        self.select(explicit)
        self.assertEqual(self.head()["selected_plan"]["content"]["requirements"], content["requirements"])
        self.store.restore_novel_workspace_text(self.owner, self.pid, self.cid, original,
            restore_plan=True, expected_revision=self.revision())
        restored = self.head()["candidate_plan"]["content"]
        self.assertEqual(restored["completion_mode"], "legacy")
        self.assertEqual(restored["end_state"], "约定时间并知道材料要求")

    def test_explicit_conditions_cannot_store_a_second_ending(self):
        before = self.state()
        with self.assertRaises(StoragePayloadError):
            self.plan(completion_mode="conditions", requirements=[{"id": "c1", "text": "仅记录安排"}])
        self.assertEqual(self.state(), before)

    def test_incomplete_plan_can_be_saved_but_not_selected(self):
        plan = self.plan(end_state=" ")
        before = self.state()
        with self.assertRaises(StoragePayloadError):
            self.select(plan)
        self.assertEqual(self.state(), before)

    def test_new_candidate_does_not_replace_selected_plan_or_adopted_text(self):
        plan = self.plan()
        self.select(plan)
        version = self.text()
        adopted = self.accept(version)
        candidate = self.plan(goal="另一个目标")
        head = self.head()
        self.assertEqual(head["selected_plan_id"], plan)
        self.assertEqual(head["candidate_plan_id"], candidate)
        self.assertEqual(head["acceptance_id"], adopted["acceptance_id"])

    def test_duplicate_scene_ids_and_runtime_fields_are_rejected_atomically(self):
        for updates in ({"scenes": [{"id": "s"}, {"id": "s"}]}, {"generation_progress": {}}, {"writing": {"target_length": True}}):
            with self.subTest(updates=updates):
                before = self.state()
                with self.assertRaises(StoragePayloadError):
                    self.plan(**updates)
                self.assertEqual(self.state(), before)

    def test_working_version_changes_without_changing_acceptance_or_facts(self):
        original = self.text("最初版本")
        accepted = self.accept(original)
        newer = self.text("修改中的草稿")
        head = self.head()
        self.assertEqual(head["working_version_id"], newer)
        self.assertEqual(head["accepted_version_id"], original)
        self.assertEqual(head["fact_task"]["id"], accepted["task_id"])
        self.assertEqual(head["fact_task"]["status"], "queued")

    def test_empty_text_is_a_draft_only(self):
        empty = self.text(" \n")
        before = self.state()
        with self.assertRaises(StoragePayloadError):
            self.accept(empty)
        self.assertEqual(self.state(), before)

    def test_text_is_exact_and_oversize_rejected_not_truncated(self):
        body = "  第一行\r\n第二行\n "
        self.text(body)
        self.assertEqual(self.head()["working_version"]["body"], body)
        before = self.state()
        with self.assertRaises(StoragePayloadError):
            self.text("字" * 20001)
        self.assertEqual(self.state(), before)

    def test_restore_creates_draft_and_preserves_current_selected_plan(self):
        original_plan = self.plan(scenes=[{"id": "s1", "location": "书店"}, {"id": "s2", "location": "电话亭"}])
        self.select(original_plan)
        original = self.text("原文")
        selected = self.plan(goal="新的目标")
        self.select(selected)
        current = self.text("新正文")
        adopted = self.accept(current)
        restored = self.store.restore_novel_workspace_text(self.owner, self.pid, self.cid, original,
            expected_revision=self.revision(), restore_plan=True)
        head = self.head()
        self.assertNotEqual(restored["version_id"], original)
        self.assertEqual(head["working_version"]["body"], "原文")
        self.assertEqual(head["working_version"]["origin_id"], original)
        self.assertEqual(head["selected_plan_id"], selected)
        self.assertEqual(head["acceptance_id"], adopted["acceptance_id"])
        self.assertEqual(head["candidate_plan"]["origin_id"], original_plan)
        self.assertEqual(len(head["candidate_plan"]["content"]["scenes"]), 2)
        self.assertEqual(len(self.history()["versions"]), 3)

    def test_restore_body_only_does_not_change_plan_candidate(self):
        original = self.text("原文")
        candidate = self.plan()
        self.store.restore_novel_workspace_text(self.owner, self.pid, self.cid, original, expected_revision=self.revision())
        self.assertEqual(self.head()["candidate_plan_id"], candidate)

    def test_second_connection_cannot_overwrite_a_newer_edit(self):
        revision = self.revision()
        other_connection = Storage(self.path)
        self.text("最新草稿")
        with self.assertRaises(NovelWorkspaceConflictError):
            other_connection.save_novel_workspace_text(self.owner, self.pid, self.cid, "旧页面", "旧草稿", expected_revision=revision)
        self.assertEqual(self.head()["working_version"]["body"], "最新草稿")

    def test_replayed_accept_request_is_idempotent_even_with_old_revision(self):
        version = self.text()
        revision = self.revision()
        accepted = self.accept(version)
        replayed = self.store.accept_novel_workspace_text(self.owner, self.pid, self.cid, version,
            expected_revision=revision, request_key="accept-1")
        self.assertEqual(replayed, accepted)
        self.assertEqual(len(self.history()["acceptances"]), 1)

    def test_two_connections_adopting_same_request_commit_one_acceptance_and_fact_task(self):
        from campus_lite.features.novel.workspace_acceptance import AcceptTextCommand, AcceptWorkspaceText
        from campus_lite.storage_parts.workspace_acceptance import SqliteAcceptanceRepository

        version, revision = self.text(), self.revision()
        command = AcceptTextCommand(self.owner, self.pid, self.cid, version, revision, 'parallel-adopt')
        stores = [Storage(self.path), Storage(self.path)]
        barrier = Barrier(2)

        def adopt(store):
            barrier.wait(timeout=5)
            return AcceptWorkspaceText(SqliteAcceptanceRepository(store)).execute(command)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(adopt, stores))
        self.assertEqual(first, second)
        self.assertEqual(self.revision(), revision + 1)
        with self.store.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM novel_v2_acceptances').fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT count(*) FROM novel_v2_tasks').fetchone()[0], 1)

    def test_idempotency_key_cannot_be_reused_with_other_content(self):
        self.accept(self.text("原文"))
        newer = self.text("新稿")
        before = self.state()
        with self.assertRaises(NovelWorkspaceConflictError):
            self.accept(newer)
        self.assertEqual(self.state(), before)

    def test_replaying_old_acceptance_does_not_reactivate_it(self):
        original = self.text("原文")
        first = self.accept(original)
        current = self.accept(self.text("新稿"), key="accept-2")
        replayed = self.accept(original)
        self.assertFalse(replayed["active"])
        self.assertEqual(replayed["acceptance_id"], first["acceptance_id"])
        self.assertEqual(self.head()["acceptance_id"], current["acceptance_id"])

    def test_fact_task_creation_failure_rolls_back_adoption_and_revision(self):
        self.accept(self.text("先前采用"))
        version = self.text("新正文")
        before = self.state()
        with self.store.connect() as conn:
            conn.execute("CREATE TRIGGER fail_fact_task BEFORE INSERT ON novel_v2_tasks BEGIN SELECT RAISE(ABORT, 'disk simulation'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.accept(version, key="new-accept")
        self.assertEqual(self.state(), before)
        self.assertEqual(len(self.history()["acceptances"]), 1)

    def test_upstream_draft_does_not_invalidate_following_acceptance(self):
        self.accept(self.text())
        second = self.chapter("第二章")
        accepted = self.accept(self.text("进入档案馆", second), cid=second)
        self.text("第一章的试改稿")
        self.assertEqual(self.head(second)["dependency_status"], "current")
        self.assertEqual(self.head(second)["fact_task"]["id"], accepted["task_id"])

    def test_replacing_upstream_adoption_invalidates_later_basis_not_prose(self):
        self.accept(self.text())
        second = self.chapter("第二章")
        plan = self.plan(cid=second)
        self.select(plan, cid=second)
        original = self.text("进入档案馆", second)
        second_accept = self.accept(original, cid=second)
        self.accept(self.text("改变第一章事实"), key="replace-first")
        head = self.head(second)
        self.assertEqual(head["accepted_version_id"], original)
        self.assertEqual(head["dependency_status"], "stale")
        self.assertTrue(head["plan_stale"])
        self.assertEqual(head["fact_task"]["status"], "superseded")
        with self.assertRaises(NovelWorkspaceConflictError):
            self.accept(original, key="reaccept-old", cid=second)
        refreshed_plan = self.plan(cid=second)
        self.select(refreshed_plan, cid=second)
        refreshed = self.text("进入档案馆", second)
        latest = self.accept(refreshed, key="reaccept-current", cid=second)
        self.assertNotEqual(latest["acceptance_id"], second_accept["acceptance_id"])
        self.assertEqual(self.head(second)["dependency_status"], "current")

    def test_unaccepted_preceding_chapter_blocks_out_of_order_adoption(self):
        second = self.chapter("第二章")
        version = self.text("进入档案馆", second)
        with self.assertRaises(NovelWorkspaceConflictError):
            self.accept(version, cid=second)

    def test_cross_chapter_plan_and_version_references_rejected(self):
        plan, version = self.plan(), self.text()
        second = self.chapter("第二章")
        before = self.state()
        with self.assertRaises(NovelWorkspaceNotFoundError):
            self.select(plan, cid=second)
        with self.assertRaises(NovelWorkspaceNotFoundError):
            self.store.restore_novel_workspace_text(self.owner, self.pid, second, version, expected_revision=self.revision())
        self.assertEqual(self.state(), before)
        with self.assertRaises(sqlite3.IntegrityError), self.store.connect() as conn:
            conn.execute("UPDATE novel_v2_chapters SET selected_plan_id = ? WHERE id = ?", (plan, second))

    def test_owner_is_checked_for_read_write_and_idempotency_replay(self):
        version = self.text()
        self.accept(version)
        actions = [
            lambda: self.store.get_novel_workspace(self.other, self.pid),
            lambda: self.store.list_novel_workspace_history(self.other, self.pid, self.cid),
            lambda: self.store.save_novel_workspace_plan(self.other, self.pid, self.cid, {}, expected_revision=self.revision()),
            lambda: self.store.accept_novel_workspace_text(self.other, self.pid, self.cid, version, expected_revision=0, request_key="accept-1"),
        ]
        for action in actions:
            with self.assertRaises(NovelWorkspaceNotFoundError):
                action()

    def test_history_is_immutable_and_schema_reopening_preserves_content(self):
        plan = self.plan()
        self.select(plan)
        version = self.text()
        self.accept(version)
        before = self.state()
        for table in ("novel_v2_plans", "novel_v2_versions", "novel_v2_acceptances"):
            with self.assertRaises(sqlite3.IntegrityError), self.store.connect() as conn:
                conn.execute(f"UPDATE {table} SET chapter_id = chapter_id")
        reopened = Storage(self.path)
        self.assertEqual(reopened.get_novel_workspace(self.owner, self.pid), before)


class NovelMigrationPreviewTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.store = Storage(self.test_root / "legacy.db")
        self.owner, _ = self.store.resolve_visitor("preview-owner")
        self.other, _ = self.store.resolve_visitor("preview-other")
        session = self.store.create_or_get_session(self.owner, "lin_wanzhi")
        self.pid = self.store.create_novel_project(session, self.owner, "lin_wanzhi", "旧作品", "", "", "", "", "", "", {})
        self.cid = self.store.create_novel_chapter(self.pid, "第一章", "完成预约", body="  原文\n", scene_card={"current_scene": "书店"})
        self.store.update_novel_project(self.pid, {"story_canvas": {
            "chapters": [{"id": "c1", "chapter_order": 1, "goal": "准备预约", "scene_ids": ["s1", "s2"]}],
            "scenes": [{"id": "s1", "chapter_id": "c1", "current_scene": "书店"}, {"id": "s2", "chapter_id": "c1", "current_scene": "电话亭"}],
        }})

    def preview(self):
        return self.store.preview_novel_workspace_migration(self.owner, self.pid)

    def dump(self):
        with self.store.connect() as conn:
            return "\n".join(conn.iterdump())

    def test_preview_is_read_only_retains_all_scenes_and_never_auto_adopts(self):
        before = self.dump()
        result = self.preview()
        chapter = result["chapters"][0]
        self.assertEqual(result["mode"], "preview_only")
        self.assertIn("goal_disagreement", chapter["conflicts"])
        self.assertEqual(len(chapter["plan_sources"]["canvas_scenes"]), 2)
        self.assertTrue(result["requires_baseline_selection"])
        self.assertEqual(self.dump(), before)
        self.assertEqual(self.preview(), result)

    def test_malformed_json_and_oversize_text_are_reported_without_repair(self):
        with self.store.connect() as conn:
            conn.execute("UPDATE novel_projects SET story_canvas_json = ? WHERE id = ?", ("[]", self.pid))
            conn.execute("UPDATE novel_chapters SET body = ? WHERE id = ?", ("字" * 21000, self.cid))
        before = self.dump()
        result = self.preview()
        self.assertIn("invalid_json_object", [item["reason"] for item in result["issues"]])
        self.assertIn("body_exceeds_new_limit", [item["reason"] for item in result["issues"]])
        self.assertIn("active_version_mismatch", result["chapters"][0]["conflicts"])
        self.assertEqual(result["chapters"][0]["body_characters"], 21000)
        self.assertEqual(self.dump(), before)

    def test_preview_fingerprint_changes_with_source_content(self):
        before = self.preview()["source_fingerprint"]
        self.store.update_novel_chapter(self.cid, {"body": "新正文"})
        self.assertNotEqual(self.preview()["source_fingerprint"], before)

    def test_foreign_owner_cannot_preview(self):
        with self.assertRaises(NovelWorkspaceNotFoundError):
            self.store.preview_novel_workspace_migration(self.other, self.pid)
