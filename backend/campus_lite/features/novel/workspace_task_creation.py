"""Create a frozen model task within a short transaction; execution starts after commit."""
from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from ...novel_workspace_errors import NovelWorkspaceConflictError, StoragePayloadError
from .workspace_context import Snapshot, TaskInputReader, build_task_input, serialize_input


@dataclass(frozen=True)
class CreateTaskCommand:
    owner_id: str
    project_id: str
    chapter_id: str
    kind: str
    expected_revision: int
    request_key: str
    instruction: str = ''
    review_id: str | None = None


@dataclass(frozen=True)
class StoredTaskRequest:
    request_json: str
    task: Snapshot


class TaskCreationTransaction(TaskInputReader, Protocol):
    revision: int

    def find_request(self, key: str) -> StoredTaskRequest | None: ...
    def has_active_task(self) -> bool: ...
    def enqueue(self, command: CreateTaskCommand, data: Snapshot, request_json: str) -> Snapshot: ...


class TaskCreationRepository(Protocol):
    def transaction(self, owner: str, project: str, chapter: str) -> AbstractContextManager[TaskCreationTransaction]:
        """Serialize writers and validate ownership before exposing task records."""
        ...


class CreateWorkspaceTask:
    def __init__(self, repository: TaskCreationRepository):
        self.repository = repository

    def execute(self, command: CreateTaskCommand) -> Snapshot:
        if command.kind not in ('generate', 'review', 'revise'):
            raise StoragePayloadError('不支持的任务')
        if command.kind != 'revise' and (command.instruction or command.review_id):
            raise StoragePayloadError('修改意见与检查报告引用只用于明确发起的修改任务')
        if not isinstance(command.request_key, str) or len(command.request_key) > 120 or not command.request_key.strip():
            raise StoragePayloadError('请求标识必须是非空文本，且不超过 120 字符')
        if not isinstance(command.instruction, str) or len(command.instruction) > 4000:
            raise StoragePayloadError('修改意见必须是文本，且不超过 4000 字符')
        request = serialize_input({'kind': command.kind, 'instruction': command.instruction,
                                   'review_id': command.review_id, 'expected_revision': command.expected_revision})
        with self.repository.transaction(command.owner_id, command.project_id, command.chapter_id) as transaction:
            old = transaction.find_request(command.request_key)
            if old:
                if old.request_json != request:
                    raise NovelWorkspaceConflictError('同一请求标识不能提交不同任务')
                return old.task
            if type(command.expected_revision) is not int or command.expected_revision != transaction.revision:
                raise NovelWorkspaceConflictError('作品已经变化，请重新读取后再保存')
            if transaction.has_active_task():
                raise NovelWorkspaceConflictError('本章已有写作或检查任务，请等待或取消后再发起')
            data = build_task_input(transaction, command.kind, command.instruction, command.review_id)
            return transaction.enqueue(command, data, request)
