from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from .results import ModelResult, value_adapter
from .parsing import AnalysisFormatError
from .relationship_prompt import RELATIONSHIP_EVENT_PROMPT, bond_analysis_context, repair_context

from ..schemas import CharacterCard, MemoryItem
from ..persona_policy import character_constraints


logger = logging.getLogger(__name__)

RELATIONSHIP_STAGE_TIMEOUT_MS = 12_000
BOND_STAGE_TIMEOUT_MS = 24_000


class LlmAnalysisMixin:
    @value_adapter
    async def extract_memories(self, *args, **kwargs):
        return (await self.extract_memories_result(*args, **kwargs)).value

    @value_adapter
    async def score_character_state(self, *args, **kwargs):
        return (await self.score_character_state_result(*args, **kwargs)).value

    @value_adapter
    async def extract_relationship_events(self, *args, **kwargs):
        return (await self.extract_relationship_events_result(*args, **kwargs)).value

    @value_adapter
    async def analyze_turn(self, *args, **kwargs):
        return (await self.analyze_turn_result(*args, **kwargs)).value


    async def extract_memories_result(self, user_message: str, assistant_reply: str, memory_context: dict | None = None) -> ModelResult:
        if not self.provider:
            return ModelResult([], error='not_configured')
        system = self.memory_extraction_system_prompt()
        user = f"用户消息：{user_message}\n角色回复：{assistant_reply}"
        if memory_context:
            user += '\n当前角色与可变更的记忆快照：\n' + json.dumps(memory_context, ensure_ascii=False)
        try:
            text = await self.chat_complete([
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ], timeout_ms=RELATIONSHIP_STAGE_TIMEOUT_MS, require_complete=True)
            return ModelResult(self._parse_memory_json(text))
        except Exception as exc:
            logger.warning("memory extraction failed: %s", exc)
            return ModelResult([], error=type(exc).__name__)

    async def score_character_state_result(
        self,
        character: CharacterCard,
        previous_state: dict[str, Any],
        recent_messages: list[dict[str, str]],
        user_message: str,
        assistant_reply: str,
        recalled_memories: list[MemoryItem],
    ) -> ModelResult:
        if not self.provider:
            return ModelResult(None, error='not_configured')
        recent = "\n".join(f"{item['role']}: {item['content']}" for item in recent_messages[-8:])
        memories = "\n".join(
            f"- {item.memory_scope}/{item.memory_type}: {item.content}"
            for item in recalled_memories[:6]
        ) or "无"
        user = (
            f"角色：{character.name} / {character.archetype}\n"
            f"角色约束：{json.dumps(character_constraints(character), ensure_ascii=False)}\n"
            f"旧状态：{json.dumps(previous_state, ensure_ascii=False)}\n"
            f"最近对话：\n{recent}\n"
            f"本轮用户消息：{user_message}\n"
            f"本轮角色回复：{assistant_reply}\n"
            f"本轮召回记忆：\n{memories}"
        )
        try:
            text = await self.chat_complete([
                {"role": "system", "content": self.character_state_system_prompt()},
                {"role": "user", "content": user},
            ], timeout_ms=RELATIONSHIP_STAGE_TIMEOUT_MS, require_complete=True)
            state = self._parse_state_json(text)
            if state is None:
                raise AnalysisFormatError('Invalid state fields')
            return ModelResult(state)
        except Exception as exc:
            logger.warning("character state scoring failed: %s", exc)
            return ModelResult(None, error=type(exc).__name__)

    async def extract_relationship_events_result(
        self,
        character: CharacterCard,
        previous_bond: dict[str, Any],
        current_state: dict[str, Any],
        recent_messages: list[dict[str, str]],
        user_message: str,
        assistant_reply: str,
        recalled_memories: list[MemoryItem],
    ) -> ModelResult:
        if not self.provider:
            return ModelResult(None, error='not_configured')
        recent = "\n".join(f"{item['role']}: {item['content']}" for item in recent_messages[-8:])
        memories = "\n".join(
            f"- {item.memory_scope}/{item.memory_type}: {item.content}"
            for item in recalled_memories[:6]
        ) or "无"
        user = (
            f"角色：{character.name} / {character.archetype}\n"
            f"角色约束：{json.dumps(character_constraints(character), ensure_ascii=False)}\n"
            f"旧长期关系档案：{json.dumps(bond_analysis_context(previous_bond), ensure_ascii=False)}\n"
            f"当前短期状态：{json.dumps(current_state, ensure_ascii=False)}\n"
            f"最近对话：\n{recent}\n"
            f"修复核对依据：{json.dumps(repair_context(previous_bond, recent_messages), ensure_ascii=False)}\n"
            f"本轮用户消息：{user_message}\n"
            f"本轮角色回复：{assistant_reply}\n"
            f"本轮召回记忆：\n{memories}"
        )
        try:
            text = await self.chat_complete([
                {"role": "system", "content": RELATIONSHIP_EVENT_PROMPT},
                {"role": "user", "content": user},
            ],
                timeout_ms=BOND_STAGE_TIMEOUT_MS,
                response_format={"type": "json_object"},
                temperature=0.2,
                require_complete=True,
            )
            return ModelResult(self._parse_relationship_events_json(text))
        except Exception as exc:
            logger.warning("relationship event extraction failed: %s", exc)
            return ModelResult([], error=type(exc).__name__)

    async def score_character_bond(
        self,
        character: CharacterCard,
        previous_bond: dict[str, Any],
        current_state: dict[str, Any],
        recent_messages: list[dict[str, str]],
        user_message: str,
        assistant_reply: str,
        recalled_memories: list[MemoryItem],
    ) -> list[dict[str, Any]]:
        return await self.extract_relationship_events(
            character,
            previous_bond,
            current_state,
            recent_messages,
            user_message,
            assistant_reply,
            recalled_memories,
        )

    async def analyze_turn_result(
        self,
        character: CharacterCard,
        previous_state: dict[str, Any],
        previous_bond: dict[str, Any],
        recent_messages: list[dict[str, str]],
        user_message: str,
        assistant_reply: str,
        recalled_memories: list[MemoryItem],
    ) -> ModelResult:
        if not self.provider:
            return ModelResult({"state": None, "bond": None, "memories": []}, error='not_configured')
        recent = "\n".join(f"{item['role']}: {item['content']}" for item in recent_messages[-8:])
        memories = "\n".join(
            f"- {item.memory_scope}/{item.memory_type}: {item.content}"
            for item in recalled_memories[:6]
        ) or "无"
        user = (
            f"角色：{character.name} / {character.archetype}\n"
            f"旧短期状态：{json.dumps(previous_state, ensure_ascii=False)}\n"
            f"角色约束：{json.dumps(character_constraints(character), ensure_ascii=False)}\n"
            f"旧长期关系档案：{json.dumps(bond_analysis_context(previous_bond), ensure_ascii=False)}\n"
            f"最近对话：\n{recent}\n"
            f"本轮用户消息：{user_message}\n"
            f"本轮角色回复：{assistant_reply}\n"
            f"本轮召回记忆：\n{memories}"
        )
        try:
            text = await self.chat_complete([
                {"role": "system", "content": self.turn_analysis_system_prompt()},
                {"role": "user", "content": user},
            ], require_complete=True)

            result = self._parse_turn_analysis_json(text)
            if result['state'] is None:
                raise AnalysisFormatError('Invalid state fields')
            return ModelResult(result)
        except Exception as exc:
            logger.warning("turn analysis failed: %s", exc)
            return ModelResult({"state": None, "bond": None, "memories": []}, error=type(exc).__name__)
