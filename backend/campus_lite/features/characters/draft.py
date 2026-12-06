"""Character draft orchestration with an explicit model transport dependency."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Protocol

from ...llm_parts.results import ModelResult
from ...setting_types import normalize_setting_type, setting_guidance
from ...response_policy import PRODUCT_CAPABILITIES
from .draft_parsing import parse_character_draft_json
from .draft_policy import (
    character_draft_part_fields, complete_character_draft_fields, complete_story_seed_pool,
    fallback_character_draft, fallback_setting_notes, rewrite_anchor_template,
)

logger = logging.getLogger(__name__)


CHARACTER_DRAFT_TIMEOUT_MS = int(os.getenv("CHARACTER_DRAFT_TIMEOUT_MS") or "60000")
CHARACTER_DRAFT_CORE_PROMPT = (
    "Expand a short idea into the CORE persona fields of a fictional AI chat character. "
    "Return strict JSON only: {\"character\": {...}}. Include only these character keys: "
    "name, archetype, tagline, gender, setting_type, setting_notes, bio, personality, scenario, "
    "speech_style, relationship_pace, opening_line, boundaries, anti_patterns. "
    "Use natural Chinese for user-facing fields. gender must be Chinese display text. "
    "setting_type is fixed by the request. Do not write style samples or story_seed_pool here."
    + PRODUCT_CAPABILITIES + "开场白不得声称已保存用户信息或保证永久记忆。"
)
CHARACTER_DRAFT_PACK_PROMPT = (
    "Expand a short idea into the STYLE AND SEED PACK fields of a fictional AI chat character. "
    "Return strict JSON only: {\"character\": {...}}. Include only these character keys: "
    "likes, dislikes, mes_example, creator_notes, system_prompt, post_history_instructions, "
    "interaction_policy, story_seed_pool, voice, visual. "
    "interaction_policy must include initiative_level, action_density, action_style, comfort_style, "
    "question_style, and memory_style. action_density must be a concrete Chinese behavior-density sentence, "
    "not low/medium/high; explain when actions appear, what kind of actions fit, and what repetition to avoid. "
    "voice must include sentence_rhythm, 4 to 6 signature_moves, 4 to 6 avoid items, and 4 to 6 sample_lines. "
    "story_seed_pool is a default translatable material pack, not fixed plot and not mandatory scenes. "
    "Include 4 to 8 compact places, 4 to 8 visible event_seeds, 4 to 8 relationship hook_seeds, "
    "3 to 6 motifs, and 3 to 6 forbidden_defaults. Make every item concrete, reusable, and translatable; "
    "do not lock a future novel chapter or decide what happens next. Use natural Chinese."
    + PRODUCT_CAPABILITIES + "对话示例和行为规则不得许诺永久记忆；追问方式只定义必要提问的表达，不要求每轮提问。"
)


class DraftModel(Protocol):
    @property
    def provider(self) -> object: ...

    def provider_name(self) -> str: ...

    async def chat_complete(
        self, messages: list[dict[str, str]], *, timeout_ms: int,
        response_format: dict[str, str], temperature: float,
    ) -> str: ...


class GenerateCharacterDraft:
    def __init__(self, model: DraftModel) -> None:
        self.model = model

    async def execute(
        self,
        prompt: str,
        template: dict[str, Any] | None = None,
        setting_type: str = "modern_daily",
        setting_notes: str = "",
        draft_mode: str = "complete",
    ) -> ModelResult:
        normalized_setting = normalize_setting_type(setting_type)
        normalized_mode = "rewrite" if draft_mode == "rewrite" else "complete"
        effective_template = rewrite_anchor_template(template) if normalized_mode == "rewrite" else template
        mode_instruction = (
            "生成模式：整卡重写。只保留模板里的角色名、题材类型和题材补充作为锚点；"
            "用户粗设定是新的核心。其他旧字段不要沿用，可以大幅重写成完整角色卡。"
            if normalized_mode == "rewrite"
            else
            "生成模式：补全润色。保留模板中明确且高质量的用户自写内容；"
            "补齐空字段，重写占位、模板化、过短或低质量字段。"
        )
        user = (
            f"用户粗设定：{prompt}\n"
            f"题材类型：{setting_guidance(normalized_setting, setting_notes)}\n"
            f"{mode_instruction}\n"
            f"可参考模板：{json.dumps(effective_template or {}, ensure_ascii=False)}\n"
            "如果参考模板的世界观、地点、道具、称呼或职业与题材类型冲突，请只保留兼容的人格核心，"
            "并按题材类型重写 scenario、personality、speech_style、relationship_pace、opening_line、"
            "boundaries、interaction_policy、voice 和 visual。请扩写成完整角色卡 JSON。不要保存角色，只返回草稿。"
        )
        if not self.model.provider:
            diagnostics = {
                "source": "fallback",
                "core_source": "fallback",
                "pack_source": "fallback",
                "error": "llm_not_configured",
                "timeout_ms": CHARACTER_DRAFT_TIMEOUT_MS,
            }
            return ModelResult(fallback_character_draft(prompt, effective_template, normalized_setting, setting_notes), error='llm_not_configured', diagnostics=diagnostics)
        fallback = fallback_character_draft(prompt, effective_template, normalized_setting, setting_notes)
        core_task = self._generate_part(
            "core",
            CHARACTER_DRAFT_CORE_PROMPT,
            user,
            {"name", "archetype", "tagline", "gender", "setting_type", "setting_notes", "bio", "personality", "scenario", "speech_style", "relationship_pace", "opening_line", "boundaries", "anti_patterns"},
        )
        pack_task = self._generate_part(
            "pack",
            CHARACTER_DRAFT_PACK_PROMPT,
            user,
            {"likes", "dislikes", "mes_example", "creator_notes", "system_prompt", "post_history_instructions", "interaction_policy", "story_seed_pool", "voice", "visual"},
        )
        core_part, pack_part = await asyncio.gather(core_task, pack_task)
        core_source = core_part["source"]
        pack_source = pack_part["source"]
        merged = {
            **fallback,
            **core_part["character"],
            **pack_part["character"],
            "setting_type": normalized_setting,
        }
        merged["setting_notes"] = fallback_setting_notes(
            normalized_setting,
            prompt,
            str(merged.get("setting_notes") or setting_notes or ""),
        )
        seed_pool = merged.get("story_seed_pool") if isinstance(merged.get("story_seed_pool"), dict) else {}
        merged["story_seed_pool"] = complete_story_seed_pool(
            seed_pool,
            normalized_setting,
            prompt,
            setting_notes,
        )
        merged = complete_character_draft_fields(merged, prompt, effective_template, normalized_setting, setting_notes)
        errors = [str(item["error"]) for item in [core_part, pack_part] if item.get("error")]
        if core_source == "remote" and pack_source == "remote":
            source = "remote"
        elif core_source == "remote" or pack_source == "remote":
            source = "partial"
        else:
            source = "fallback"
        error = None if source in {"remote", "partial"} else (errors[0] if errors else "CharacterDraftFallback")
        diagnostics = {
            "source": source,
            "core_source": core_source,
            "pack_source": pack_source,
            "core_error": core_part.get("error") or "",
            "pack_error": pack_part.get("error") or "",
            "error": "; ".join(errors),
            "timeout_ms": CHARACTER_DRAFT_TIMEOUT_MS,
            "parallel": True,
            "provider": self.model.provider_name(),
        }
        return ModelResult(merged, error=error, diagnostics=diagnostics)

    async def _generate_part(
        self,
        part: str,
        system_prompt: str,
        user_prompt: str,
        allowed_keys: set[str],
    ) -> dict[str, Any]:
        try:
            text = await self.model.chat_complete(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                timeout_ms=CHARACTER_DRAFT_TIMEOUT_MS,
                response_format={"type": "json_object"},
                temperature=0.55,
            )
            parsed = parse_character_draft_json(text)
            if not parsed:
                return {"part": part, "source": "fallback", "error": "InvalidCharacterDraftJson", "character": {}}
            return {
                "part": part,
                "source": "remote",
                "error": "",
                "character": character_draft_part_fields(parsed, allowed_keys),
            }
        except Exception as exc:
            logger.warning("character draft %s generation failed: %s", part, exc)
            return {"part": part, "source": "fallback", "error": type(exc).__name__, "character": {}}
