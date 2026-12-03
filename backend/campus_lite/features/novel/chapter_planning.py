"""Complete missing chapter planning before beats or prose can run."""
from copy import deepcopy
import json

from .config import NOVEL_CANVAS_TIMEOUT_MS
from .concurrency import NovelConflictError


ACTION_FIELDS = ("external_event", "trigger_event", "immediate_reaction", "obstacle_escalation",
                 "counterpart_reaction", "character_choice", "scene_consequence", "relationship_shift", "ending_hook")
REQUIRED_SCENE_FIELDS = ("current_scene", "pov", "present_characters", "character_desire", "tension", "ending_beat")


class NovelChapterPlanningMixin:
    async def _complete_chapter_plan(self, llm, project, chapter, target_length, guard):
        """Fill blanks only. Persist a reviewed plan atomically, never write prose here."""
        storage = self._require_storage()
        canvas = deepcopy(self._json_dict(project["story_canvas_json"]))
        order = int(chapter["chapter_order"])
        node = next((c for c in self._canvas_chapters(canvas) if int(c.get("chapter_order") or 0) == order), None)
        if node is None:
            node = {"id": f"canvas_ch_{order}", "chapter_order": order, "title": chapter["title"],
                    "goal": chapter["goal"], "target_length": target_length, "scene_ids": [],
                    "planning": {"source": "author", "locked": True}}
            canvas.setdefault("chapters", []).append(node)
        scene = self._canvas_scene_for_canvas_chapter(canvas, str(node["id"]))
        if scene is None:
            scene = {"id": f"scene_{order}_1", "chapter_id": node["id"], "scene_order": 1}
            canvas.setdefault("scenes", []).append(scene)
            node["scene_ids"] = [scene["id"]]
        # Current saved editor constraints are authoritative, including author blanks.
        card = self._json_dict(chapter["scene_card_json"])
        for key in (*REQUIRED_SCENE_FIELDS, "required_facts", "forbidden_progress"):
            if key in card:
                scene[key] = card[key]
        missing_actions = [key for key in ACTION_FIELDS if not str(node.get(key) or "").strip()]
        missing_scenes = [key for key in REQUIRED_SCENE_FIELDS if not str(scene.get(key) or "").strip()]
        if not missing_actions and not missing_scenes:
            return True, "already_complete"
        if not str(chapter["goal"] or "").strip():
            return False, "请先填写本章剧情概述，再补全章节规划。"
        if not llm.configured():
            return False, "章节规划不完整，模型不可用；请补全动作链与场景卡后再生成正文。"
        template = {"actions": {k: "" for k in missing_actions}, "scene": {k: "" for k in missing_scenes}}
        source = "\n\n".join([
            self._chapter_author_intent_prompt(project, chapter),
            self._review_previous_prose(project, chapter),
            "[当前正文，仅作已有事实，不得重写]", str(chapter["body"] or ""),
            "[已有规划，非空字段不可修改]", json.dumps({"chapter": node, "scene": scene}, ensure_ascii=False),
            "[仅填这些空字段]", json.dumps(template, ensure_ascii=False),
        ])
        if len(source) > 60000:
            return False, "章节规划资料超过检查容量，请缩小本章范围后重试。"
        try:
            messages = [
                {"role": "system", "content": "你是章节规划编辑，只补齐当前章空缺动作链和场景卡，不写正文。"
                 "严格输出模板结构的 JSON，所有值为非空中文字符串；不得添加字段，不得修改已有内容。"
                 "必须落实作者本章目标与结尾边界；无关系变化可明确写关系维持现状。"
                 "没有额外阻碍时写清本章仅需完成的核对工作，对方反应写已有在场人物如何配合；不要留空，不要凭空制造支线。"},
                {"role": "user", "content": source},
            ]
            for attempt in range(2):
                text = await llm.chat_complete(messages, timeout_ms=NOVEL_CANVAS_TIMEOUT_MS, response_format={"type": "json_object"})
                guard.check()
                try:
                    raw = self._load_llm_json_object(text, "chapter_plan_completion")
                    if set(raw) != set(template):
                        raise ValueError("返回结构应只有 actions 和 scene")
                    for group in template:
                        values = raw[group]
                        if not isinstance(values, dict) or set(values) != set(template[group]):
                            raise ValueError(f"{group} 字段与模板不一致")
                        invalid = [key for key, value in values.items() if not isinstance(value, str) or not value.strip() or len(value) > 1000]
                        if invalid:
                            raise ValueError("缺失或无效字段：" + "、".join(invalid))
                    break
                except (ValueError, TypeError) as exc:
                    if attempt:
                        return False, "本章规划补全仍不完整，请补全动作链和场景卡后重试；正文生成尚未开始。"
                    messages = [*messages, {"role": "assistant", "content": str(text)[:10000]},
                                {"role": "user", "content": str(exc) + "。请修正并返回完整模板，只补空项，不改已有作者内容。"}]
            for group, destination in (("actions", node), ("scene", scene)):
                for key, value in raw[group].items():
                    destination[key] = value.strip()
            # Review but do not rewrite a protected author's existing fields.
            node["planning"] = {**node.get("planning", {}), "locked": True}
            if not await self._accept_canvas_plan(llm, project, canvas, [order], guard):
                return False, "本章补全规划尚未通过检查；请查看待复核草案，正文生成尚未开始。"
            node["planning"]["completion_source"] = "model"
            with guard.write():
                storage.update_novel_project(project["id"], {"story_canvas": canvas})
                # Copy only planning, preserving chapter title, prose, summary and versions.
                saved_card = self._json_dict(storage.get_novel_chapter(chapter["id"])["scene_card_json"])
                saved_card = self._merge_scene_card_planning(saved_card, self._scene_card_planning_from_canvas(node, scene))
                saved_card["target_length"] = target_length
                storage.update_novel_chapter(chapter["id"], {"scene_card": saved_card}, "system")
            return True, "completed"
        except NovelConflictError:
            raise
        except Exception as exc:
            guard.check()
            return False, f"本章规划补全未完成（{type(exc).__name__}），已保留原内容，正文生成尚未开始。"
