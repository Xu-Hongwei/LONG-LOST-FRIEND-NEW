from __future__ import annotations

from contextlib import asynccontextmanager
from fastapi import BackgroundTasks, FastAPI
from fastapi.responses import JSONResponse

from ...api_responses import SessionExportResponse
from ...characters import CharacterStore
from ...composer import ContextComposer
from ...llm import LlmClient
from ...schemas import (
    ChatResponse,
    ChatRequestStatus,
    CreateSessionRequest,
    MemoryItemPatchRequest,
    MemoryHistoryEntry,
    MemoryPaneResponse,
    MemoryPatchRequest,
    SendMessageRequest,
    SessionResponse,
    StoryPaneResponse,
)
from ...storage import Storage
from ...story import StoryService
from ..relationship.bond import CharacterBondService
from ..relationship.memory import MemoryService
from ..relationship.state import CharacterStateService
from ..relationship.service import RelationshipService
from .service import ChatService


def register_chat_routes(
    app: FastAPI,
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
    service = ChatService(
        storage=storage,
        characters=characters,
        memory=memory,
        story=story,
        character_state=character_state,
        character_bond=character_bond,
        composer=composer,
        llm=llm,
    )
    relationship = RelationshipService(storage=storage, memory=memory, llm=llm)
    app.state.chat_service = service

    @app.post("/api/sessions", response_model=SessionResponse)
    def create_session(payload: CreateSessionRequest) -> SessionResponse:
        return service.create_session(payload)

    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous_lifespan(application):
            storage.interrupt_chat_requests()
            yield

    app.router.lifespan_context = lifespan

    @app.get('/api/sessions/{session_id}/requests/{request_key}', response_model=ChatRequestStatus)
    def request_status(session_id: str, request_key: str, visitor_id: str):
        return service.request_status(visitor_id, session_id, request_key)

    @app.post("/api/chat/send", response_model=ChatResponse | ChatRequestStatus)
    async def send_message(payload: SendMessageRequest, background_tasks: BackgroundTasks) -> ChatResponse | JSONResponse:
        result = await service.send_message(payload, background_tasks)
        if isinstance(result, ChatRequestStatus):
            return JSONResponse(status_code=202 if result.status == 'processing' else 200, content=result.model_dump(mode='json'))
        return result

    @app.get("/api/sessions/{session_id}/memory", response_model=MemoryPaneResponse)
    def get_memory(session_id: str) -> MemoryPaneResponse:
        return relationship.get_memory(session_id)

    @app.get("/api/sessions/{session_id}/memory/wait", response_model=MemoryPaneResponse)
    async def wait_memory(session_id: str, user_message_id: str = "", timeout_seconds: float = 45.0) -> MemoryPaneResponse:
        return await relationship.wait_memory(session_id, user_message_id, timeout_seconds)

    @app.get("/api/sessions/{session_id}/export", response_model=SessionExportResponse, response_model_exclude_unset=True)
    def export_session(session_id: str) -> dict[str, object]:
        return service.export_session(session_id)

    @app.get("/api/sessions/{session_id}/story", response_model=StoryPaneResponse)
    def get_story_pane(session_id: str) -> StoryPaneResponse:
        return service.get_story_pane(session_id)

    @app.post("/api/sessions/{session_id}/story/refresh", response_model=StoryPaneResponse)
    async def refresh_story_pane(session_id: str) -> StoryPaneResponse:
        return await service.refresh_story_pane(session_id)

    @app.patch("/api/sessions/{session_id}/memory", response_model=MemoryPaneResponse)
    def patch_memory(session_id: str, payload: MemoryPatchRequest) -> MemoryPaneResponse:
        return relationship.patch_memory(session_id, payload)

    @app.patch("/api/sessions/{session_id}/memory/items/{memory_id}", response_model=MemoryPaneResponse)
    async def patch_memory_item(session_id: str, memory_id: str, payload: MemoryItemPatchRequest) -> MemoryPaneResponse:
        return await relationship.patch_memory_item(session_id, memory_id, payload)

    @app.delete("/api/sessions/{session_id}/memory/items/{memory_id}", response_model=MemoryPaneResponse)
    def delete_memory_item(session_id: str, memory_id: str) -> MemoryPaneResponse:
        return relationship.delete_memory_item(session_id, memory_id)

    @app.get('/api/sessions/{session_id}/memory/items/{memory_id}/history', response_model=list[MemoryHistoryEntry])
    def get_memory_history(session_id: str, memory_id: str):
        return relationship.get_memory_history(session_id, memory_id)
