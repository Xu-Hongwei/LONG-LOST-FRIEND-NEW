"""Read contracts for core APIs; preserve historical cards and export payloads.

Use exclude_unset on routes. Character extensions and historical JSON snapshots
are intentionally open; fixed envelopes reject unannounced schema drift.
"""
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .schemas import CharacterCard, MemoryItem


class ReadResponse(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class HealthResponse(ReadResponse):
    ok: bool
    instance_id: str
    llm_configured: bool
    llm_provider: str | None
    embedding_configured: bool
    embedding_provider: str | None


class DeletedResponse(ReadResponse):
    deleted: bool


class CharacterResponse(CharacterCard):
    # Historical list entries may predate required write fields. Preserve their
    # omissions instead of silently changing the stored card on read.
    model_config = ConfigDict(extra='allow', strict=True)
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)
    archetype: str = ''
    tagline: str = ''
    bio: str = ''
    speech_style: str = ''
    opening_line: str = ''
    # Read old settings verbatim; normalization belongs to write operations.
    setting_type: str = 'modern_daily'


class ExportSessionRecord(ReadResponse):
    id: str
    visitor_id: str
    character_id: str
    created_at: str
    updated_at: str
    frozen: int
    manual_note: str
    recent_summary: str
    character_state_json: str
    last_prompt_slots: str
    postprocess_diagnostics_json: str
    postprocess_last_message_id: str


class ExportMessage(ReadResponse):
    id: str
    role: str
    content: str
    created_at: str


class ExportMemoryPane(ReadResponse):
    session_id: str
    memories: list[MemoryItem]
    summary: str
    frozen: bool
    manual_note: str
    last_recall: list[MemoryItem]
    prompt_slots: list[dict[str, JsonValue]]
    diagnostics: JsonValue


class SessionExportResponse(ReadResponse):
    exported_at: str
    session: ExportSessionRecord
    character: CharacterResponse
    character_state: dict[str, JsonValue]
    character_bond: dict[str, JsonValue]
    messages: list[ExportMessage]
    memory_pane: ExportMemoryPane
    prompt_slots: list[dict[str, JsonValue]]
