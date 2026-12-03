"""Versioned plans and explicit adoption, isolated from legacy novel records.

The v2 editor uses these explicit storage operations. Legacy conversion has a
separate entry point; the executor consumes the adoption outbox after commit.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import uuid

from pydantic import ValidationError

from ..novel_workspace_models import ChapterPlanContent, WorkspaceSettings, plan_ready
from .common import StoragePayloadError


class NovelWorkspaceConflictError(StoragePayloadError):
    """An outdated edit, dependency or idempotency key must not change content."""


class NovelWorkspaceNotFoundError(StoragePayloadError):
    """Absent and foreign-owned objects deliberately have the same result."""


def _id(prefix):
    return f"{prefix}_{uuid.uuid4().hex}"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _text(value, label, limit, required=False):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise StoragePayloadError(f"{label}必须是{'非空' if required else ''}文本，且不超过 {limit} 字符")
    return value  # Preserve exact prose and whitespace. Never silently truncate.


class NovelWorkspaceStorageMixin:
    def preview_novel_workspace_migration(self, owner_id: str, project_id: str) -> dict:
        from .novel_migration_preview import preview_novel_workspace_migration
        return preview_novel_workspace_migration(self, owner_id, project_id)

    def _nw_project(self, conn, owner_id, project_id):
        project = conn.execute("SELECT * FROM novel_v2_projects WHERE id = ? AND owner_id = ?",
                               (project_id, owner_id)).fetchone()
        if project is None:
            raise NovelWorkspaceNotFoundError("作品不存在")
        return project

    def _nw_chapter(self, conn, owner_id, project_id, chapter_id):
        self._nw_project(conn, owner_id, project_id)
        chapter = conn.execute("SELECT * FROM novel_v2_chapters WHERE id = ? AND project_id = ?",
                               (chapter_id, project_id)).fetchone()
        if chapter is None:
            raise NovelWorkspaceNotFoundError("章节不存在")
        return chapter

    @contextmanager
    def _nw_write(self, owner_id, project_id, expected_revision):
        with self.transaction() as conn:
            project = self._nw_project(conn, owner_id, project_id)
            self._nw_check_revision(project, expected_revision)
            yield conn

    def _nw_check_revision(self, project, expected_revision):
        if type(expected_revision) is not int or expected_revision != project["revision"]:
            raise NovelWorkspaceConflictError("作品已经变化，请重新读取后再保存")

    def _nw_bump(self, conn, project_id):
        conn.execute("UPDATE novel_v2_projects SET revision = revision + 1 WHERE id = ?", (project_id,))

    def _nw_basis(self, conn, chapter):
        settings_revision = conn.execute("SELECT settings_revision FROM novel_v2_projects WHERE id = ?", (chapter["project_id"],)).fetchone()[0]
        return [{"settings_revision": settings_revision}, *[{k: v for k, v in dict(row).items() if k != 'fact_revision' or v} for row in conn.execute(
            "SELECT id AS chapter_id, acceptance_id, fact_revision FROM novel_v2_chapters "
            "WHERE project_id = ? AND chapter_order < ? ORDER BY chapter_order",
            (chapter["project_id"], chapter["chapter_order"]))]]

    def _nw_prior_ready(self, conn, chapter):
        return not conn.execute(
            "SELECT 1 FROM novel_v2_chapters WHERE project_id = ? AND chapter_order < ? "
            "AND (acceptance_id IS NULL OR dependency_status = 'stale') LIMIT 1",
            (chapter["project_id"], chapter["chapter_order"])).fetchone()

    def _nw_record(self, conn, table, chapter_id, record_id):
        # Table is selected only by internal callers, never by user input.
        row = conn.execute(f"SELECT * FROM {table} WHERE id = ? AND chapter_id = ?",
                           (record_id, chapter_id)).fetchone()
        if row is None:
            raise NovelWorkspaceNotFoundError("版本不存在或不属于本章")
        return row

    def _nw_decode(self, row):
        if row is None:
            return None
        result = dict(row)
        for key in list(result):
            if key.endswith("_json"):
                result[key[:-5]] = json.loads(result.pop(key))
        return result

    def create_novel_workspace(self, owner_id: str, title: str) -> dict:
        _text(title, "作品名称", 120, required=True)
        with self.transaction() as conn:
            if not conn.execute("SELECT id FROM visitors WHERE id = ?", (owner_id,)).fetchone():
                raise NovelWorkspaceNotFoundError("所有者不存在")
            project_id = _id("novel_v2")
            conn.execute("INSERT INTO novel_v2_projects(id, owner_id, title) VALUES (?, ?, ?)",
                         (project_id, owner_id, title))
            return self.get_novel_workspace(owner_id, project_id)

    def get_novel_workspace(self, owner_id: str, project_id: str) -> dict:
        with self.connect() as conn:
            # A read transaction keeps project revision and its heads consistent.
            if not conn.in_transaction:
                conn.execute("BEGIN")
            project = dict(self._nw_project(conn, owner_id, project_id))
            chapters = []
            for row in conn.execute("SELECT * FROM novel_v2_chapters WHERE project_id = ? ORDER BY chapter_order", (project_id,)):
                chapter = dict(row)
                for key in ("candidate_plan", "selected_plan", "working_version", "accepted_version"):
                    table = "novel_v2_plans" if key.endswith("plan") else "novel_v2_versions"
                    record_id = row[f"{key}_id"]
                    chapter[key] = self._nw_decode(self._nw_record(conn, table, row["id"], record_id)) if record_id else None
                plan = chapter["selected_plan"]
                basis = self._nw_basis(conn, row)
                prior_ready = self._nw_prior_ready(conn, row)
                chapter["plan_stale"] = bool(plan and (plan["basis"] != basis or not prior_ready))
                candidate = chapter["candidate_plan"]
                working = chapter["working_version"]
                chapter["candidate_plan_stale"] = bool(candidate and candidate["basis"] != basis)
                chapter["working_version_stale"] = bool(working and working["basis"] != basis)
                task = conn.execute("SELECT * FROM novel_v2_tasks WHERE acceptance_id = ?", (row["acceptance_id"],)).fetchone()
                chapter["fact_task"] = self._nw_decode(task)
                chapters.append(chapter)
            settings = WorkspaceSettings.model_validate(json.loads(project.pop("settings_json"))).model_dump()
            imported = conn.execute("SELECT source_json, chapter_map_json FROM novel_v2_imports WHERE target_project_id = ?", (project_id,)).fetchone()
            origin = None
            if imported:
                source = json.loads(imported["source_json"])["project"]
                origin = {"project_id": source["id"], "session_id": source["session_id"], "chapter_map": json.loads(imported["chapter_map_json"])}
            return {**project, "settings": settings, "chapters": chapters, "origin": origin}

    def list_novel_workspaces(self, owner_id):
        with self.connect() as conn:
            return [dict(row) for row in conn.execute("SELECT id, title, revision FROM novel_v2_projects WHERE owner_id = ? ORDER BY rowid DESC", (owner_id,))]

    def update_novel_workspace(self, owner_id, project_id, title, settings, *, expected_revision):
        _text(title, "作品名称", 120, required=True)
        try:
            settings = WorkspaceSettings.model_validate(settings).model_dump()
        except ValidationError as exc:
            raise StoragePayloadError(str(exc)) from exc
        with self._nw_write(owner_id, project_id, expected_revision) as conn:
            project = self._nw_project(conn, owner_id, project_id)
            changed = WorkspaceSettings.model_validate(json.loads(project["settings_json"])).model_dump() != settings
            conn.execute("UPDATE novel_v2_projects SET title = ?, settings_json = ?, settings_revision = settings_revision + ? WHERE id = ?", (title, _json(settings), int(changed), project_id))
            if changed:
                conn.execute("UPDATE novel_v2_chapters SET dependency_status = 'stale' WHERE project_id = ? AND acceptance_id IS NOT NULL", (project_id,))
                conn.execute("UPDATE novel_v2_tasks SET status = 'superseded' WHERE chapter_id IN (SELECT id FROM novel_v2_chapters WHERE project_id = ?) AND status IN ('queued', 'running')", (project_id,))
            self._nw_bump(conn, project_id)
            return self.get_novel_workspace(owner_id, project_id)

    def create_novel_workspace_chapter(self, owner_id, project_id, title, *, expected_revision):
        _text(title, "章节名称", 120, required=True)
        with self._nw_write(owner_id, project_id, expected_revision) as conn:
            order = conn.execute("SELECT coalesce(max(chapter_order), 0) + 1 FROM novel_v2_chapters WHERE project_id = ?", (project_id,)).fetchone()[0]
            chapter_id = _id("chapter_v2")
            conn.execute("INSERT INTO novel_v2_chapters(id, project_id, chapter_order, title) VALUES (?, ?, ?, ?)",
                         (chapter_id, project_id, order, title))
            self._nw_bump(conn, project_id)
            return {"chapter_id": chapter_id, "revision": expected_revision + 1}

    def _nw_insert_plan(self, conn, chapter, content, source="manual", origin_id=None):
        try:
            content = ChapterPlanContent.model_validate(content).model_dump()
        except ValidationError as exc:
            raise StoragePayloadError(str(exc)) from exc
        encoded = _json(content)
        if len(encoded) > 64000:
            raise StoragePayloadError("章节计划超过 64000 字符，未保存或截断")
        revision = conn.execute("SELECT coalesce(max(revision), 0) + 1 FROM novel_v2_plans WHERE chapter_id = ?", (chapter["id"],)).fetchone()[0]
        plan_id = _id("plan")
        conn.execute("INSERT INTO novel_v2_plans(id, chapter_id, revision, content_json, basis_json, source, origin_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (plan_id, chapter["id"], revision, encoded, _json(self._nw_basis(conn, chapter)), source, origin_id))
        conn.execute("UPDATE novel_v2_chapters SET candidate_plan_id = ? WHERE id = ?", (plan_id, chapter["id"]))
        return plan_id

    def save_novel_workspace_plan(self, owner_id, project_id, chapter_id, content, *, expected_revision):
        with self._nw_write(owner_id, project_id, expected_revision) as conn:
            chapter = self._nw_chapter(conn, owner_id, project_id, chapter_id)
            plan_id = self._nw_insert_plan(conn, chapter, content)
            self._nw_bump(conn, project_id)
            return {"plan_id": plan_id, "revision": expected_revision + 1}

    def select_novel_workspace_plan(self, owner_id, project_id, chapter_id, plan_id, *, expected_revision):
        with self._nw_write(owner_id, project_id, expected_revision) as conn:
            chapter = self._nw_chapter(conn, owner_id, project_id, chapter_id)
            plan = self._nw_record(conn, "novel_v2_plans", chapter_id, plan_id)
            content = json.loads(plan["content_json"])
            if not plan_ready(content):
                raise StoragePayloadError("采用前请填写创作目标和完整的完成条件；旧计划需填写结束状态")
            if json.loads(plan["basis_json"]) != self._nw_basis(conn, chapter):
                raise NovelWorkspaceConflictError("计划依据的前文已变化，请核对并保存新计划")
            conn.execute("UPDATE novel_v2_chapters SET selected_plan_id = ? WHERE id = ?", (plan_id, chapter_id))
            self._nw_bump(conn, project_id)
            return {"plan_id": plan_id, "revision": expected_revision + 1}

    def _nw_insert_version(self, conn, chapter, title, body, plan_id, source="manual", origin_id=None, legacy_version_id=None):
        _text(title, "章节名称", 120, required=True)
        _text(body, "正文", 20000)
        version_id = _id("text")
        conn.execute("INSERT INTO novel_v2_versions(id, chapter_id, title, body, plan_id, basis_json, source, origin_id, legacy_version_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (version_id, chapter["id"], title, body, plan_id, _json(self._nw_basis(conn, chapter)), source, origin_id, legacy_version_id))
        conn.execute("UPDATE novel_v2_chapters SET working_version_id = ? WHERE id = ?", (version_id, chapter["id"]))
        return version_id

    def save_novel_workspace_text(self, owner_id, project_id, chapter_id, title, body, *, expected_revision):
        with self._nw_write(owner_id, project_id, expected_revision) as conn:
            chapter = self._nw_chapter(conn, owner_id, project_id, chapter_id)
            version_id = self._nw_insert_version(conn, chapter, title, body, chapter["selected_plan_id"], origin_id=chapter['working_version_id'])
            self._nw_bump(conn, project_id)
            return {"version_id": version_id, "revision": expected_revision + 1}

    def list_novel_workspace_history(self, owner_id, project_id, chapter_id):
        with self.connect() as conn:
            self._nw_chapter(conn, owner_id, project_id, chapter_id)
            return {key: [self._nw_decode(row) for row in conn.execute(
                f"SELECT * FROM {table} WHERE chapter_id = ? ORDER BY rowid", (chapter_id,))]
                for key, table in (("plans", "novel_v2_plans"), ("versions", "novel_v2_versions"), ("acceptances", "novel_v2_acceptances"))}

    def restore_novel_workspace_text(self, owner_id, project_id, chapter_id, version_id, *, expected_revision, restore_plan=False):
        if type(restore_plan) is not bool:
            raise StoragePayloadError("恢复计划选项必须为布尔值")
        with self._nw_write(owner_id, project_id, expected_revision) as conn:
            chapter = self._nw_chapter(conn, owner_id, project_id, chapter_id)
            original = self._nw_record(conn, "novel_v2_versions", chapter_id, version_id)
            candidate_id = None
            if restore_plan and original["plan_id"]:
                plan = self._nw_record(conn, "novel_v2_plans", chapter_id, original["plan_id"])
                candidate_id = self._nw_insert_plan(conn, chapter, json.loads(plan["content_json"]), "restore", plan["id"])
            restored = self._nw_insert_version(conn, chapter, original["title"], original["body"], original["plan_id"], "restore", version_id)
            self._nw_bump(conn, project_id)
            return {"version_id": restored, "candidate_plan_id": candidate_id, "revision": expected_revision + 1}

    def _nw_acceptance_receipt(self, conn, project, chapter, acceptance):
        task = conn.execute("SELECT id FROM novel_v2_tasks WHERE acceptance_id = ?", (acceptance["id"],)).fetchone()
        return {"acceptance_id": acceptance["id"], "version_id": acceptance["version_id"],
                "task_id": task["id"], "active": chapter["acceptance_id"] == acceptance["id"], "revision": project["revision"]}

    def accept_novel_workspace_text(self, owner_id, project_id, chapter_id, version_id, *, plan_id=None, expected_revision, request_key):
        _text(request_key, "请求标识", 120, required=True)
        request = _json({"version_id": version_id, "plan_id": plan_id})
        with self.transaction() as conn:
            project = self._nw_project(conn, owner_id, project_id)
            chapter = self._nw_chapter(conn, owner_id, project_id, chapter_id)
            previous_request = conn.execute("SELECT * FROM novel_v2_acceptances WHERE chapter_id = ? AND request_key = ?", (chapter_id, request_key)).fetchone()
            if previous_request:
                if previous_request["request_json"] != request:
                    raise NovelWorkspaceConflictError("同一请求标识不能采用不同内容")
                return self._nw_acceptance_receipt(conn, project, chapter, previous_request)
            self._nw_check_revision(project, expected_revision)
            version = self._nw_record(conn, "novel_v2_versions", chapter_id, version_id)
            if not version["body"].strip():
                raise StoragePayloadError("空正文只能保存为草稿，不能采用")
            if version["source"] == "legacy_mock":
                raise StoragePayloadError("旧模拟正文不能直接采用，请先编辑并保存")
            if plan_id != chapter["selected_plan_id"]:
                raise NovelWorkspaceConflictError("请选择当前有效计划后再采用正文")
            basis = self._nw_basis(conn, chapter)
            if not self._nw_prior_ready(conn, chapter) or json.loads(version["basis_json"]) != basis:
                raise NovelWorkspaceConflictError("前文尚未采用或依据已变化，请核对后重新保存正文")
            if plan_id:
                plan = self._nw_record(conn, "novel_v2_plans", chapter_id, plan_id)
                if json.loads(plan["basis_json"]) != basis:
                    raise NovelWorkspaceConflictError("章节计划已过期，请核对并保存新计划")
            acceptance_id, task_id = _id("accept"), _id("task")
            review = conn.execute('SELECT id FROM novel_v2_reviews WHERE chapter_id=? AND version_id=? AND plan_id IS ? AND basis_json=? ORDER BY rowid DESC LIMIT 1', (chapter_id, version_id, plan_id, _json(basis))).fetchone()
            conn.execute("INSERT INTO novel_v2_acceptances(id, chapter_id, version_id, plan_id, basis_json, request_key, request_json, review_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (acceptance_id, chapter_id, version_id, plan_id, _json(basis), request_key, request, review['id'] if review else None))
            conn.execute("UPDATE novel_v2_chapters SET accepted_version_id = ?, acceptance_id = ?, dependency_status = 'current' WHERE id = ?",
                         (version_id, acceptance_id, chapter_id))
            conn.execute("UPDATE novel_v2_chapters SET dependency_status = 'stale' WHERE project_id = ? AND chapter_order > ? AND acceptance_id IS NOT NULL",
                         (project_id, chapter["chapter_order"]))
            conn.execute("UPDATE novel_v2_tasks SET status = 'superseded' WHERE chapter_id IN (SELECT id FROM novel_v2_chapters WHERE project_id = ? AND chapter_order >= ?) AND status IN ('queued', 'running')",
                         (project_id, chapter["chapter_order"]))
            conn.execute("INSERT INTO novel_v2_tasks(id, chapter_id, acceptance_id, kind, input_json) VALUES (?, ?, ?, 'extract_facts', ?)",
                         (task_id, chapter_id, acceptance_id, _json({"version_id": version_id, "acceptance_id": acceptance_id, "basis": basis})))
            self._nw_bump(conn, project_id)
            return {"acceptance_id": acceptance_id, "version_id": version_id, "task_id": task_id, "active": True, "revision": expected_revision + 1}
