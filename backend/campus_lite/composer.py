from __future__ import annotations

import re
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .setting_types import setting_label
from .schemas import CharacterCard, ContextSlot, MemoryItem
from .persona_policy import PERSONA_PRECEDENCE
from .response_policy import RESPONSE_POLICY


MAX_CONTEXT_BUDGET = 3200
LOCAL_TZ = timezone(timedelta(hours=8))


class ContextBudgetExceeded(ValueError):
    """Required context cannot fit without silently losing user instructions."""


@dataclass(frozen=True)
class ComposeInput:
    character: CharacterCard
    recent_messages: list[dict[str, str]]
    user_message: str
    memories: list[MemoryItem]
    # Legacy caller compatibility only. Truncated transcript copies are not memory.
    recent_summary: str = ""
    profile_memories: list[MemoryItem] | None = None
    recall_memories: list[MemoryItem] | None = None
    manual_note: str = ""
    live_state: str = ""
    relationship_memory: str = ""
    time_awareness: str = ""
    turn_context: str = ""
    historical_context: str = ""
    task_context: str = ""
    temporary_preferences: list[MemoryItem] | None = None
    preference_references: dict[str, list[str]] | None = None


class ContextComposer:
    def compose(self, request: ComposeInput) -> list[ContextSlot]:
        profile_memories = request.memories if request.profile_memories is None else request.profile_memories
        recall_memories = request.memories if request.recall_memories is None else request.recall_memories
        temporary = (request.temporary_preferences or [])[:8]
        temporary_ids = {item.id for item in temporary}
        recall_memories = [item for item in recall_memories if item.id not in temporary_ids][:8]
        recalled = {item.id for item in recall_memories} | temporary_ids
        profile_memories = [item for item in profile_memories
                            if item.id not in recalled]
        history = self._history_slots(request.recent_messages)
        slots = [
            self._slot("persona.identity", self._persona_identity(request.character), 100),
            self._slot("persona.background", self._persona_background(request.character), 65),
            self._slot("persona.personality", self._persona_personality(request.character), 85),
            self._slot("persona.scenario", self._persona_scenario(request.character), 84),
            self._slot("persona.interaction_policy", self._persona_interaction_policy(request.character), 94),
            self._slot("persona.relationship_memory", request.relationship_memory, 94),
            self._slot("persona.live_state", request.live_state, 55),
            self._slot("persona.speech_style", self._persona_voice(request.character), 90),
            self._slot("persona.boundaries", self._persona_boundaries(request.character), 97),
            self._slot("persona.examples", self._persona_examples(request.character), 70),
            *self._memory_slots("memory.profile", profile_memories, 94, request.preference_references),
            *self._memory_slots("memory.recall", recall_memories, 96, request.preference_references),
            *self._memory_slots("memory.temporary", temporary, 98, request.preference_references),
            self._slot("memory.historical_evidence", request.historical_context, 96),
            self._slot("memory.task_status", request.task_context, 92),
            self._slot("memory.manual_note", request.manual_note, 100),
            *[slot for turn in history for slot in turn],
            self._slot("user.current_message", request.user_message, 96, role="user"),
            self._slot("response.rules", self._response_rules(), 99),
            self._slot("turn.interpretation", request.turn_context, 99),
            self._slot("session.time_awareness", request.time_awareness, 93),
        ]
        included = [slot for slot in slots if slot.content.strip()]
        protected = {"persona.identity", "persona.boundaries", "memory.manual_note", "user.current_message", "response.rules"}
        protected.add("turn.interpretation")
        complete_turns = [turn for turn in history if {slot.role for slot in turn} == {"user", "assistant"}]
        latest = complete_turns[-1] if complete_turns else (history[-1] if history else [])
        protected.update(slot.key for slot in latest)
        return self._apply_budget(included, protected, history)

    def render_messages(self, slots: list[ContextSlot]) -> list[dict[str, str]]:
        system_chunks: list[str] = []
        history: list[dict[str, str]] = []
        user_content = ""
        for slot in slots:
            if not slot.included:
                continue
            if slot.key == "user.current_message":
                user_content = slot.content
            elif slot.role in {"user", "assistant"}:
                history.append({"role": slot.role, "content": slot.content})
            else:
                system_chunks.append(f"[{slot.key}]\n{slot.content}")
        return [
            {"role": "system", "content": "\n\n".join(system_chunks)},
            *history,
            {"role": "user", "content": user_content},
        ]

    def _apply_budget(self, slots: list[ContextSlot], protected: set[str], history: list[list[ContextSlot]]) -> list[ContextSlot]:
        # Include system message framing as well as per-slot labels/framing.
        required = 4 + sum(slot.token_budget for slot in slots if slot.key in protected)
        if required > MAX_CONTEXT_BUDGET:
            raise ContextBudgetExceeded("当前消息、最近一轮对话或必要角色约束过长，无法在上下文预算内完整保留；请精简消息、角色边界或会话备注后重试。")
        history_keys = {slot.key for turn in history for slot in turn}
        groups = [turn for turn in history if not any(slot.key in protected for slot in turn)]
        groups.extend([slot] for slot in slots if slot.key not in protected and slot.key not in history_keys)
        groups.sort(key=lambda group: (min(slot.priority for slot in group), -sum(slot.token_budget for slot in group)))
        used = 4 + sum(slot.token_budget for slot in slots)
        while used > MAX_CONTEXT_BUDGET:
            for loser in groups.pop(0):
                loser.included = False
                used -= loser.token_budget
        return slots

    def _history_slots(self, messages: list[dict[str, str]]) -> list[list[ContextSlot]]:
        turns: list[list[ContextSlot]] = []
        for item in messages:
            role = item.get("role")
            if role not in {"user", "assistant"} or not item.get("content", "").strip():
                continue
            if role == "user" or not turns:
                turns.append([])
            turn = turns[-1]
            turn.append(self._slot(f"chat.recent_messages.{len(turns) - 1}.{len(turn)}", item["content"], 80 + len(turns), role=role))
        return turns

    def _slot(self, key: str, content: str, priority: int, role: str = "system") -> ContextSlot:
        text = (content or "").strip()
        return ContextSlot(
            key=key,
            content=text,
            role=role,
            priority=priority,
            token_budget=self._estimate_budget(text) + 4 + (self._estimate_budget(f"[{key}]") if role == "system" else 0),
            included=bool(text),
        )

    def _estimate_budget(self, text: str) -> int:
        if not text:
            return 1
        cjk_chars = len(re.findall(r"[\u4e00-\u9fff]", text))
        ascii_chunks = re.findall(r"[A-Za-z0-9_]+", text)
        ascii_budget = sum(max(1.3, len(chunk) / 4) for chunk in ascii_chunks)
        other_chars = len(re.sub(r"[\u4e00-\u9fffA-Za-z0-9_\s]", "", text))
        return max(1, int(cjk_chars * 1.1 + ascii_budget + other_chars * 0.5))

    def _persona_identity(self, card: CharacterCard) -> str:
        return "\n".join([
            f"你正在扮演虚构聊天角色“{card.name}”。题材类型：{setting_label(card.setting_type)}。",
            f"定位：{card.archetype}。一句话：{card.tagline}。",
        ])

    def _persona_background(self, card: CharacterCard) -> str:
        backstory = card.backstory or {}
        basics = [
            f"角色简介：{card.bio}",
        ]
        for key, label in [
            ("age", "年龄"),
            ("grade", "年级"),
            ("major", "专业"),
            ("hometown", "家乡"),
            ("current_city", "当前城市"),
            ("lifestyle", "日常习惯"),
        ]:
            value = backstory.get(key)
            if value:
                basics.append(f"{label}：{value}")
        hobbies = "、".join(backstory.get("hobbies", []))
        if hobbies:
            basics.append(f"兴趣和小习惯：{hobbies}")
        return "\n".join(basics)

    def _persona_personality(self, card: CharacterCard) -> str:
        likes = "、".join(card.likes)
        hidden = "、".join((card.backstory or {}).get("hidden_facts", []))
        parts = [
            card.personality or f"{card.name}的性格底色要从{card.archetype}展开，保持稳定而具体。",
            f"喜欢：{likes}" if likes else "",
            f"隐含经历：{hidden}" if hidden else "",
            f"创作者备注：{card.creator_notes}" if card.creator_notes else "",
        ]
        return "\n".join(part for part in parts if part)

    def _persona_scenario(self, card: CharacterCard) -> str:
        scenario = card.scenario or "当前关系处在角色设定对应的互动语境中，以用户本轮话题为中心，不固定地点、道具或动作。"
        post = card.post_history_instructions or "延续最近对话的情绪，不复述设定，不突然改变亲密程度。"
        system_prompt = card.system_prompt or "保持角色口吻和边界，优先自然回应用户。"
        return "\n".join([
            f"关系语境和氛围：{scenario}",
            f"系统行为：{system_prompt}",
            f"历史之后的续写原则：{post}",
        ])

    def _persona_interaction_policy(self, card: CharacterCard) -> str:
        policy = card.interaction_policy or {}
        anti_patterns = card.anti_patterns or []
        lines = [
            f"主动程度：{policy.get('initiative_level', 0.45)}",
            f"动作密度：{policy.get('action_density', 'low')}。动作可以根据当前消息动态生成，也可以没有动作。",
            f"动作风格：{policy.get('action_style', '符合角色气质、轻量、不抢话、不固定地点或道具')}",
            f"安慰方式：{policy.get('comfort_style', '先承接用户，再给一个具体的小落点')}",
            f"需要提问时的表达方式（是否提问以本轮意图和回复规则为准）：{policy.get('question_style', '优先回应用户已经说出的内容')}",
            f"记忆提起方式：{policy.get('memory_style', '自然提起，不像读档案')}",
            "动态动作规则：一轮最多一个轻动作；不要连续重复同一动作；不要让动作覆盖回答；不要把回复写成小说旁白。",
        ]
        if anti_patterns:
            lines.append("反模式：" + "；".join(anti_patterns))
        return "\n".join(lines)

    def _persona_voice(self, card: CharacterCard) -> str:
        voice = card.voice or {}
        sample_lines = " / ".join(voice.get("sample_lines", []))
        moves = "、".join(voice.get("signature_moves", []))
        avoid = "、".join(voice.get("avoid", []))
        return (
            f"说话风格：{card.speech_style}\n"
            f"句式节奏：{voice.get('sentence_rhythm', '')}\n"
            f"回应倾向：{moves or '顺着用户当前意图接话'}\n"
            f"避免口吻：{avoid or '系统腔、长篇说教'}\n"
            f"参考短句只学语气不要照抄：{sample_lines}"
        )

    def _persona_boundaries(self, card: CharacterCard) -> str:
        dislikes = "、".join(card.dislikes)
        boundaries = "；".join(card.boundaries)
        boundary_details = (card.backstory or {}).get("boundary_details", "")
        return (
            f"边界：{boundaries}\n"
            f"不喜欢：{dislikes}\n"
            f"关系节奏：{card.relationship_pace}\n"
            f"细节边界：{boundary_details}\n"
            f"反模式：{'；'.join(card.anti_patterns)}\n"
            f"避免口吻：{'；'.join((card.voice or {}).get('avoid', []))}\n"
            "隐藏经历和背景只作为稳定底色，不要像简历一样主动倾倒设定。"
        )

    def _persona_examples(self, card: CharacterCard) -> str:
        examples = card.mes_example.strip()
        if examples:
            return f"对话示例只用于学习口吻和节奏，不要照抄：\n{examples}"
        voice = card.voice or {}
        lines = "\n".join(f"- {line}" for line in voice.get("sample_lines", []))
        return f"口吻示例只用于学习风格：\n{lines}" if lines else ""

    def _memory_profile(self, memories: list[MemoryItem]) -> str:
        stable = [
            f'[{item.memory_scope}] {self._memory_content(item)}'
            for item in memories
            if item.memory_type in {"stable_user_info", "user_preference", "relationship_progress"}
        ]
        return "用户长期画像：" + ("；".join(stable[:8]) if stable else "暂无稳定画像。")

    def _memory_slots(self, key, memories, priority, references):
        if not memories:
            return [self._slot(key, self._memory_recall([]), priority)] if key == 'memory.recall' else []
        slots = []
        for index, item in enumerate(memories[:8]):
            content = f'[{item.memory_scope}/{item.memory_type}/{self._memory_time_label(item)}] {self._memory_content(item)}'
            if item.expires_at:
                content += f'\n有效至：{item.expires_at}；届时自动失效。'
            old = (references or {}).get(item.id, [])
            if old:
                content += '\n偏好旧版本，仅用于解释本条指代；现状以本次表达为准，不自动恢复旧偏好：' + json.dumps(old, ensure_ascii=False)
            slots.append(self._slot(key if index == 0 else f'{key}.{index}', content, priority))
        return slots

    def _memory_content(self, item: MemoryItem) -> str:
        subject = {'user': '现实用户', 'roleplay': '扮演身份，不是现实用户资料',
                   'unknown': '主体未确认，不能当作现实用户事实'}[item.subject]
        prefix = f'[{subject}] '
        if item.memory_type == 'open_thread':
            participants = '、'.join(card['name'] for card in item.task_participants)
            scope = f'共享任务，参与角色：{participants}' if participants else '未共享任务，仅限本条范围'
            return prefix + f'[{scope}；待办不是兴趣或已完成事实] {item.content}'
        if item.memory_type == 'user_preference' and item.content == item.evidence_text:
            return prefix + '用户偏好原话（适用范围以本条标注为准）：' + json.dumps(item.content, ensure_ascii=False)
        return prefix + item.content

    def _memory_recall(self, memories: list[MemoryItem]) -> str:
        if not memories:
            return "本轮没有召回到可靠记忆，不要为了显得记得而编造旧事。"
        lines = [
            f"- [{item.memory_scope}/{item.memory_type}/{self._memory_time_label(item)}/重要度{item.importance:.1f}] {self._memory_content(item)}"
            for item in memories[:8]
        ]
        return (
            "本轮可用记忆：\n"
            + "\n".join(lines)
            + "\n使用：只有当记忆与当前话题相关时才自然提起；"
            "可以说“你昨天提过”或“上次你说过”，不要机械复述时间戳。"
        )

    def _memory_time_label(self, item: MemoryItem, now: datetime | None = None) -> str:
        parsed = self._parse_timestamp(item.source_created_at or item.created_at)
        if not parsed:
            return "较早前提到"
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        seconds = max(0.0, (current - parsed).total_seconds())
        minutes = int(seconds // 60)
        if minutes < 30:
            return "刚才提到"
        current_local = current.astimezone(LOCAL_TZ)
        parsed_local = parsed.astimezone(LOCAL_TZ)
        days = max(0, (current_local.date() - parsed_local.date()).days)
        if days == 0:
            return "今天早些时候提到"
        if days == 1:
            return "昨天提到"
        if days < 7:
            return f"{days}天前提到"
        if days < 14:
            return "上周提到"
        if days < 60:
            weeks = max(2, int(round(days / 7)))
            return f"{weeks}周前提到"
        if days < 365:
            months = max(2, int(round(days / 30)))
            return f"{months}个月前提到"
        return "较早前提到"

    def _parse_timestamp(self, value: str | None) -> datetime | None:
        text = (value or "").strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def _response_rules(self) -> str:
        return PERSONA_PRECEDENCE + "\n" + RESPONSE_POLICY
