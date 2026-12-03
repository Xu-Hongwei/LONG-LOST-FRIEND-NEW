from __future__ import annotations

from typing import Any
from copy import deepcopy


PLAN_FIELDS = ("title", "goal", "external_event", "trigger_event", "immediate_reaction",
               "obstacle_escalation", "counterpart_reaction", "character_choice",
               "scene_consequence", "relationship_shift", "ending_hook", "target_length",
               "chapter_drive", "progression_role", "promise_targets", "event_pool_id")
SCENE_FIELDS = ("current_scene", "pov", "present_characters", "surface_event", "character_desire",
                "tension", "required_facts", "forbidden_progress", "ending_beat", "linked_material_ids")


def _plan_value(value: Any) -> Any:
    # Browsers render list-valued scene fields as newline-separated text.
    if isinstance(value, list):
        return "；".join(str(item).strip() for item in value)
    return str(value or "").strip().replace("\n", "；")


class NovelCanvasSyncMixin:
    def prepare_author_plan_updates(self, project: Any, updates: dict[str, Any],
                                    chapter: Any = None, chapter_updates: dict[str, Any] | None = None,
                                    explicit_outline: bool = False, creating: bool = False
                                    ) -> tuple[dict[str, Any], dict[str, Any], set[int]]:
        """Reconcile editor patches once, before the atomic project/chapter write.

        Changed chapter fields override the canvas; unchanged editor fields must
        not undo a simultaneous canvas edit. Explicit empty values are edits.
        Ownership metadata is server-maintained, not inferred from UI defaults.
        """
        updates = deepcopy(updates)
        patch = deepcopy(chapter_updates or {})
        previous = self._json_dict(project["story_canvas_json"])
        canvas = deepcopy(updates.get("story_canvas") if updates.get("story_canvas") is not None else previous)
        canvas.setdefault("chapters", [])
        canvas.setdefault("scenes", [])
        old_by_order = {int(c.get("chapter_order") or 0): c for c in self._canvas_chapters(previous)}
        canvas["authoring"] = deepcopy(previous.get("authoring") or {})
        source = canvas["authoring"].get("outline_source")
        if source not in {"author", "derived"}:
            # Legacy outlines have no provenance: preserve nonempty text.
            source = "author" if str(project["outline"] or "").strip() else "derived"
        if "outline" in updates and (explicit_outline or updates["outline"] != project["outline"]):
            source = "author"
        canvas["authoring"]["outline_source"] = source
        target = None
        if chapter is not None:
            order = int(chapter["chapter_order"])
            target = next((c for c in self._canvas_chapters(canvas) if int(c.get("chapter_order") or 0) == order), None)
            if target is None:
                target = {"id": f"canvas_ch_{order}", "chapter_order": order,
                          "title": chapter["title"], "goal": chapter["goal"], "scene_ids": []}
                canvas["chapters"].append(target)
            for key in ("title", "goal"):
                if key in patch and patch[key] is not None and (creating or patch[key] != chapter[key]):
                    target[key] = patch[key]
            scene = self._canvas_scene_for_canvas_chapter(canvas, str(target["id"]))
            if not scene:
                scene = {"id": f"scene_{order}_1", "chapter_id": target["id"], "scene_order": 1}
                canvas["scenes"].append(scene)
                target["scene_ids"] = [scene["id"]]
            old_card = self._json_dict(chapter["scene_card_json"])
            card_patch = patch.get("scene_card")
            if isinstance(card_patch, dict):
                if "target_length" in card_patch and card_patch["target_length"] != old_card.get("target_length"):
                    target["target_length"] = card_patch["target_length"]
                for key in SCENE_FIELDS:
                    if key in card_patch and (creating or _plan_value(card_patch[key]) != _plan_value(old_card.get(key))):
                        scene[key] = card_patch[key]
                        for plan_key in {"surface_event": ("trigger_event", "external_event"),
                                         "tension": ("obstacle_escalation",), "ending_beat": ("ending_hook",)}.get(key, ()):
                            target[plan_key] = card_patch[key]
        changed_orders: set[int] = set()
        for node in self._canvas_chapters(canvas):
            order = int(node.get("chapter_order") or 0)
            old = old_by_order.get(order, {})
            old_scenes = [s for s in self._canvas_scenes(previous) if s.get("chapter_id") == old.get("id")]
            scenes = [s for s in self._canvas_scenes(canvas) if s.get("chapter_id") == node.get("id")]
            if scenes:
                old_scene = old_scenes[0] if old_scenes else {}
                for scene_key, plan_keys in (("surface_event", ("trigger_event", "external_event")),
                                             ("tension", ("obstacle_escalation",)), ("ending_beat", ("ending_hook",))):
                    changed_keys = [k for k in plan_keys if _plan_value(node.get(k)) != _plan_value(old.get(k))]
                    if changed_keys:
                        scenes[0][scene_key] = node.get(changed_keys[0], "")
                    elif _plan_value(scenes[0].get(scene_key)) != _plan_value(old_scene.get(scene_key)):
                        for key in plan_keys:
                            node[key] = scenes[0].get(scene_key, "")
            scene_values = lambda rows: [[_plan_value(s.get(k)) for k in SCENE_FIELDS] for s in rows]
            changed = (any(_plan_value(node.get(k)) != _plan_value(old.get(k)) for k in PLAN_FIELDS)
                       or scene_values(scenes) != scene_values(old_scenes))
            node["planning"] = deepcopy(old.get("planning") or {})
            if not previous.get("authoring") and old and not node["planning"].get("source"):
                # Old projects cannot distinguish human plans from model output.
                node["planning"] = {"source": "legacy", "locked": True, "needs_review": True}
            if changed:
                node["planning"] = {"source": "author", "locked": True, "needs_review": False}
                # An old binding must not remain a competing instruction after
                # the author changes the event itself. Explicit rebinding uses
                # the event-pool endpoint and keeps its own contract.
                if node.get("event_pool_id") == old.get("event_pool_id") and any(
                        _plan_value(node.get(k)) != _plan_value(old.get(k))
                        for k in ("goal", "trigger_event", "external_event")):
                    node["event_pool_id"] = ""
                    node.pop("event_contract", None)
                    node.pop("event_sync", None)
                changed_orders.add(order)
        if target is not None:
            # Derive the persisted chapter copy from the resolved canonical plan.
            patch.update({key: target.get(key, "") for key in ("title", "goal")})
            scene = self._canvas_scene_for_canvas_chapter(canvas, str(target["id"])) or {}
            patch["scene_card"] = self._merge_scene_card_planning(
                {**self._json_dict(chapter["scene_card_json"]), **(patch.get("scene_card") or {})},
                self._scene_card_planning_from_canvas(target, scene))
        if canvas.get("pending_plan") and (changed_orders or ("outline" in updates and updates["outline"] != project["outline"])):
            canvas["pending_plan"]["stale"] = True
            canvas["pending_plan"]["report"]["issues"] = ["作者已修改大纲或章节计划，这份候选基于旧内容，请重新规划。"]
        updates["story_canvas"] = canvas
        if source == "derived":
            updates["outline"] = self._canvas_outline(canvas)
        return updates, patch, changed_orders

    def author_revision_order(self, chapter: Any, patch: dict[str, Any], changed_orders: set[int]) -> int | None:
        orders = set(changed_orders)
        if any(key in patch and patch[key] is not None and patch[key] != chapter[key] for key in ("body", "summary")):
            orders.add(int(chapter["chapter_order"]))
        return min(orders) if orders else None

    def _outline_after_canvas_change(self, project: Any, canvas: dict[str, Any]) -> str:
        outline = str(project["outline"] or "")
        previous_canvas = self._json_dict(project["story_canvas_json"])
        # Only maintain an automatically derived outline. Preserve author edits
        # separately from subsequent changes to the concrete chapter plan.
        authoring = deepcopy(previous_canvas.get("authoring") or {})
        source = authoring.get("outline_source")
        if source not in {"author", "derived"}:
            source = "author" if outline.strip() else "derived"
        authoring["outline_source"] = source
        canvas["authoring"] = authoring
        if source == "author":
            return outline
        return self._canvas_outline(canvas)

    def sync_story_canvas_to_chapters(self, project_id: str, start_order: int = 1) -> None:
        storage = self._require_storage()
        project = storage.get_novel_project(project_id)
        if not project:
            raise ValueError("Novel project not found")
        canvas = self._json_dict(project["story_canvas_json"] if "story_canvas_json" in project.keys() else "{}")
        if not canvas:
            return
        normalized = self._compact_story_canvas(canvas)
        if normalized != canvas:
            storage.update_novel_project(project_id, {"story_canvas": normalized, "outline": self._outline_after_canvas_change(project, normalized)})
        self._sync_chapters_from_canvas(project_id, normalized, start_order=start_order)

    def _sync_chapters_from_canvas(self, project_id: str, canvas: dict[str, Any], start_order: int = 1,
                                  only_orders: set[int] | None = None) -> None:
        storage = self._require_storage()
        existing = list(storage.list_novel_chapters(project_id))
        existing_by_order = {int(row["chapter_order"]): row for row in existing}
        material_ids = [str(row["id"]) for row in storage.list_novel_materials(project_id)[:6]]
        for canvas_chapter in self._canvas_chapters(canvas):
            order = self._coerce_int(canvas_chapter.get("chapter_order"), len(existing_by_order) + 1, 1, 99)
            if order < start_order:
                continue
            if only_orders is not None and order not in only_orders:
                continue
            scene = self._scene_card_planning_from_canvas(canvas_chapter, self._canvas_scene_for_canvas_chapter(canvas, str(canvas_chapter.get("id", ""))) or {})
            updates = {
                "title": canvas_chapter.get("title") or f"第{order}章",
                "goal": canvas_chapter.get("goal", canvas_chapter.get("external_event") or ""),
                "source_material_ids": material_ids,
            }
            row = existing_by_order.get(order)
            if row:
                existing_scene_card = self._json_dict(row["scene_card_json"] if "scene_card_json" in row.keys() else "{}")
                updates["scene_card"] = self._merge_scene_card_planning(existing_scene_card, scene)
                storage.update_novel_chapter(row["id"], updates, "canvas")
            else:
                chapter_id = storage.create_novel_chapter(
                    project_id,
                    str(updates["title"]),
                    str(updates["goal"]),
                    "",
                    "",
                    "planned",
                    scene,
                    material_ids,
                    order,
                )
                created = storage.get_novel_chapter(chapter_id)
                if created:
                    existing_by_order[int(created["chapter_order"])] = created

    def _scene_card_planning_from_canvas(self, canvas_chapter: dict[str, Any], scene: dict[str, Any]) -> dict[str, Any]:
        if not canvas_chapter and not scene:
            return {}
        action_pairs = [
            ("触发事件", canvas_chapter.get("trigger_event") or canvas_chapter.get("external_event")),
            ("即时反应", canvas_chapter.get("immediate_reaction")),
            ("阻碍升级", canvas_chapter.get("obstacle_escalation")),
            ("对方反应", canvas_chapter.get("counterpart_reaction")),
            ("人物选择", canvas_chapter.get("character_choice")),
            ("场景后果", canvas_chapter.get("scene_consequence") or canvas_chapter.get("relationship_shift")),
            ("结尾钩子", canvas_chapter.get("ending_hook")),
        ]
        planning = dict(scene)
        if canvas_chapter:
            for scene_key, plan_key in (("surface_event", "trigger_event"), ("tension", "obstacle_escalation"), ("ending_beat", "ending_hook")):
                fallback = (canvas_chapter.get("external_event") if scene_key == "surface_event" else "") or scene.get(scene_key) or ""
                planning[scene_key] = str(canvas_chapter.get(plan_key, fallback)).strip()
        planning.update({
            "event_contract": canvas_chapter.get("event_contract") or {},
            "event_sync": canvas_chapter.get("event_sync") or {},
            "canvas_chapter_id": str(canvas_chapter.get("id") or ""),
            "canvas_scene_id": str(scene.get("id") or ""),
            "canvas_chapter_order": self._coerce_int(canvas_chapter.get("chapter_order"), 0, 0, 999),
            "canvas_chapter_status": str(canvas_chapter.get("status") or ""),
            "canvas_action_chain": [
                {"label": label, "text": str(value).strip()}
                for label, value in action_pairs
                if str(value or "").strip()
            ],
        })
        return planning

    def _merge_scene_card_planning(self, existing: dict[str, Any], scene: dict[str, Any]) -> dict[str, Any]:
        if not scene:
            return existing
        planning_keys = {
            "event_contract",
            "event_sync",
            "id",
            "chapter_id",
            "scene_order",
            "current_scene",
            "pov",
            "present_characters",
            "surface_event",
            "character_desire",
            "tension",
            "required_facts",
            "forbidden_progress",
            "ending_beat",
            "linked_material_ids",
            "canvas_chapter_id",
            "canvas_scene_id",
            "canvas_chapter_order",
            "canvas_chapter_status",
            "canvas_action_chain",
        }
        merged = dict(existing)
        for key in planning_keys:
            if key in scene:
                merged[key] = scene[key]
        return merged

    def _prune_empty_chapters_outside_canvas(self, project_id: str, canvas: dict[str, Any]) -> None:
        storage = self._require_storage()
        max_canvas_order = max([int(item.get("chapter_order") or 0) for item in self._canvas_chapters(canvas)] or [0])
        for row in sorted(storage.list_novel_chapters(project_id), key=lambda item: int(item["chapter_order"]), reverse=True):
            if int(row["chapter_order"]) <= max_canvas_order:
                continue
            if str(row["body"] or "").strip():
                continue
            if storage.list_novel_versions(row["id"]):
                continue
            storage.delete_novel_chapter(row["id"])
