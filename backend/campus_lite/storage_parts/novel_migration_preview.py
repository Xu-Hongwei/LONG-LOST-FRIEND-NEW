"""Read-only legacy inventory. It deliberately never chooses an adopted version."""
from __future__ import annotations

import hashlib
import json

from .novel_workspace import NovelWorkspaceNotFoundError, _json


def preview_novel_workspace_migration(storage, owner_id: str, project_id: str) -> dict:
    with storage.connect() as conn:
        if not conn.in_transaction:
            conn.execute("BEGIN")
        project = conn.execute("SELECT * FROM novel_projects WHERE id = ? AND visitor_id = ?", (project_id, owner_id)).fetchone()
        if project is None:
            raise NovelWorkspaceNotFoundError("作品不存在")
        chapters = [dict(row) for row in conn.execute("SELECT * FROM novel_chapters WHERE project_id = ? ORDER BY chapter_order", (project_id,))]
        versions = [dict(row) for row in conn.execute("SELECT * FROM novel_versions WHERE project_id = ? ORDER BY id", (project_id,))]
        materials = [dict(row) for row in conn.execute("SELECT * FROM novel_materials WHERE project_id = ? ORDER BY id", (project_id,))]
        source = {"project": dict(project), "chapters": chapters, "versions": versions, "materials": materials}
        fingerprint = hashlib.sha256(_json(source).encode("utf-8")).hexdigest()
        issues = []

        def object_json(raw, location):
            try:
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError()
                return value
            except (ValueError, TypeError):
                issues.append({"location": location, "reason": "invalid_json_object"})
                return {}

        canvas = object_json(project["story_canvas_json"], "story_canvas")
        nodes = canvas.get("chapters", [])
        scenes = canvas.get("scenes", [])
        if not isinstance(nodes, list) or not isinstance(scenes, list):
            issues.append({"location": "story_canvas", "reason": "invalid_chapter_or_scene_list"})
        nodes = nodes if isinstance(nodes, list) else []
        scenes = scenes if isinstance(scenes, list) else []
        previews = []
        for chapter in chapters:
            chapter_id = chapter["id"]
            card = object_json(chapter["scene_card_json"], f"{chapter_id}.scene_card")
            candidates = [node for node in nodes if isinstance(node, dict) and str(node.get("chapter_order")) == str(chapter["chapter_order"])]
            conflicts = []
            if len(candidates) != 1:
                conflicts.append("missing_canvas_chapter" if not candidates else "ambiguous_canvas_chapter")
            node_ids = {str(node.get("id")) for node in candidates if node.get("id")}
            scene_ids = {str(item) for node in candidates for item in (node.get("scene_ids") if isinstance(node.get("scene_ids"), list) else [])}
            chapter_scenes = [scene for scene in scenes if isinstance(scene, dict) and
                              (str(scene.get("chapter_id")) in node_ids or str(scene.get("id")) in scene_ids)]
            for node in candidates:
                if "goal" in node and node["goal"] != chapter["goal"]:
                    conflicts.append("goal_disagreement")
                for field, card_field in (("external_event", "surface_event"), ("ending_hook", "ending_beat")):
                    if field in node and card_field in card and node[field] != card[card_field]:
                        conflicts.append(f"{field}_disagreement")
            for scene in chapter_scenes:
                for field in ("current_scene", "pov", "present_characters", "forbidden_progress"):
                    if field in scene and field in card and scene[field] != card[field]:
                        conflicts.append(f"{field}_disagreement")
            history = [row for row in versions if row["chapter_id"] == chapter_id]
            active_id = card.get("active_version_id")
            active = next((row for row in history if row["id"] == active_id), None)
            if active_id and (not active or active["body"] != chapter["body"]):
                conflicts.append("active_version_mismatch")
            for row in [chapter, *history]:
                if len(row["body"]) > 20000:
                    issues.append({"location": row["id"], "reason": "body_exceeds_new_limit", "characters": len(row["body"])})
            # Keep every source scene; migration must not flatten to the first one.
            previews.append({
                "chapter_id": chapter_id, "chapter_order": chapter["chapter_order"],
                "body_characters": len(chapter["body"]),
                "current_body": chapter["body"],
                "body_sha256": hashlib.sha256(chapter["body"].encode("utf-8")).hexdigest(),
                "version_ids": [row["id"] for row in history], "active_version_id": active_id,
                "requires_baseline_selection": bool(chapter["body"].strip()),
                "mock_version_ids": [row["id"] for row in history if row["source"] == "mock"],
                "plan_sources": {"editor_goal": chapter["goal"], "editor_scene_card": card,
                                 "canvas_chapters": candidates, "canvas_scenes": chapter_scenes},
                "conflicts": sorted(set(conflicts)),
            })
        return {"project_id": project_id, "source_revision": project["revision"], "source_fingerprint": fingerprint,
                "mode": "preview_only", "chapter_count": len(chapters), "version_count": len(versions),
                "material_count": len(materials), "chapters": previews, "issues": issues,
                "requires_baseline_selection": any(item["requires_baseline_selection"] for item in previews)}
