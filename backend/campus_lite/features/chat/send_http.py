"""HTTP errors and background task registration; no send business rules."""
import logging

from fastapi import BackgroundTasks, HTTPException
from ...composer import ContextBudgetExceeded

from ...schemas import ChatRequestStatus, ChatResponse, SendMessageRequest
from ...storage_parts.chat_requests import ChatRequestConflict
from .send import ChatPostprocessRunner, SendMessage
from .send_contracts import ChatResourceNotFound, EmptyMessage

logger = logging.getLogger(__name__)


def request_status(sender: SendMessage, owner: str, session_id: str, key: str) -> ChatRequestStatus:
    try:
        return sender.request_status(owner, session_id, key)
    except ChatResourceNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


async def send_message(
    sender: SendMessage, runner: ChatPostprocessRunner,
    payload: SendMessageRequest, background_tasks: BackgroundTasks,
) -> ChatResponse | ChatRequestStatus:
    try:
        outcome = await sender.execute(payload)
    except (EmptyMessage, ContextBudgetExceeded) as exc:
        raise HTTPException(400, str(exc)) from exc
    except ChatResourceNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except ChatRequestConflict as exc:
        raise HTTPException(409, str(exc)) from exc

    if outcome.postprocess is not None:
        try:
            background_tasks.add_task(runner.run, outcome.postprocess)
        except Exception as exc:
            # The reply is already committed. Record a separate failure without
            # mutating its replay snapshot or re-entering the send failure path.
            logger.exception('chat postprocess registration failed')
            runner.registration_failed(outcome.postprocess, type(exc).__name__)
    return outcome.response
