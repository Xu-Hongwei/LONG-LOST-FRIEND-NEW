"""Capabilities required by orchestration; SQLite Storage satisfies these structurally.

Each store operation owns its transaction and owner check. Claim, step and publish
also check the frozen basis against current heads atomically. No transaction may
span an awaited model call. Stop only changes active tasks, so a late cancellation
cannot overwrite a completed, superseded or explicitly cancelled task.
"""
from typing import Any, Literal, Protocol

Snapshot = dict[str, Any]
StopStatus = Literal['cancelled', 'failed', 'interrupted']


class WorkspaceTaskStore(Protocol):
    def claim_workspace_task(self, owner: str, task_id: str) -> Snapshot | None: ...

    def workspace_task_step(self, owner: str, task_id: str, step: str) -> bool: ...

    def publish_workspace_task(self, owner: str, task_id: str, content: Snapshot) -> bool: ...

    def stop_workspace_task(self, owner: str, task_id: str, status: StopStatus = 'cancelled',
                            error: Snapshot | None = None, partial: str | None = None) -> Snapshot: ...

    def interrupt_workspace_tasks(self) -> None: ...


class WorkspaceModel(Protocol):
    def configured(self) -> bool: ...

    async def chat_complete(self, messages: list[dict[str, str]], *, timeout_ms: int,
                            response_format: dict[str, str] | None, temperature: float,
                            require_complete: bool) -> str: ...
