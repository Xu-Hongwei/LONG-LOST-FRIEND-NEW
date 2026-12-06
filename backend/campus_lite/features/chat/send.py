"""One send implementation, independent of HTTP and background registration."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import logging
import time
import uuid

from ...characters import CharacterStore
from ...composer import ComposeInput, ContextComposer, ContextBudgetExceeded, MAX_CONTEXT_BUDGET
from ...llm import LlmClient
from ...llm_parts.results import model_result
from ...schemas import ChatMessage, ChatRequestStatus, ChatResponse, CharacterCard, SendMessageRequest
from ...storage import Storage
from ..relationship.bond import CharacterBondService
from ..relationship.memory import MemoryService
from ..relationship.postprocess import RelationshipPostprocessService
from ..relationship.state import CharacterStateService
from ..relationship.turn import PreparedTurn
from .send_contracts import ChatPostprocessTask, ChatResourceNotFound, EmptyMessage, SendOutcome
from .time_awareness import build_time_awareness

logger = logging.getLogger(__name__)


def utc_timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class SendMessage:
    def __init__(
        self,
        *,
        storage: Storage,
        characters: CharacterStore,
        memory: MemoryService,
        character_state: CharacterStateService,
        character_bond: CharacterBondService,
        composer: ContextComposer,
        llm: LlmClient,
    ) -> None:
        self.storage = storage
        self.characters = characters
        self.memory = memory
        self.character_state = character_state
        self.character_bond = character_bond
        self.composer = composer
        self.llm = llm

    def request_status(self, owner: str, session_id: str, key: str) -> ChatRequestStatus:
        row = self.storage.chat_request(owner, session_id, key)
        if row is None:
            raise ChatResourceNotFound('Request not found')
        return ChatRequestStatus(
            request_key=key, status=row['status'], attempt_id=row['attempt_id'],
            postprocess_status=row['postprocess_status'],
            response=json.loads(row['response_json']) if row['response_json'] else None,
        )

    async def execute(self, payload: SendMessageRequest) -> SendOutcome:
        text = payload.message.strip()
        if not text:
            raise EmptyMessage("Message is empty")
        if self.composer._estimate_budget(text) + 8 > MAX_CONTEXT_BUDGET:
            raise ContextBudgetExceeded("消息超过上下文预算，请缩短后重试。")
        key = payload.request_key or uuid.uuid4().hex
        try:
            receipt, claimed = self.storage.claim_chat_request(
                payload.visitor_id, payload.session_id, key, text, payload.retry_attempt,
                require_postprocess_complete=bool(getattr(self.llm, 'provider', None) and getattr(self.llm, 'prepare_turn_result', None)),
            )
        except LookupError as exc:
            raise ChatResourceNotFound(str(exc)) from exc
        if not claimed:
            if receipt['status'] == 'succeeded':
                return SendOutcome(ChatResponse.model_validate_json(receipt['response_json']))
            return SendOutcome(self.request_status(payload.visitor_id, payload.session_id, key))
        try:
            return await self._send_claimed(payload, receipt)
        except asyncio.CancelledError:
            self.storage.stop_chat_request(payload.session_id, key, receipt['attempt_id'], 'interrupted')
            raise
        except Exception:
            self.storage.stop_chat_request(payload.session_id, key, receipt['attempt_id'], 'failed')
            raise

    async def _send_claimed(self, payload: SendMessageRequest, receipt) -> SendOutcome:
        started = time.perf_counter()
        session = self.storage.get_session(payload.session_id)
        if not session or session["visitor_id"] != payload.visitor_id:
            raise ChatResourceNotFound("Session not found")
        card = self.resolve_character(session["character_id"], payload.visitor_id)

        user_text = payload.message.strip()
        if not user_text:
            raise EmptyMessage("Message is empty")

        previous_messages = [m for m in self.storage.session_messages(payload.session_id, 2) if m['id'] != receipt['user_message_id']]
        last_message_at = previous_messages[-1]["created_at"] if previous_messages else ""
        time_awareness = build_time_awareness(last_message_at)
        user_message_id = receipt['user_message_id']
        after_user_ms = int((time.perf_counter() - started) * 1000)

        embedding = await model_result(self.llm, 'embed_texts', [user_text])
        query_vectors = embedding.value
        embedding_provider = self.llm.embedding_provider_name() if query_vectors else None
        recall = self.memory.recall(
            payload.session_id,
            user_text,
            query_vector=query_vectors[0] if query_vectors else None,
            embedding_provider=embedding_provider,
        )
        profile_memories = self.memory.profile(payload.session_id, 10)
        temporary = self.memory.temporary_preferences(payload.session_id)
        prompt_memories = self.memory.merge_for_prompt([*temporary, *profile_memories], recall)
        recent = [message for message in self.storage.session_messages(payload.session_id, 12)
                  if message["id"] != user_message_id]
        session = self.storage.get_session(payload.session_id)
        current_state = self.character_state.get_state(payload.session_id, card)
        current_bond = self.character_bond.ensure_bond(payload.visitor_id, card.id, card)
        historical = self.memory.history.recall(payload.session_id, user_text, user_message_id)
        analysis_started = time.perf_counter()
        prepared = None
        prepare = getattr(self.llm, 'prepare_turn_result', None)
        if prepare and self.llm.provider:
            memory_context = self.memory.extraction_context(payload.session_id, user_text, card)
            memory_context['historical_evidence'] = historical
            interpretation = await prepare(card, current_state, current_bond, recent, user_text,
                                           prompt_memories, memory_context)
            prepared = PreparedTurn(payload.session_id, user_message_id, user_text, deepcopy(memory_context),
                                    **deepcopy(interpretation))
        analysis_ms = int((time.perf_counter() - analysis_started) * 1000)
        compose_input = ComposeInput(
            character=card,
            recent_messages=recent,
            user_message=user_text,
            memories=prompt_memories,
            profile_memories=profile_memories,
            recall_memories=recall,
            temporary_preferences=temporary,
            preference_references=self.memory.history.preference_references(payload.session_id, prompt_memories),
            manual_note=session["manual_note"] if session else "",
            live_state=self.character_state.state_to_prompt(current_state, card),
            relationship_memory=self.character_bond.bond_to_prompt(current_bond),
            time_awareness=time_awareness,
            turn_context=prepared.response_context() if prepared else '',
            historical_context=self.memory.history.render(historical),
            task_context=self.memory.tasks.context(payload.session_id, user_text),
        )
        slots = self.composer.compose(compose_input)
        self.storage.set_prompt_slots(payload.session_id, [slot.model_dump() for slot in slots])
        after_compose_ms = int((time.perf_counter() - started) * 1000)

        try:
            reply = await self.llm.chat_complete(self.composer.render_messages(slots))
            reply_source = "remote"
            reply_error = None
        except Exception as exc:
            logger.warning("reply generation failed, using mock reply: %s", exc)
            reply = self.llm.mock_reply(card, user_text, [item.content for item in prompt_memories])
            reply_source = "mock"
            reply_error = type(exc).__name__

        with self.storage.transaction():
            self.storage.check_chat_attempt(payload.session_id, receipt['request_key'], receipt['attempt_id'])
            assistant_message_id = self.storage.add_message(payload.session_id, payload.visitor_id, card.id, "assistant", reply)
            assistant_message = self.storage.get_message(assistant_message_id) or {
                "id": assistant_message_id,
                "role": "assistant",
                "content": reply,
                "created_at": "",
            }
            after_reply_ms = int((time.perf_counter() - started) * 1000)
            postprocess_diagnostics = {
                "status": "queued",
                "user_message_id": user_message_id,
                "assistant_message_id": assistant_message_id,
                "queued_at": utc_timestamp(),
            }
            self.storage.set_postprocess_diagnostics(payload.session_id, postprocess_diagnostics)
            task = ChatPostprocessTask(
                request_key=receipt['request_key'], visitor_id=payload.visitor_id,
                session_id=payload.session_id, user_message_id=user_message_id,
                assistant_message_id=assistant_message_id, card_id=card.id,
                user_text=user_text, reply=reply, recalled=deepcopy(prompt_memories),
                recent=deepcopy(recent),
                prepared_turn=prepared,
            )

            recent_pane = self.memory.build_pane(payload.session_id, recall)
            response = ChatResponse(
                session_id=payload.session_id,
                visitor_id=payload.visitor_id,
                character_id=card.id,
                reply=reply,
                message=ChatMessage(
                    id=assistant_message["id"],
                    role=assistant_message["role"],
                    content=assistant_message["content"],
                    created_at=assistant_message["created_at"],
                ),
                character_state=current_state,
                character_bond=current_bond,
                memory_pane=recent_pane,
                prompt_slots=slots,
                timings={
                    "storeUserMs": after_user_ms,
                    "composeMs": after_compose_ms,
                    "replyMs": after_reply_ms,
                    "analysisMs": analysis_ms if prepared else 0,
                    "totalMs": int((time.perf_counter() - started) * 1000),
                    "replySource": 0 if reply_source == "mock" else 1,
                    "embeddingSource": 1 if embedding_provider else 0,
                    "postProcessQueued": 1,
                },
                diagnostics={
                    "reply_source": reply_source,
                    "reply_error": reply_error,
                    "embedding_provider": embedding_provider,
                    "embedding_error": embedding.error,
                    "post_processing": "queued",
                    "postprocess": postprocess_diagnostics,
                    "turn_analysis": ({key: getattr(prepared, key).error or 'succeeded'
                                       for key in ('memory', 'state', 'bond')} if prepared else None),
                },
            )
            self.storage.complete_chat_request(payload.session_id, receipt['request_key'], receipt['attempt_id'], response.model_dump(mode='json'))
        return SendOutcome(response, task)

    def resolve_character(self, character_id: str, visitor_id: str) -> CharacterCard:
        card = self.storage.get_character_card(character_id, visitor_id)
        if card:
            return CharacterCard.model_validate(card)
        try:
            return self.characters.get(character_id)
        except KeyError as exc:
            raise ChatResourceNotFound("Character not found") from exc


class ChatPostprocessRunner:
    def __init__(self, storage: Storage, postprocess: RelationshipPostprocessService) -> None:
        self.storage = storage
        self.postprocess = postprocess

    async def run(self, task: ChatPostprocessTask) -> None:
        self.storage.chat_postprocess_status(task.session_id, task.request_key, 'running')
        try:
            await self.postprocess.run(
                visitor_id=task.visitor_id, session_id=task.session_id,
                user_message_id=task.user_message_id, card_id=task.card_id,
                user_text=task.user_text, reply=task.reply, recalled=task.recalled,
                recent=task.recent,
                **({'prepared_turn': task.prepared_turn} if task.prepared_turn else {}),
            )
            self.storage.chat_postprocess_status(task.session_id, task.request_key, 'finished')
        except asyncio.CancelledError:
            self._record_failure(task, 'interrupted', 'cancelled', 'CancelledError')
            raise
        except Exception as exc:
            self._record_failure(task, 'failed', 'runner_failed', type(exc).__name__)
            logger.exception('chat postprocess failed')

    def registration_failed(self, task: ChatPostprocessTask, error_type: str) -> None:
        self._record_failure(task, 'failed', 'registration_failed', error_type)

    def _record_failure(self, task: ChatPostprocessTask, status: str, reason: str, error_type: str) -> None:
        # Both the durable receipt and the pane drive send/reload gating. Updating
        # only the receipt leaves the UI pending forever, even after a restart.
        with self.storage.transaction():
            self.storage.chat_postprocess_status(task.session_id, task.request_key, status)
            session = self.storage.get_session(task.session_id)
            if not session:
                return
            diagnostics = json.loads(session['postprocess_diagnostics_json'] or '{}')
            if (diagnostics.get('user_message_id') != task.user_message_id
                    or diagnostics.get('status') not in {'queued', 'running'}):
                return  # An older task must not overwrite a newer or final pane.
            for stage in diagnostics.get('stages', {}).values():
                if stage.get('status') in {'queued', 'running'}:
                    stage.update(status=status, error_type=error_type)
            diagnostics.update(status=status, reason=reason, error_type=error_type,
                               assistant_message_id=task.assistant_message_id, finished_at=utc_timestamp())
            self.storage.set_postprocess_diagnostics(task.session_id, diagnostics)
