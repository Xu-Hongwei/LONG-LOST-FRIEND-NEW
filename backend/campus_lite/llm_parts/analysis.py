from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from .results import ModelResult, value_adapter
from .parsing import AnalysisFormatError, analysis_json
from .memory_targets import missing_targets, bind_targets
from .relationship_prompt import RELATIONSHIP_EVENT_PROMPT, bond_analysis_context, repair_context

from ..schemas import CharacterCard, MemoryItem
from ..persona_policy import character_constraints


logger = logging.getLogger(__name__)

RELATIONSHIP_STAGE_TIMEOUT_MS = 12_000
BOND_STAGE_TIMEOUT_MS = 24_000


class LlmAnalysisMixin:
    async def prepare_turn_result(self, character, previous_state, previous_bond,
                                  recent_messages, user_message, recalled_memories, memory_context):
        """Interpret once before answering; a bad section does not erase valid siblings."""
        empty = {'memory': [], 'state': None, 'bond': []}
        if not self.provider:
            return {key: ModelResult(value, error='not_configured') for key, value in empty.items()}
        try:
            text = await self.chat_complete([
                {'role': 'system', 'content': self.turn_analysis_system_prompt()},
                {'role': 'user', 'content': json.dumps(dict(
                    character=character_constraints(character),
                    previous_state=previous_state, previous_bond=bond_analysis_context(previous_bond),
                    repair_context=repair_context(previous_bond, recent_messages),
                    recent_messages=[{'role': m['role'], 'content': m['content']} for m in recent_messages[-12:]],
                    current_user_message=user_message,
                    memory_context={key: value for key, value in memory_context.items() if key != 'character_constraints'},
                ), ensure_ascii=False)},
            ], timeout_ms=24_000, response_format={'type': 'json_object'},
                temperature=0.2, require_complete=True, max_tokens=4096)
            raw = analysis_json(text, dict)
        except Exception as exc:
            logger.warning('turn preparation failed: %s', type(exc).__name__)
            return {key: ModelResult(value, error=type(exc).__name__) for key, value in empty.items()}
        results = {}
        for key, field, parser in (
            ('memory', 'memories', self._parse_memory_json),
            ('state', 'state', self._parse_state_json),
            ('bond', 'bond', self._parse_relationship_events_json),
        ):
            try:
                if field not in raw:
                    raise AnalysisFormatError('Missing turn field')
                encoded = json.dumps(raw[field], ensure_ascii=False)
                value = parser(encoded, memory_context) if key == 'memory' else parser(encoded)
                if value is None:
                    raise AnalysisFormatError('Invalid turn field')
                results[key] = ModelResult(value)
            except Exception as exc:
                results[key] = ModelResult(empty[key], error=type(exc).__name__)
        return results

    async def resolve_memory_targets_result(self, user_message, changes, memory_context) -> ModelResult:
        missing = missing_targets(changes)
        if not missing or not memory_context.get('memories'):
            return ModelResult(changes)
        try:
            text = await self.chat_complete([
                {'role': 'system', 'content': (
                    '为记忆纠正补全缺失的目标 ID。只能依据当前用户原话和给定快照，'
                    '选出同一事实被明确纠正/撤销/恢复，或同一待办被明确共享/撤回共享的唯一记录；不能因为类型相同就选取。'
                    '含糊、多条无法区分、只引用旧话时 target_memory_id=null。'
                    '仅输出 JSON 数组，每项为 {"index": 原变更索引, "target_memory_id": 快照ID或null}。'
                    '不得改写内容、操作、范围或证据；不得新增记忆。')},
                {'role': 'user', 'content': json.dumps(dict(user_message=user_message,
                    changes=[dict(index=i, change=item) for i, item in missing.items()],
                    memory_context=memory_context), ensure_ascii=False)},
            ], timeout_ms=RELATIONSHIP_STAGE_TIMEOUT_MS, require_complete=True, temperature=0)
            return ModelResult(bind_targets(text, changes, memory_context))
        except Exception as exc:
            logger.warning('memory target resolution failed: %s', type(exc).__name__)
            return ModelResult(changes, error=type(exc).__name__)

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
            return ModelResult(self._parse_memory_json(text, memory_context))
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
            f"- {item.memory_scope}/{item.memory_type}/subject={item.subject}: {json.dumps(item.content, ensure_ascii=False)}"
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
            f"- {item.memory_scope}/{item.memory_type}/subject={item.subject}: {json.dumps(item.content, ensure_ascii=False)}"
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
            f"- {item.memory_scope}/{item.memory_type}/subject={item.subject}: {json.dumps(item.content, ensure_ascii=False)}"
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
                {"role": "system", "content": self.turn_analysis_system_prompt(before_reply=False)},
                {"role": "user", "content": user},
            ], require_complete=True)

            result = self._parse_turn_analysis_json(text)
            if result['state'] is None:
                raise AnalysisFormatError('Invalid state fields')
            return ModelResult(result)
        except Exception as exc:
            logger.warning("turn analysis failed: %s", exc)
            return ModelResult({"state": None, "bond": None, "memories": []}, error=type(exc).__name__)
