"""Explicit, atomic conversion with a complete immutable legacy source archive."""
import json

from ..novel_workspace_models import WorkspaceSettings
from .common import StoragePayloadError
from .novel_workspace import NovelWorkspaceConflictError, _json


def legacy_plan(chapter, node, scenes, source):
    card = json.loads(chapter["scene_card_json"])
    selected_scenes = scenes if source == "canvas" else [card]
    def words(value):
        if isinstance(value, list):
            return [str(item) for item in value if str(item).strip()]
        return [str(value)] if value else []
    fields = ("external_event", "trigger_event", "immediate_reaction", "obstacle_escalation", "counterpart_reaction", "character_choice", "scene_consequence", "relationship_shift", "ending_hook")
    return {
        "goal": str(node.get("goal", "")) if source == "canvas" else chapter["goal"],
        "end_state": str(node.get("scene_consequence") or node.get("ending_hook") or "") if source == "canvas" else str(card.get("ending_beat") or ""),
        "sequence": [str(node[key]) for key in fields if node.get(key)] if source == "canvas" else words(card.get("surface_event")),
        "boundaries": list(dict.fromkeys(item for scene in selected_scenes for item in words(scene.get("forbidden_progress")))),
        "scenes": [{"id": f"imported_scene_{index + 1}", "location": str(scene.get("current_scene") or ""),
                    "pov": str(scene.get("pov") or ""), "participants": words(scene.get("present_characters")),
                    "purpose": str(scene.get("character_desire") or ""), "end_state": str(scene.get("ending_beat") or "")}
                   for index, scene in enumerate(selected_scenes)],
        "writing": {"target_length": card.get("target_length") or 1800},
    }


def import_workspace(storage, owner_id, source_id, fingerprint, choices):
    request = _json({"fingerprint": fingerprint, "choices": sorted(choices, key=lambda item: item["chapter_id"])})
    with storage.transaction() as conn:
        existing = conn.execute("SELECT * FROM novel_v2_imports WHERE source_project_id = ?", (source_id,)).fetchone()
        if existing:
            storage._nw_project(conn, owner_id, existing["target_project_id"])
            if existing["request_json"] != request:
                raise NovelWorkspaceConflictError("作品已迁移，请在新工作区继续编辑")
            return storage.get_novel_workspace(owner_id, existing["target_project_id"])
        preview = storage.preview_novel_workspace_migration(owner_id, source_id)
        if preview["source_fingerprint"] != fingerprint:
            raise NovelWorkspaceConflictError("旧作品已变化，请重新预览后迁移")
        if preview["issues"]:
            raise StoragePayloadError("旧作品含无效结构或超长正文，请先处理预览中的问题；原内容保持不变")
        selected = {item["chapter_id"]: item for item in choices}
        if len(selected) != len(choices) or set(selected) != {item["chapter_id"] for item in preview["chapters"]}:
            raise StoragePayloadError("请为每章明确选择计划来源和正文基线")
        project = dict(conn.execute("SELECT * FROM novel_projects WHERE id = ?", (source_id,)).fetchone())
        chapters = [dict(row) for row in conn.execute("SELECT * FROM novel_chapters WHERE project_id = ? ORDER BY chapter_order", (source_id,))]
        versions = [dict(row) for row in conn.execute("SELECT * FROM novel_versions WHERE project_id = ? ORDER BY rowid", (source_id,))]
        materials = [dict(row) for row in conn.execute("SELECT * FROM novel_materials WHERE project_id = ?", (source_id,))]
        workspace = storage.create_novel_workspace(owner_id, project["title"])
        target = workspace["id"]
        settings = WorkspaceSettings(protagonist=project["protagonist"], worldview=project["worldview"], outline=project["outline"], style=project["tone"])
        conn.execute("UPDATE novel_v2_projects SET settings_json = ? WHERE id = ?", (_json(settings.model_dump()), target))
        chapter_map = {}
        for chapter, report in zip(chapters, preview["chapters"]):
            choice = selected[chapter["id"]]
            if choice["plan_source"] not in {"editor", "canvas"} or type(choice["adopt_current"]) is not bool:
                raise StoragePayloadError("计划来源或基线选择无效")
            nodes = report["plan_sources"]["canvas_chapters"]
            if choice["plan_source"] == "canvas" and len(nodes) != 1:
                raise StoragePayloadError("该章画布来源不唯一，请选择编辑器来源")
            workspace = storage.get_novel_workspace(owner_id, target)
            cid = storage.create_novel_workspace_chapter(owner_id, target, chapter["title"], expected_revision=workspace["revision"])["chapter_id"]
            chapter_map[chapter["id"]] = cid
            head = storage._nw_chapter(conn, owner_id, target, cid)
            # Original snapshots remain in the source archive; normalize current plan only.
            plan = legacy_plan(chapter, nodes[0] if len(nodes) == 1 else {}, report["plan_sources"]["canvas_scenes"], choice["plan_source"])
            plan_id = storage._nw_insert_plan(conn, head, plan, "legacy")
            if plan["goal"].strip() and plan["end_state"].strip():
                conn.execute("UPDATE novel_v2_chapters SET selected_plan_id = ? WHERE id = ?", (plan_id, cid))
            for version in versions:
                if version["chapter_id"] == chapter["id"]:
                    try:
                        snapshot = json.loads(version["planning_snapshot_json"])
                        if not isinstance(snapshot, dict):
                            raise ValueError()
                    except (ValueError, TypeError) as exc:
                        raise StoragePayloadError("历史规划快照无法读取，迁移已撤销，请先修复原记录") from exc
                    history_plan_id = None
                    if snapshot:
                        historical_chapter = {**chapter, "goal": str(snapshot.get("goal") or ""), "scene_card_json": _json(snapshot.get("scene_card") or {})}
                        historical_node = snapshot.get("canvas_chapter") or {}
                        historical_scenes = snapshot.get("canvas_scenes") or ([snapshot["canvas_scene"]] if snapshot.get("canvas_scene") else [])
                        historical_plan = legacy_plan(historical_chapter, historical_node, historical_scenes, "canvas" if historical_node else "editor")
                        history_plan_id = storage._nw_insert_plan(conn, head, historical_plan, "legacy")
                    storage._nw_insert_version(conn, head, version["title"], version["body"], history_plan_id,
                                               "legacy_mock" if version["source"] == "mock" else "legacy", legacy_version_id=version["id"])
            conn.execute("UPDATE novel_v2_chapters SET candidate_plan_id = ? WHERE id = ?", (plan_id, cid))
            active = next((v for v in versions if v["id"] == report["active_version_id"] and v["chapter_id"] == chapter["id"]), None)
            source = "legacy_mock" if active and active["source"] == "mock" else "legacy"
            current = storage._nw_insert_version(conn, head, chapter["title"], chapter["body"], plan_id, source)
            if choice["adopt_current"]:
                current_project = storage.get_novel_workspace(owner_id, target)
                current_head = next(c for c in current_project["chapters"] if c["id"] == cid)
                storage.accept_novel_workspace_text(owner_id, target, cid, current,
                    plan_id=current_head["selected_plan_id"], expected_revision=current_project["revision"], request_key="migration-baseline")
        archive = {"project": project, "chapters": chapters, "versions": versions, "materials": materials}
        conn.execute("INSERT INTO novel_v2_imports(source_project_id, target_project_id, source_json, request_json, chapter_map_json) VALUES (?, ?, ?, ?, ?)",
                     (source_id, target, _json(archive), request, _json(chapter_map)))
        # This also invalidates any in-flight legacy model operation's revision guard.
        conn.execute("UPDATE novel_projects SET status = 'archived', revision = revision + 1 WHERE id = ?", (source_id,))
        storage._nw_bump(conn, target)
        return storage.get_novel_workspace(owner_id, target)
