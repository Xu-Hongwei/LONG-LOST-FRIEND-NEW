from __future__ import annotations

import os
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from .features.novel.concurrency import NovelConflictError

from .api_responses import CharacterResponse, DeletedResponse, HealthResponse
from .characters import CharacterStore
from .composer import ContextComposer
from .features.chat.routes import register_chat_routes
from .features.novel.routes import register_novel_routes
from .features.novel.workspace_routes import register_workspace_routes
from .features.relationship.bond import CharacterBondService
from .features.relationship.memory import MemoryService
from .features.relationship.state import CharacterStateService
from .llm import LlmClient
from .llm_parts.results import model_result
from .novel import NovelService
from .schemas import (
    CharacterDraftGenerateRequest,
    CharacterDraftGenerateResponse,
    CharacterWriteRequest,
    ResolveVisitorRequest,
    VisitorResponse,
)
from .storage import Storage
from .story import StoryService


def create_app(
    storage: Storage | None = None,
    characters: CharacterStore | None = None,
    llm: LlmClient | None = None,
) -> FastAPI:
    app = FastAPI(title="Campus Pulse Lite", version="0.1.0")
    @app.exception_handler(NovelConflictError)
    async def novel_conflict_handler(request, exc):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    instance_id = os.getenv("CAMPUS_RUN_ID") or uuid.uuid4().hex
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    storage = storage or Storage()
    characters = characters or CharacterStore()
    memory = MemoryService(storage)
    story = StoryService(storage)
    character_state = CharacterStateService(storage)
    character_bond = CharacterBondService(storage)
    composer = ContextComposer()
    novel = NovelService(character_state, character_bond, storage)
    llm = llm or LlmClient()

    for card in characters.list_cards():
        storage.upsert_character(card.model_dump(), origin="builtin")

    @app.get("/api/health", response_model=HealthResponse, response_model_exclude_unset=True)
    def health() -> dict[str, object]:
        return {
            "ok": True,
            "instance_id": instance_id,
            "llm_configured": llm.configured(),
            "llm_provider": llm.provider_name(),
            "embedding_configured": llm.embedding_configured(),
            "embedding_provider": llm.embedding_provider_name(),
        }

    @app.post("/api/visitors/resolve", response_model=VisitorResponse)
    def resolve_visitor(payload: ResolveVisitorRequest) -> VisitorResponse:
        visitor_id, created = storage.resolve_visitor(payload.visitor_id)
        return VisitorResponse(visitor_id=visitor_id, created=created)

    @app.get("/api/characters", response_model=list[CharacterResponse], response_model_exclude_unset=True)
    def list_characters(visitor_id: str = "") -> list[dict[str, object]]:
        resolved_visitor_id = visitor_id
        if visitor_id:
            resolved_visitor_id, _ = storage.resolve_visitor(visitor_id)
        return storage.list_character_cards(resolved_visitor_id)

    @app.post("/api/characters/draft", response_model=CharacterDraftGenerateResponse)
    async def generate_character_draft(payload: CharacterDraftGenerateRequest) -> CharacterDraftGenerateResponse:
        storage.resolve_visitor(payload.visitor_id)
        result = await model_result(llm, 'generate_character_draft',
            payload.prompt,
            payload.template,
            payload.setting_type,
            payload.setting_notes,
            payload.draft_mode,
        )
        character = result.value
        diagnostics = result.diagnostics or {
            "source": "remote" if llm.provider and not result.error else "fallback",
            "error": result.error,
        }
        return CharacterDraftGenerateResponse(
            character=character,
            diagnostics=diagnostics,
        )

    @app.post("/api/characters", response_model=CharacterResponse, response_model_exclude_unset=True)
    def create_character(payload: CharacterWriteRequest) -> dict[str, object]:
        visitor_id, _ = storage.resolve_visitor(payload.visitor_id)
        return storage.create_custom_character(visitor_id, payload.model_dump(exclude={"visitor_id"}))

    @app.put("/api/characters/{character_id}", response_model=CharacterResponse, response_model_exclude_unset=True)
    def update_character(character_id: str, payload: CharacterWriteRequest) -> dict[str, object]:
        visitor_id, _ = storage.resolve_visitor(payload.visitor_id)
        updated = storage.update_custom_character(visitor_id, character_id, payload.model_dump(exclude={"visitor_id"}))
        if not updated:
            raise HTTPException(status_code=404, detail="Custom character not found")
        return updated

    @app.delete("/api/characters/{character_id}", response_model=DeletedResponse, response_model_exclude_unset=True)
    def delete_character(character_id: str, visitor_id: str) -> dict[str, bool]:
        resolved_visitor_id, _ = storage.resolve_visitor(visitor_id)
        deleted = storage.delete_custom_character(resolved_visitor_id, character_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Custom character not found")
        return {"deleted": True}

    register_chat_routes(
        app,
        storage=storage,
        characters=characters,
        memory=memory,
        story=story,
        character_state=character_state,
        character_bond=character_bond,
        composer=composer,
        llm=llm,
    )

    register_novel_routes(
        app,
        storage=storage,
        characters=characters,
        memory=memory,
        story=story,
        novel=novel,
        llm=llm,
    )

    register_workspace_routes(app, storage, llm)
    return app
