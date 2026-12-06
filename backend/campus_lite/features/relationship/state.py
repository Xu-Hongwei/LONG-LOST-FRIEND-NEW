from __future__ import annotations

import json
from typing import Any

from ...schemas import CharacterCard, MemoryItem
from ...storage import Storage
from . import state_policy


class CharacterStateService:
    """Session persistence; state interpretation lives in the pure policy module."""

    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    default_state = staticmethod(state_policy.default_state)
    normalize_state = staticmethod(state_policy.normalize_state)
    apply_model_score = staticmethod(state_policy.apply_model_score)
    state_to_prompt = staticmethod(state_policy.state_to_prompt)

    def _read_state(self, session_id: str) -> Any:
        session = self.storage.get_session(session_id)
        try:
            return json.loads(session['character_state_json'] or '{}') if session else {}
        except (TypeError, json.JSONDecodeError):
            return {}

    def get_state(self, session_id: str, character: CharacterCard | None = None) -> dict[str, Any]:
        return self.normalize_state(self._read_state(session_id), character)

    def ensure_state(self, session_id: str, character: CharacterCard | None = None) -> dict[str, Any]:
        raw = self._read_state(session_id)
        state = self.normalize_state(raw, character)
        if not isinstance(raw, dict) or not raw or raw.get('evidence') == '暂无状态评分证据。':
            self.storage.set_character_state(session_id, state)
        return state

    async def update_after_turn(
        self,
        llm: Any,
        session_id: str,
        character: CharacterCard,
        recent_messages: list[dict[str, str]],
        user_message: str,
        assistant_reply: str,
        recalled_memories: list[MemoryItem],
    ) -> dict[str, Any]:
        previous = self.get_state(session_id, character)
        scored = await llm.score_character_state(
            character,
            previous,
            recent_messages,
            user_message,
            assistant_reply,
            recalled_memories,
        )
        return self.update_from_score(session_id, previous, scored, character)

    def update_from_score(
        self,
        session_id: str,
        previous: dict[str, Any],
        scored: dict[str, Any] | None,
        character: CharacterCard | None = None,
        *, observed_at: str | None = None,
    ) -> dict[str, Any]:
        if not scored:
            return self.normalize_state(previous, character)
        next_state = self.apply_model_score(previous, scored, character, observed_at=observed_at)
        self.storage.set_character_state(session_id, next_state)
        return next_state
