"""Framework-independent results at the chat send/after-commit boundary."""
from dataclasses import dataclass
from typing import Any

from ...schemas import ChatRequestStatus, ChatResponse, MemoryItem


class EmptyMessage(ValueError):
    pass


class ChatResourceNotFound(LookupError):
    pass


@dataclass(frozen=True)
class ChatPostprocessTask:
    request_key: str
    visitor_id: str
    session_id: str
    user_message_id: str
    assistant_message_id: str
    card_id: str
    user_text: str
    reply: str
    recalled: list[MemoryItem]
    recent: list[dict[str, Any]]
    previous_state: dict[str, Any]
    previous_bond: dict[str, Any]


@dataclass(frozen=True)
class SendOutcome:
    response: ChatResponse | ChatRequestStatus
    postprocess: ChatPostprocessTask | None = None
