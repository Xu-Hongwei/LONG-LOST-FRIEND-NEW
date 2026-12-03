from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ...schemas import NovelChapter, NovelProjectResponse
from ...storage import Storage
from .concurrency import NovelConflictError, NovelOperationGuard
from .config import NOVEL_GENERATION_TIMEOUT_MS


class NovelGenerationMixin:
    def _write_chapter_generation_progress(self, storage: Storage, chapter_id: str, progress: dict[str, Any]) -> None:
        try:
            chapter = storage.get_novel_chapter(chapter_id)
            if not chapter:
                return
            scene_card = self._json_dict(chapter["scene_card_json"] if "scene_card_json" in chapter.keys() else "{}")
            scene_card["generation_progress"] = progress
            storage.update_novel_chapter(chapter_id, {"scene_card": scene_card}, "system")
        except Exception:
            return

    async def generate_chapter(
        self,
        llm: Any,
        project_id: str,
        chapter_id: str | None,
        instruction: str,
        target_length: int,
        defer_postprocess: bool = False,
    ) -> tuple[NovelProjectResponse, NovelChapter]:
        storage = self._require_storage()
        with storage.transaction():
            project = storage.get_novel_project(project_id)
            if not project:
                raise ValueError("Novel project not found")
            if chapter_id:
                chapter = storage.get_novel_chapter(chapter_id)
                if not chapter or chapter["project_id"] != project_id:
                    raise ValueError("Novel chapter not found")
                effective_instruction = self._usable_instruction(instruction) or str(chapter["goal"] or "").strip() or "承接前文，推进一个可验证的小目标。"
            else:
                effective_instruction = self._usable_instruction(instruction) or "承接前文，推进一个可验证的小目标。"
                chapter_id = storage.create_novel_chapter(project_id, "下一章", "承接前文，完成一个具体事件中的关系推进。", "", "", "drafting")
                chapter = storage.get_novel_chapter(chapter_id)
            assert chapter is not None
            project = storage.get_novel_project(project_id)
            guard = NovelOperationGuard(storage, project_id, project["revision"])
            guard.claim()
        scene_card: dict[str, Any] | None = None
        progress_payload: dict[str, Any] = {}

        def mark_progress(stage: str, percent: int, detail: str, source: str = "backend") -> None:
            nonlocal progress_payload, scene_card
            stopped_at = progress_payload.get("stage") if stage == "failed" else None
            progress_payload = {
                "run_id": guard.run_id,
                "stage": stage,
                "percent": percent,
                "detail": detail,
                "source": source,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                **({"stopped_at": stopped_at} if stopped_at else {}),
            }
            if isinstance(scene_card, dict):
                scene_card["generation_progress"] = progress_payload
            with guard.write():
                self._write_chapter_generation_progress(storage, chapter["id"], progress_payload)

        try:
            mark_progress("collecting", 10, "读取章节、画布、素材和上一章尾段")
            mark_progress("collecting", 14, "检查并补全本章动作链和场景卡；通过规划检查后才开始正文")
            ready, planning_detail = await self._complete_chapter_plan(llm, project, chapter, target_length, guard)
            if not ready:
                mark_progress("failed", 100, planning_detail, "backend")
                return self.project_response(project_id), self._chapter_from_row(storage.get_novel_chapter(chapter["id"]), include_versions=True)
            project = storage.get_novel_project(project_id)
            chapter = storage.get_novel_chapter(chapter["id"])
            materials = storage.list_novel_materials(project_id)
            previous = storage.list_novel_chapters(project_id)
            mark_progress("state", 22, "本地重建截至上一章的 Novel State", "local")
            scene_card = self._chapter_scene_card(project, chapter, materials, previous, effective_instruction, target_length)
            scene_card["generation_progress"] = progress_payload
            mark_progress("beats", 32, "远程拆出 Scene Beats 和可见动作链", "remote")
            scene_beats, beat_source = await self._build_scene_beats(
                llm,
                project,
                chapter,
                materials,
                previous,
                effective_instruction,
                target_length,
                scene_card,
            )
            mark_progress(
                "beats",
                40,
                "场景节拍已返回" if beat_source == "remote" else "远程场景不可用，使用本地场景节拍",
                beat_source,
            )
            source = self._chapter_source(project, chapter, materials, previous, effective_instruction, target_length, scene_card, scene_beats)
            source_name = "remote"
            try:
                if not llm.configured():
                    raise RuntimeError("llm_not_configured")
                mark_progress("drafting", 48, "远程生成当前章正文", "remote")
                text = await llm.chat_complete([
                    {"role": "system", "content": self._chapter_system_prompt()},
                    {"role": "user", "content": source},
                ], timeout_ms=NOVEL_GENERATION_TIMEOUT_MS)
                parsed = self._parse_chapter_response(text, target_length)
                mark_progress("local_check", 60, "本地检查内部字段、空正文和重复段落", "local")
                local_check = self._chapter_local_check(parsed.get("body", ""), target_length)
                if local_check["blockers"]:
                    audit = {
                        "pass": False,
                        "hard_fail": True,
                        "rewrite_required": True,
                        "issues": local_check["blockers"],
                        "warnings": local_check["warnings"],
                        "rewrite_brief": "正文包含内部字段、内部编号、重复段落或明显元叙述，需要在保留事实的前提下重写为纯小说正文。",
                        "source": "local",
                    }
                else:
                    mark_progress("reviewing", 72, "远程审稿：检查事件、对白、选择和钩子", "remote")
                    audit = await self._audit_chapter(llm, project, chapter, scene_card, scene_beats, parsed, target_length, local_check)
                rewrite_applied = False
                if self._audit_requires_rewrite(audit, target_length):
                    mark_progress("rewriting", 82, "远程按审稿意见重写一次", "remote")
                    rewrite_text = await llm.chat_complete([
                        {"role": "system", "content": self._chapter_system_prompt()},
                        {"role": "user", "content": self._rewrite_source(project, chapter, scene_card, scene_beats, parsed, audit, target_length)},
                    ], timeout_ms=NOVEL_GENERATION_TIMEOUT_MS)
                    parsed = self._parse_chapter_response(rewrite_text, target_length)
                    rewrite_applied = True
                    local_check = self._chapter_local_check(parsed.get("body", ""), target_length)
                    if local_check["blockers"]:
                        raise ValueError("Chapter rewrite still failed local blockers: " + "; ".join(local_check["blockers"][:4]))
                    initial_audit = audit
                    mark_progress("reviewing", 86, "重写已返回，复核本章目标与主线", "remote")
                    audit = await self._audit_chapter(llm, project, chapter, scene_card, scene_beats, parsed, target_length, local_check)
                    audit["initial_issues"] = initial_audit.get("issues", [])
                else:
                    mark_progress("rewriting", 82, "审稿未完成，保留正文草稿" if audit.get("review_status") == "unavailable" else "审稿通过，无需重写", "remote")
                audit = {**audit, "rewrite_applied": rewrite_applied}
            except NovelConflictError:
                raise
            except Exception as exc:
                llm.last_chat_error = type(exc).__name__
                source_name = "mock"
                mark_progress("fallback", 100, f"远程正文失败，已返回本地正文草稿：{type(exc).__name__}", "local")
                parsed = self._mock_chapter(project, chapter, materials, target_length, scene_card, scene_beats)
                audit = {"pass": False, "source": "fallback", "issues": [type(exc).__name__], "rewrite_applied": False}
            review_accepted = audit.get("review_status") != "unavailable" and not self._audit_requires_rewrite(audit, target_length)
            should_update_global_state = source_name != "mock" and review_accepted
            if should_update_global_state and not defer_postprocess:
                mark_progress("handoff", 88, "生成章节交接单并更新全局状态", "remote")
                handoff, handoff_source = await self._build_chapter_handoff(llm, project, chapter, scene_card, scene_beats, parsed)
                postprocess = {"status": "done", "mode": "sync", "updated_at": datetime.now(timezone.utc).isoformat()}
            elif should_update_global_state:
                handoff, handoff_source = {}, "pending"
                postprocess = {
                    "status": "pending",
                    "mode": "background",
                    "steps": ["handoff", "novel_state", "rolling_canvas"],
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
                mark_progress("handoff", 88, "正文已返回，后台交接排队中", "backend")
            else:
                reason = "mock_fallback" if source_name == "mock" else "review_not_passed"
                handoff, handoff_source = {}, "skipped_mock" if source_name == "mock" else "skipped_review"
                postprocess = {"status": "skipped", "reason": reason, "updated_at": datetime.now(timezone.utc).isoformat()}
                if source_name != "mock":
                    mark_progress("done", 100, "正文草稿已保存；审稿未通过或未完成，交接和后续规划已暂停。", "backend")
                    progress_payload["stopped_at"] = "reviewing"
                audit = {
                    **audit,
                    "global_state_skipped": True,
                    "skip_reason": reason,
                }
            next_scene_card = {
                **scene_card,
                "generation_instruction": effective_instruction,
                "scene_beats": scene_beats,
                "beat_source": beat_source,
                "chapter_audit": audit,
                "chapter_handoff": handoff,
                "handoff_source": handoff_source,
                "postprocess": postprocess,
                "generation_progress": progress_payload,
            }
            with guard.write():
                storage.update_novel_chapter(
                    chapter["id"],
                    {
                        "title": parsed["title"],
                        "summary": parsed["summary"],
                        "body": parsed["body"],
                        "status": "draft",
                        "scene_card": next_scene_card,
                        "source_material_ids": parsed["source_material_ids"],
                    },
                    source_name,
                )
                if should_update_global_state and not defer_postprocess:
                    self._mark_following_chapters_affected(project_id, int(chapter["chapter_order"]))
                    self._update_novel_state_after_chapter_sync(project_id, project, chapter, parsed, handoff)
                    self._update_canvas_from_completed_chapter(project_id, chapter, next_scene_card, parsed)
                else:
                    self._mark_following_chapters_affected(project_id, int(chapter["chapter_order"]))
                    self.rebuild_novel_state_from_latest_chapters_sync(project_id)
            if should_update_global_state and not defer_postprocess:
                mark_progress("replan", 96, "同步滚动重规划后续两章画布和场景卡", "remote")
                await self.extend_canvas(
                    llm,
                    project_id,
                    int(chapter["chapter_order"]),
                    2,
                    "当前章节已经完成。请基于最新 Novel State 和本章交接单，只滚动重规划后续两章。",
                    guard=guard,
                )
                mark_progress("done", 100, "正文、状态和后续画布已更新", "backend")
            with guard.write():
                updated = storage.get_novel_chapter(chapter["id"])
                assert updated is not None
                return self.project_response(project_id), self._chapter_from_row(updated, include_versions=True)
        except NovelConflictError:
            guard.supersede_progress(chapter_id)
            raise
