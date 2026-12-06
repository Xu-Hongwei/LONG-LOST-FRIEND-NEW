from __future__ import annotations

import asyncio
import logging
import time
from weakref import WeakValueDictionary

from ...characters import CharacterStore
from ...llm import LlmClient
from ...llm_parts.results import model_result
from ...llm_parts.memory_targets import missing_targets
from ...schemas import CharacterCard
from ...storage import Storage
from .bond import CharacterBondService
from .memory import MemoryService
from .state import CharacterStateService
from .turn import PreparedTurn


logger = logging.getLogger(__name__)


def utc_timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


class RelationshipPostprocessService:
    def __init__(
        self,
        *,
        storage: Storage,
        characters: CharacterStore,
        memory: MemoryService,
        character_state: CharacterStateService,
        character_bond: CharacterBondService,
        llm: LlmClient,
    ) -> None:
        self.storage = storage
        self.characters = characters
        self.memory = memory
        self.character_state = character_state
        self.character_bond = character_bond
        self.llm = llm
        self._session_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def run(
        self,
        visitor_id: str,
        session_id: str,
        user_message_id: str,
        card_id: str,
        user_text: str,
        reply: str,
        recalled: list,
        recent: list[dict[str, str]],
        prepared_turn: PreparedTurn | None = None,
    ) -> None:
        if prepared_turn and (prepared_turn.session_id != session_id or
                              prepared_turn.source_id != user_message_id or prepared_turn.user_text != user_text):
            raise ValueError('Prepared turn source mismatch')
        # The desktop server has one worker. Keep each session's reductions in
        # order and read their inputs after the preceding turn has committed.
        lock = self._session_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            session = self.storage.get_session(session_id)
            order = self.storage.postprocess_message_order(session_id, user_message_id)
            if not session or not order:
                return
            if order <= self.storage.postprocess_message_order(session_id, session["postprocess_last_message_id"]):
                return
            await self._run_turn(visitor_id, session_id, user_message_id, card_id, user_text, reply,
                                 recalled, recent, prepared_turn)
            self.storage.finish_postprocess_turn(session_id, user_message_id)

    async def _run_turn(
        self, visitor_id: str, session_id: str, user_message_id: str, card_id: str,
        user_text: str, reply: str, recalled: list, recent: list[dict[str, str]],
        prepared_turn: PreparedTurn | None = None,
    ) -> None:
        started = time.perf_counter()
        diagnostics = {
            "status": "running",
            "user_message_id": user_message_id,
            "started_at": utc_timestamp(),
            "analysis_source": "prepared_turn" if prepared_turn else "legacy_postprocess",
            "stages": {
                "memory": {"status": "queued"},
                "state": {"status": "queued"},
                "bond": {"status": "queued"},
            },
        }

        def set_stage(stage: str, payload: dict[str, object]) -> None:
            stages = diagnostics.setdefault("stages", {})
            stage_payload = dict(stages.get(stage, {})) if isinstance(stages, dict) else {}
            stage_payload.update(payload)
            diagnostics["stages"][stage] = stage_payload
            self.storage.set_postprocess_diagnostics(session_id, diagnostics)

        self.storage.set_postprocess_diagnostics(session_id, diagnostics)
        try:
            if not self.llm.provider:
                diagnostics.update({
                    "status": "skipped",
                    "finished_at": utc_timestamp(),
                    "duration_ms": elapsed_ms(started),
                    "reason": "llm_not_configured",
                    "stages": {
                        "memory": {"status": "skipped", "reason": "llm_not_configured"},
                        "state": {"status": "skipped", "reason": "llm_not_configured"},
                        "bond": {"status": "skipped", "reason": "llm_not_configured"},
                    },
                })
                self.storage.set_postprocess_diagnostics(session_id, diagnostics)
                return

            card = self._get_character(card_id, visitor_id)
            previous_state = self.character_state.get_state(session_id, card)
            previous_bond = self.character_bond.get_bond(visitor_id, card_id, card)
            session = self.storage.get_session(session_id)
            frozen = bool(session["frozen"]) if session else False
            extracted = []
            memory_records = []
            embedded_count = 0
            summary_updated = False

            memory_started = time.perf_counter()
            if frozen:
                set_stage("memory", {"status": "skipped", "reason": "session_frozen", "finished_at": utc_timestamp()})
            else:
                set_stage("memory", {"status": "running", "started_at": utc_timestamp()})
                memory_context = (prepared_turn.memory_context if prepared_turn else
                                  self.memory.extraction_context(session_id, user_text, card))
                memory_result = (prepared_turn.memory if prepared_turn else
                                 await model_result(self.llm, 'extract_memories', user_text, reply, memory_context))
                extracted, memory_error = memory_result.value, memory_result.error
                recovery = {'attempted': False, 'resolved_count': 0}
                missing = missing_targets(extracted) if not memory_error else {}
                resolver = getattr(self.llm, 'resolve_memory_targets_result', None)
                if missing and memory_context.get('memories') and resolver:
                    # One request for missing IDs only, before any mutations. Original revisions
                    # remain authoritative; never refresh a stale target or replay accepted work.
                    recovery['attempted'] = True
                    recovered = await resolver(user_text, extracted, memory_context)
                    if recovered.error:
                        recovery['error_type'] = recovered.error
                    else:
                        extracted = recovered.value
                        recovery['resolved_count'] = len(missing) - len(missing_targets(extracted))
                session = self.storage.get_session(session_id)
                frozen = bool(session["frozen"]) if session else True
                if frozen:
                    set_stage("memory", {"status": "skipped", "reason": "session_frozen", "finished_at": utc_timestamp()})
                elif memory_error:
                    set_stage(
                        "memory",
                        {
                            "status": "failed",
                            "finished_at": utc_timestamp(),
                            "duration_ms": elapsed_ms(memory_started),
                            "error_type": memory_error,
                        },
                    )
                    logger.warning("memory extraction failed for session %s: %s", session_id, memory_error)
                else:
                    applied = self.memory.apply_extracted(visitor_id, session_id, card.id, user_message_id, extracted, memory_context)
                    harmless = {'duplicate_add', 'duplicate_snapshot_add', 'non_reusable_preference', 'other_character_preference', 'unchanged_task_participants'}
                    unresolved = [reason for reason in applied.rejected if reason not in harmless]
                    memory_records = applied.records
                    if memory_records:
                        vectors = await self.llm.embed_texts([content for _, content in memory_records])
                        self.memory.store_embeddings(memory_records, vectors, self.llm.embedding_provider_name() if vectors else None)
                        embedded_count = len(vectors)
                    session = self.storage.get_session(session_id)
                    frozen = bool(session["frozen"]) if session else True
                    set_stage(
                        "memory",
                        {
                            "status": ('partial' if applied.changed_count else 'failed') if unresolved else 'succeeded',
                            "finished_at": utc_timestamp(),
                            "duration_ms": elapsed_ms(memory_started),
                            "extracted_count": len(extracted),
                            "stored_count": len(memory_records),
                            "changed_count": applied.changed_count,
                            "rejected_count": len(applied.rejected),
                            "rejected_reasons": applied.rejected,
                            "unresolved_count": len(unresolved),
                            "target_recovery": recovery,
                            "embedded_count": embedded_count,
                            "summary_updated": summary_updated,
                        },
                    )

            state_started = time.perf_counter()
            set_stage("state", {"status": "running", "started_at": utc_timestamp()})
            state_result = (prepared_turn.state if prepared_turn else
                            await model_result(self.llm, 'score_character_state', card, previous_state, recent, user_text, reply, recalled))
            scored_state, state_error = state_result.value, state_result.error
            if state_error:
                set_stage(
                    "state",
                    {
                        "status": "failed",
                        "finished_at": utc_timestamp(),
                        "duration_ms": elapsed_ms(state_started),
                        "error_type": state_error,
                    },
                )
                logger.warning("state analysis failed for session %s: %s", session_id, state_error)
            else:
                source = self.storage.user_message_source(message_id=user_message_id, visitor_id=visitor_id,
                                                          character_id=card.id, session_id=session_id)
                self.character_state.update_from_score(session_id, previous_state, scored_state, card,
                                                       observed_at=source['created_at'] if source else '')
                set_stage(
                    "state",
                    {
                        "status": "succeeded",
                        "finished_at": utc_timestamp(),
                        "duration_ms": elapsed_ms(state_started),
                        "updated": bool(scored_state),
                    },
                )

            bond_started = time.perf_counter()
            set_stage("bond", {"status": "running", "started_at": utc_timestamp()})
            bond_result = prepared_turn.bond if prepared_turn else await model_result(self.llm, 'extract_relationship_events',
                card,
                previous_bond,
                previous_state,
                recent,
                user_text,
                reply,
                recalled,
            )
            extracted_events, bond_error = bond_result.value, bond_result.error
            if bond_error:
                set_stage(
                    "bond",
                    {
                        "status": "failed",
                        "finished_at": utc_timestamp(),
                        "duration_ms": elapsed_ms(bond_started),
                        "error_type": bond_error,
                    },
                )
                logger.warning("bond analysis failed for session %s: %s", session_id, bond_error)
            else:
                _, bond_diagnostics = self.character_bond.update_from_events(
                    visitor_id=visitor_id,
                    session_id=session_id,
                    source_message_ids=[user_message_id],
                    character=card,
                    previous=previous_bond,
                    extracted=extracted_events,
                    evidence_context=self.character_bond._evidence_context(recent, user_text, reply),
                )
                set_stage(
                    "bond",
                    {
                        "status": "succeeded",
                        "finished_at": utc_timestamp(),
                        "duration_ms": elapsed_ms(bond_started),
                        "updated": bool(bond_diagnostics["accepted_events_count"]),
                        **bond_diagnostics,
                    },
                )

            stage_statuses = [
                str(stage.get("status"))
                for stage in diagnostics.get("stages", {}).values()
                if isinstance(stage, dict)
            ]
            failed_count = sum(status == "failed" for status in stage_statuses)
            partial_count = sum(status == "partial" for status in stage_statuses)
            completed_count = sum(status in {"succeeded", "skipped"} for status in stage_statuses)
            overall_status = "succeeded"
            if partial_count or (failed_count and completed_count):
                overall_status = "partial"
            elif failed_count:
                overall_status = "failed"
            diagnostics.update({
                "status": overall_status,
                "finished_at": utc_timestamp(),
                "duration_ms": elapsed_ms(started),
                "extracted_count": len(extracted),
                "stored_count": len(memory_records),
                "changed_count": diagnostics.get('stages', {}).get('memory', {}).get('changed_count', 0),
                "rejected_count": diagnostics.get('stages', {}).get('memory', {}).get('rejected_count', 0),
                "embedded_count": embedded_count,
                "summary_updated": summary_updated,
                "frozen": frozen,
            })
            self.storage.set_postprocess_diagnostics(session_id, diagnostics)
        except Exception as exc:
            diagnostics.update({
                "status": "failed",
                "finished_at": utc_timestamp(),
                "duration_ms": elapsed_ms(started),
                "error_type": type(exc).__name__,
                "error_message": str(exc)[:400],
            })
            self.storage.set_postprocess_diagnostics(session_id, diagnostics)
            logger.exception("post-turn analysis failed for session %s: %s", session_id, exc)

    def _get_character(self, character_id: str, visitor_id: str) -> CharacterCard:
        card = self.storage.get_character_card(character_id, visitor_id)
        if card:
            return CharacterCard.model_validate(card)
        return self.characters.get(character_id)
