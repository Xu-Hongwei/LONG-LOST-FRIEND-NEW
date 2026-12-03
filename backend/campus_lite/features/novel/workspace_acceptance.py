"""Adopt a saved text version through a transactional repository, without SQL or model calls."""
from __future__ import annotations

import json
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from ...novel_workspace_errors import NovelWorkspaceConflictError, StoragePayloadError

Basis = list[dict[str, str | int | None]]


@dataclass(frozen=True)
class AcceptTextCommand:
    owner_id: str
    project_id: str
    chapter_id: str
    version_id: str
    expected_revision: int
    request_key: str
    plan_id: str | None = None


@dataclass(frozen=True)
class AcceptanceReceipt:
    acceptance_id: str
    version_id: str
    task_id: str
    active: bool
    revision: int


@dataclass(frozen=True)
class SavedAcceptance:
    request_json: str
    receipt: AcceptanceReceipt


@dataclass(frozen=True)
class AcceptanceVersion:
    body: str
    source: str
    basis: Basis


class AcceptanceTransaction(Protocol):
    revision: int
    selected_plan_id: str | None

    def find_request(self, key: str) -> SavedAcceptance | None: ...
    def version(self, version_id: str) -> AcceptanceVersion: ...
    def basis(self) -> Basis: ...
    def prior_ready(self) -> bool: ...
    def plan_basis(self, plan_id: str) -> Basis: ...
    def persist(self, command: AcceptTextCommand, basis: Basis, request_json: str) -> AcceptanceReceipt:
        """Atomically record adoption, invalidate dependents, supersede tasks and queue fact extraction."""
        ...


class AcceptanceRepository(Protocol):
    def transaction(self, owner_id: str, project_id: str, chapter_id: str) -> AbstractContextManager[AcceptanceTransaction]:
        """Lock the write and validate owner/project/chapter before exposing any records."""
        ...


class AcceptWorkspaceText:
    def __init__(self, repository: AcceptanceRepository):
        self.repository = repository

    def execute(self, command: AcceptTextCommand) -> AcceptanceReceipt:
        key = command.request_key
        if not isinstance(key, str) or len(key) > 120 or not key.strip():
            raise StoragePayloadError("请求标识必须是非空文本，且不超过 120 字符")
        request = json.dumps({"version_id": command.version_id, "plan_id": command.plan_id},
                             ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self.repository.transaction(command.owner_id, command.project_id, command.chapter_id) as transaction:
            previous = transaction.find_request(key)
            # A retry precedes the revision check: it must return its original receipt.
            if previous:
                if previous.request_json != request:
                    raise NovelWorkspaceConflictError("同一请求标识不能采用不同内容")
                return previous.receipt
            if type(command.expected_revision) is not int or command.expected_revision != transaction.revision:
                raise NovelWorkspaceConflictError("作品已经变化，请重新读取后再保存")
            version = transaction.version(command.version_id)
            if not version.body.strip():
                raise StoragePayloadError("空正文只能保存为草稿，不能采用")
            if version.source == "legacy_mock":
                raise StoragePayloadError("旧模拟正文不能直接采用，请先编辑并保存")
            if command.plan_id != transaction.selected_plan_id:
                raise NovelWorkspaceConflictError("请选择当前有效计划后再采用正文")
            basis = transaction.basis()
            if not transaction.prior_ready() or version.basis != basis:
                raise NovelWorkspaceConflictError("前文尚未采用或依据已变化，请核对后重新保存正文")
            if command.plan_id and transaction.plan_basis(command.plan_id) != basis:
                raise NovelWorkspaceConflictError("章节计划已过期，请核对并保存新计划")
            return transaction.persist(command, basis, request)
