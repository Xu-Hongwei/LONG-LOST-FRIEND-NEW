from __future__ import annotations

import json
from time import perf_counter
from typing import Any

from ...schemas import NovelProjectResponse
from .concurrency import NovelConflictError, NovelOperationGuard
from .config import NOVEL_CANVAS_TIMEOUT_MS
from .event_pool import apply_story_event_pool_delta, bind_story_event_pool_to_chapters, event_pool_replacement_stats, score_story_event


class NovelCanvasMixin:
    def _rolling_event_pool_refresh(self, project: Any, canvas: dict[str, Any], from_order: int, count: int) -> dict[str, Any]:
        pool = canvas.get("event_pool") if isinstance(canvas.get("event_pool"), dict) else {}
        used_ids = {
            str(chapter.get("event_pool_id") or "")
            for chapter in self._canvas_chapters(canvas)
            if int(chapter.get("chapter_order") or 0) <= from_order
        }
        context = {
            "project": {key: project[key] for key in ("title", "genre", "tone", "worldview", "relationship_setup")},
            "novel_state": self._novel_state_until(project, from_order),
            "story_bible": self._json_dict(project["story_bible_json"]),
            "retired_events": pool.get("retired") or [],
        }
        setting_type = str(pool.get("setting_type") or "modern_daily")
        available = [
            event for event in pool.get("active", []) if isinstance(event, dict)
            and event.get("source") in {"remote", "llm", "project", "manual"}
            and event.get("status") in {"fresh", "planned", "mutated"}
            and event.get("use_mode") != "free"
            and str(event.get("id") or "") not in used_ids
            and not score_story_event(event, {"chapter_order": from_order + 1}, context, setting_type)["blocked"]
        ]
        replacement = event_pool_replacement_stats(pool)
        reason = (
            "replace_generic_events" if replacement["requires_remote_add"] else
            "insufficient_candidates" if len(available) < count else "reuse_candidates"
        )
        return {"required": reason != "reuse_candidates", "reason": reason, "available_count": len(available)}

    async def build_canvas(self, llm: Any, project_id: str) -> NovelProjectResponse:
        storage = self._require_storage()
        project = storage.get_novel_project(project_id)
        if not project:
            raise ValueError("Novel project not found")
        initial_chapters = [row for row in storage.list_novel_chapters(project_id) if int(row["chapter_order"]) <= 4]
        if any(storage.list_novel_versions(row["id"]) for row in initial_chapters):
            raise ValueError("Cannot rebuild initial canvas while the first four chapters still have versions")
        guard = NovelOperationGuard(storage, project_id, project["revision"])
        guard.claim()
        story_bible = self._json_dict(project["story_bible_json"])
        materials = storage.list_novel_materials(project_id)
        reset_project = self._project_with_reset_canvas(project)
        fallback_canvas = self._default_extension_canvas(reset_project, {}, 0, 4)
        canvas = fallback_canvas
        event_pool_delta: dict[str, Any] = {}
        event_pool_delta_error = ""
        event_pool_first_update = False
        event_pool_replacement = event_pool_replacement_stats(fallback_canvas.get("event_pool"))
        event_pool_add_count = 0
        try:
            if not llm.configured():
                raise RuntimeError("llm_not_configured")
            event_pool_messages = [
                {"role": "system", "content": self._event_pool_delta_system_prompt()},
                {
                    "role": "user",
                    "content": self._event_pool_delta_source(
                        reset_project,
                        fallback_canvas,
                        initial_chapters,
                        0,
                        4,
                        "Generate the initial project event pool. Return 6 to 10 concrete add candidates grounded in the project genre, tone, worldview, relationship setup, Story Bible, and opening chapter direction. Prefer replacing generic setting_profile placeholders while keeping character story_seed_pool only as translatable flavor.",
                    ),
                },
            ]
            try:
                event_pool_result = await llm.chat_complete(event_pool_messages, timeout_ms=NOVEL_CANVAS_TIMEOUT_MS, response_format={"type": "json_object"})
                guard.check()
                try:
                    event_pool_delta = self._parse_event_pool_delta_response(str(event_pool_result))
                    event_pool_add_count = len(event_pool_delta.get("add") or []) if isinstance(event_pool_delta.get("add"), list) else 0
                except NovelConflictError:
                    raise
                except Exception as delta_exc:
                    event_pool_delta_error = type(delta_exc).__name__
            except NovelConflictError:
                raise
            except Exception as delta_exc:
                event_pool_delta_error = type(delta_exc).__name__
            if event_pool_delta:
                setting_type = str(self._json_dict(fallback_canvas.get("diagnostics")).get("setting_type") or "modern_daily")
                fallback_canvas["event_pool"] = apply_story_event_pool_delta(fallback_canvas.get("event_pool"), event_pool_delta, setting_type)
                event_pool_first_update = True
            canvas_project = self._project_with_story_canvas(reset_project, fallback_canvas)
            canvas_messages = [
                {"role": "system", "content": self._canvas_extend_system_prompt()},
                {"role": "user", "content": self._initial_canvas_source(canvas_project, story_bible, materials)},
            ]
            canvas_result = await llm.chat_complete(canvas_messages, timeout_ms=NOVEL_CANVAS_TIMEOUT_MS, response_format={"type": "json_object"})
            guard.check()
            text = str(canvas_result)
            canvas = self._parse_canvas_response(text, canvas)
            if event_pool_delta:
                self._clear_initial_canvas_event_bindings(canvas)
                setting_type = str(
                    self._json_dict(canvas.get("diagnostics")).get("setting_type")
                    or self._json_dict(fallback_canvas.get("diagnostics")).get("setting_type")
                    or "modern_daily"
                )
                canvas["event_pool"] = bind_story_event_pool_to_chapters(
                    apply_story_event_pool_delta(canvas.get("event_pool"), event_pool_delta, setting_type),
                    self._canvas_chapters(canvas),
                    setting_type,
                    {
                        "project": {
                            "title": project["title"],
                            "genre": project["genre"],
                            "tone": project["tone"],
                            "worldview": project["worldview"],
                            "relationship_setup": project["relationship_setup"],
                            "outline": project["outline"],
                        },
                        "story_promise": canvas.get("story_promise"),
                        "progression_protocol": canvas.get("progression_protocol"),
                        "story_bible": story_bible,
                        "materials": materials,
                        "prefer_concrete_events": True,
                    },
                )
            canvas["diagnostics"] = {
                **self._json_dict(canvas.get("diagnostics")),
                "source": "remote",
                "mode": "initial_rolling",
                "event_pool_reset": True,
                "event_pool_update_source": "remote" if event_pool_delta else "none",
                "event_pool_update_error": event_pool_delta_error,
                "event_pool_first_update": event_pool_first_update,
                "parallel_event_pool_update": False,
                "event_pool_replacement_needed": event_pool_replacement.get("replacement_needed", 0),
                "event_pool_delta_add_count": event_pool_add_count,
                "event_pool_update_missing": bool(event_pool_replacement.get("replacement_needed", 0)) and event_pool_add_count <= 0,
                "event_pool_update_underfilled": event_pool_add_count > 0 and event_pool_add_count < int(event_pool_replacement.get("replacement_needed", 0) or 0),
            }
        except NovelConflictError:
            raise
        except Exception as exc:
            llm.last_chat_error = type(exc).__name__
            if event_pool_delta:
                self._clear_initial_canvas_event_bindings(canvas)
                setting_type = str(self._json_dict(canvas.get("diagnostics")).get("setting_type") or "modern_daily")
                canvas["event_pool"] = bind_story_event_pool_to_chapters(
                    apply_story_event_pool_delta(canvas.get("event_pool"), event_pool_delta, setting_type),
                    self._canvas_chapters(canvas),
                    setting_type,
                    {
                        "project": {
                            "title": project["title"],
                            "genre": project["genre"],
                            "tone": project["tone"],
                            "worldview": project["worldview"],
                            "relationship_setup": project["relationship_setup"],
                            "outline": project["outline"],
                        },
                        "story_promise": canvas.get("story_promise") if isinstance(canvas, dict) else {},
                        "progression_protocol": canvas.get("progression_protocol") if isinstance(canvas, dict) else {},
                        "story_bible": story_bible,
                        "materials": materials,
                        "prefer_concrete_events": True,
                    },
                )
            canvas["diagnostics"] = {
                **self._json_dict(canvas.get("diagnostics")),
                "source": "local",
                "mode": "initial_rolling",
                "event_pool_reset": True,
                "fallback_reason": type(exc).__name__,
                "fallback_detail": str(exc)[:240],
                "event_pool_update_source": "remote" if event_pool_delta else "none",
                "event_pool_update_error": event_pool_delta_error,
                "event_pool_first_update": event_pool_first_update,
                "parallel_event_pool_update": False,
                "event_pool_replacement_needed": event_pool_replacement.get("replacement_needed", 0),
                "event_pool_delta_add_count": event_pool_add_count,
                "event_pool_update_missing": bool(event_pool_replacement.get("replacement_needed", 0)) and event_pool_add_count <= 0,
                "event_pool_update_underfilled": event_pool_add_count > 0 and event_pool_add_count < int(event_pool_replacement.get("replacement_needed", 0) or 0),
            }
        canvas = self._story_canvas_with_materials(canvas, materials)
        self._sync_bound_event_contracts(canvas)
        if not await self._accept_canvas_plan(llm, project, canvas,
                                             [int(c["chapter_order"]) for c in self._canvas_chapters(canvas)], guard):
            return self.project_response(project_id)
        with guard.write():
            storage.update_novel_project(project_id, {"story_canvas": canvas, "outline": self._outline_after_canvas_change(project, canvas)})
            self._prune_empty_chapters_outside_canvas(project_id, canvas)
            self._sync_chapters_from_canvas(project_id, canvas)
            return self.project_response(project_id)

    def _clear_initial_canvas_event_bindings(self, canvas: dict[str, Any]) -> None:
        for chapter in self._canvas_chapters(canvas):
            chapter["event_pool_id"] = ""
            chapter.pop("event_pool_score", None)
            chapter.pop("event_pool_reasons", None)
            chapter.pop("event_pool_penalties", None)
            chapter.pop("event_contract", None)
            chapter.pop("event_sync", None)

    def _project_with_reset_canvas(self, project: Any) -> Any:
        try:
            data = {key: project[key] for key in project.keys()}
        except Exception:
            data = dict(project) if isinstance(project, dict) else {}
        data["story_canvas_json"] = "{}"
        return data

    def _project_with_story_canvas(self, project: Any, canvas: dict[str, Any]) -> Any:
        try:
            data = {key: project[key] for key in project.keys()}
        except Exception:
            data = dict(project) if isinstance(project, dict) else {}
        data["story_canvas_json"] = json.dumps(canvas or {}, ensure_ascii=False)
        return data

    async def extend_canvas(
        self,
        llm: Any,
        project_id: str,
        from_chapter_order: int | None = None,
        count: int = 4,
        instruction: str = "",
        guard: NovelOperationGuard | None = None,
    ) -> NovelProjectResponse:
        storage = self._require_storage()
        started = perf_counter()
        timings: dict[str, int] = {}
        input_characters: dict[str, int] = {}

        async def call_stage(stage: str, messages: list[dict[str, str]]) -> str:
            stage_started = perf_counter()
            input_characters[stage] = sum(len(message["content"]) for message in messages)
            try:
                return await llm.chat_complete(messages, timeout_ms=NOVEL_CANVAS_TIMEOUT_MS, response_format={"type": "json_object"})
            finally:
                timings[stage] = round((perf_counter() - stage_started) * 1000)

        project = storage.get_novel_project(project_id)
        if not project:
            raise ValueError("Novel project not found")
        if guard is None:
            guard = NovelOperationGuard(storage, project_id, project["revision"])
            guard.claim()
        guard.check()
        current_canvas = self._json_dict(project["story_canvas_json"] if "story_canvas_json" in project.keys() else "{}")
        current_chapters = self._canvas_chapters(current_canvas)
        db_chapters = storage.list_novel_chapters(project_id)
        max_canvas_order = max([int(item.get("chapter_order") or 0) for item in current_chapters] or [0])
        max_written_order = max([
            int(row["chapter_order"])
            for row in db_chapters
            if str(row["body"] or "").strip()
        ] or [0])
        if from_chapter_order is not None:
            # Chapter generation is a rolling window anchored to the chapter the
            # user just wrote. Do not jump past stale future drafts that may be
            # present from earlier experiments or regenerations.
            from_order = from_chapter_order
        else:
            from_order = max(max_canvas_order, max_written_order)
        from_order = max(0, min(int(from_order), 999))
        count = max(2, min(int(count), 6))
        event_canvas = current_canvas
        fallback = self._default_extension_canvas(project, event_canvas, from_order, count)
        event_pool_delta: dict[str, Any] = {}
        event_pool_delta_error = ""
        event_pool_first_update = False
        event_pool_replacement = event_pool_replacement_stats(event_canvas.get("event_pool"))
        refresh = self._rolling_event_pool_refresh(project, event_canvas, from_order, count)
        event_pool_add_count = 0
        try:
            if not llm.configured():
                raise RuntimeError("llm_not_configured")
            event_pool_messages = [
                {"role": "system", "content": self._event_pool_delta_system_prompt()},
                {"role": "user", "content": self._event_pool_delta_source(project, event_canvas, db_chapters, from_order, count, instruction)},
            ]
            try:
                event_pool_result = await call_stage("event_pool", event_pool_messages) if refresh["required"] else "{}"
                guard.check()
                try:
                    event_pool_delta = self._parse_event_pool_delta_response(str(event_pool_result))
                    event_pool_add_count = len(event_pool_delta.get("add") or []) if isinstance(event_pool_delta.get("add"), list) else 0
                except NovelConflictError:
                    raise
                except Exception as delta_exc:
                    event_pool_delta_error = type(delta_exc).__name__
            except NovelConflictError:
                raise
            except Exception as delta_exc:
                event_pool_delta_error = type(delta_exc).__name__
            if event_pool_delta:
                setting_type = str(self._json_dict(event_canvas.get("diagnostics")).get("setting_type") or "modern_daily")
                event_canvas = json.loads(json.dumps(event_canvas, ensure_ascii=False))
                event_canvas["event_pool"] = apply_story_event_pool_delta(event_canvas.get("event_pool"), event_pool_delta, setting_type)
                event_pool_first_update = True
            canvas_project = self._project_with_story_canvas(project, event_canvas)
            fallback = self._default_extension_canvas(canvas_project, event_canvas, from_order, count)
            canvas_messages = [
                {"role": "system", "content": self._canvas_extend_system_prompt()},
                {"role": "user", "content": self._canvas_extend_source(canvas_project, event_canvas, db_chapters, from_order, count, instruction)},
            ]
            canvas_result = await call_stage("canvas", canvas_messages)
            guard.check()
            text = str(canvas_result)
            extension = self._parse_canvas_response(text, fallback)
            extension["diagnostics"] = {
                **self._json_dict(extension.get("diagnostics")),
                "source": "remote",
                "mode": "rolling_extend",
                "event_pool_update_source": "remote" if event_pool_delta else "none",
                "event_pool_update_error": event_pool_delta_error,
                "event_pool_first_update": event_pool_first_update,
                "parallel_event_pool_update": False,
                "event_pool_replacement_needed": event_pool_replacement.get("replacement_needed", 0),
                "event_pool_delta_add_count": event_pool_add_count,
                "event_pool_update_missing": bool(event_pool_replacement.get("replacement_needed", 0)) and event_pool_add_count <= 0,
                "event_pool_update_underfilled": event_pool_add_count > 0 and event_pool_add_count < int(event_pool_replacement.get("replacement_needed", 0) or 0),
            }
        except NovelConflictError:
            raise
        except Exception as exc:
            llm.last_chat_error = type(exc).__name__
            extension = {
                **fallback,
                "diagnostics": {
                    **self._json_dict(fallback.get("diagnostics")),
                    "source": "local",
                    "mode": "rolling_extend",
                    "fallback_reason": type(exc).__name__,
                    "fallback_detail": str(exc)[:240],
                    "event_pool_update_source": "none",
                    "event_pool_update_error": event_pool_delta_error,
                    "event_pool_first_update": event_pool_first_update,
                    "parallel_event_pool_update": False,
                    "event_pool_replacement_needed": event_pool_replacement.get("replacement_needed", 0),
                    "event_pool_delta_add_count": event_pool_add_count,
                    "event_pool_update_missing": bool(event_pool_replacement.get("replacement_needed", 0)) and event_pool_add_count <= 0,
                    "event_pool_update_underfilled": event_pool_add_count > 0 and event_pool_add_count < int(event_pool_replacement.get("replacement_needed", 0) or 0),
                },
            }
            if event_pool_delta:
                extension["diagnostics"]["event_pool_update_source"] = "remote"
        extension["diagnostics"].update({
            "event_pool_refresh": refresh,
            "event_pool_update_source": "reused" if not refresh["required"] else extension["diagnostics"].get("event_pool_update_source", "none"),
            "timings_ms": {**timings, "planning_total": round((perf_counter() - started) * 1000)},
            "remote_call_count": len(timings),
            "input_characters": input_characters,
        })
        materials = storage.list_novel_materials(project_id)
        character_card = None
        try:
            character_id = str(project["character_id"] or "").strip()
            visitor_id = str(project["visitor_id"] or "").strip()
            if character_id:
                character_card = storage.get_character_card(character_id, visitor_id)
        except Exception:
            character_card = None
        scoring_context = {
            "project": {
                "title": project["title"],
                "genre": project["genre"],
                "tone": project["tone"],
                "protagonist": project["protagonist"],
                "worldview": project["worldview"],
                "relationship_setup": project["relationship_setup"],
                "outline": project["outline"],
            },
            "character": character_card or {},
            "story_bible": self._json_dict(project["story_bible_json"]),
            "materials": materials,
            "novel_state": self._novel_state_until(project, from_order),
            "recent_chapters": db_chapters,
            "story_promise": current_canvas.get("story_promise") if isinstance(current_canvas, dict) else {},
            "progression_protocol": current_canvas.get("progression_protocol") if isinstance(current_canvas, dict) else {},
            "bind_after_order": from_order,
            "replace_through_order": from_order + count,
            "protected_orders": [int(row["chapter_order"]) for row in db_chapters
                                 if str(row["body"] or "").strip() or row["status"] == "locked"],
            "prefer_concrete_events": True,
        }
        canvas = self._merge_extended_canvas(current_canvas, extension, from_order, scoring_context)
        replanned = set(canvas["diagnostics"].get("replanned_orders") or [])
        if not await self._accept_canvas_plan(llm, project, canvas, sorted(replanned), guard):
            return self.project_response(project_id)
        with guard.write():
            storage.update_novel_project(project_id, {"story_canvas": canvas, "outline": self._outline_after_canvas_change(project, canvas)})
            self._sync_chapters_from_canvas(project_id, canvas, start_order=from_order + 1, only_orders=replanned)
            return self.project_response(project_id)
