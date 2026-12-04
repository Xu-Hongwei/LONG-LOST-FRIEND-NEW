from __future__ import annotations

import time

from fastapi import BackgroundTasks, HTTPException

from ...characters import CharacterStore
from ...composer import ContextComposer
from ...llm import LlmClient
from ...schemas import (
    ChatMessage,
    CharacterCard,
    CreateSessionRequest,
    SendMessageRequest,
    SessionResponse,
    StoryPaneResponse,
)
from ...storage import Storage
from ...story import StoryService
from ..relationship.bond import CharacterBondService
from ..relationship.memory import MemoryService
from ..relationship.postprocess import RelationshipPostprocessService
from ..relationship.state import CharacterStateService
from .send import ChatPostprocessRunner, SendMessage
from .send_contracts import ChatResourceNotFound
from .send_http import request_status as request_status_http, send_message as send_message_http


class ChatService:
    def __init__(
        self,
        *,
        storage: Storage,
        characters: CharacterStore,
        memory: MemoryService,
        story: StoryService,
        character_state: CharacterStateService,
        character_bond: CharacterBondService,
        composer: ContextComposer,
        llm: LlmClient,
    ) -> None:
        self.storage = storage
        self.characters = characters
        self.memory = memory
        self.story = story
        self.character_state = character_state
        self.character_bond = character_bond
        self.composer = composer
        self.llm = llm
        self.postprocess = RelationshipPostprocessService(
            storage=storage,
            characters=characters,
            memory=memory,
            character_state=character_state,
            character_bond=character_bond,
            llm=llm,
        )

        self.sender = SendMessage(
            storage=storage, characters=characters, memory=memory,
            character_state=character_state, character_bond=character_bond,
            composer=composer, llm=llm,
        )
        self.postprocess_runner = ChatPostprocessRunner(storage, self.postprocess)

    def create_session(self, payload: CreateSessionRequest) -> SessionResponse:
        visitor_id, _ = self.storage.resolve_visitor(payload.visitor_id)
        card = self._get_character(payload.character_id, visitor_id)
        session_id = self.storage.create_or_get_session(visitor_id, card.id)
        session = self.storage.get_session(session_id)
        if not self.storage.recent_messages(session_id, 1):
            self.storage.add_message(session_id, visitor_id, card.id, "assistant", card.opening_line)
        state = self.character_state.ensure_state(session_id, card)
        bond = self.character_bond.ensure_bond(visitor_id, card.id, card)
        return SessionResponse(
            session_id=session_id,
            visitor_id=visitor_id,
            character_id=card.id,
            character=card,
            character_state=state,
            character_bond=bond,
            messages=[
                ChatMessage(
                    id=item["id"],
                    role=item["role"],
                    content=item["content"],
                    created_at=item["created_at"],
                )
                for item in self.storage.session_messages(session_id, 40)
            ],
            memory_pane=self.memory.build_pane(session_id),
        )

    def request_status(self, owner, session_id, key):
        return request_status_http(self.sender, owner, session_id, key).model_dump(mode='json')

    async def send_message(self, payload: SendMessageRequest, background_tasks: BackgroundTasks):
        return await send_message_http(self.sender, self.postprocess_runner, payload, background_tasks)

    def export_session(self, session_id: str) -> dict[str, object]:
        session = self.storage.get_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        card = self._get_character(session["character_id"], session["visitor_id"])
        pane = self.memory.build_pane(session_id)
        return {
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "session": dict(session),
            "character": card.model_dump(),
            "character_state": self.character_state.get_state(session_id, card),
            "character_bond": self.character_bond.get_bond(session["visitor_id"], card.id, card),
            "messages": self.storage.session_messages(session_id),
            "memory_pane": pane,
            "prompt_slots": pane.get("prompt_slots", []),
        }

    def _get_character(self, character_id: str, visitor_id: str) -> CharacterCard:
        try:
            return self.sender.resolve_character(character_id, visitor_id)
        except ChatResourceNotFound as exc:
            raise HTTPException(404, str(exc)) from exc

    def get_story_pane(self, session_id: str) -> StoryPaneResponse:
        session = self.storage.get_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        return StoryPaneResponse(session_id=session_id, items=self.story.list_items(session_id))

    async def refresh_story_pane(self, session_id: str) -> StoryPaneResponse:
        session = self.storage.get_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        diagnostics = await self.story.refresh(
            self.llm,
            session_id,
            self.storage.session_messages(session_id, 40),
            self.memory.list_memories(session_id),
        )
        return StoryPaneResponse(session_id=session_id, items=self.story.list_items(session_id), diagnostics=diagnostics)

