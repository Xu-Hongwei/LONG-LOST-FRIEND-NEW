from __future__ import annotations

from .features.characters.draft import GenerateCharacterDraft
from .llm_parts.results import ModelResult, value_adapter
from .llm_parts.analysis import LlmAnalysisMixin
from .llm_parts.chat import LlmChatMixin
from .llm_parts.embeddings import LlmEmbeddingMixin
from .llm_parts.mock import LlmMockMixin
from .llm_parts.parsing import LlmParsingMixin
from .llm_parts.prompts import LlmPromptMixin
from .llm_parts.providers import LlmProviderMixin


class LlmClient(
    LlmProviderMixin,
    LlmPromptMixin,
    LlmChatMixin,
    LlmAnalysisMixin,
    LlmEmbeddingMixin,
    LlmMockMixin,
    LlmParsingMixin,
):
    def __init__(self) -> None:
        self.provider = self._select_provider()
        self.embedding_provider = self._select_embedding_provider()

    @value_adapter
    async def generate_character_draft(self, *args, **kwargs):
        return (await self.generate_character_draft_result(*args, **kwargs)).value

    async def generate_character_draft_result(
        self, prompt: str, template: dict | None = None,
        setting_type: str = "modern_daily", setting_notes: str = "", draft_mode: str = "complete",
    ) -> ModelResult:
        return await GenerateCharacterDraft(self).execute(prompt, template, setting_type, setting_notes, draft_mode)
