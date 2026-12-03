"""SQLite reads and enqueue operations for the model-task use case."""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import TYPE_CHECKING, Iterator

from ..features.novel.workspace_context import Record, Snapshot
from ..features.novel.workspace_task_creation import CreateTaskCommand, StoredTaskRequest, TaskCreationTransaction
from .novel_workspace import _id, _json

if TYPE_CHECKING:
    from ..storage import Storage


class SqliteTaskInputReader:
    def __init__(self, storage: Storage, conn, owner: str, project: str, chapter: str):
        self.storage, self.conn, self.owner = storage, conn, owner
        self.project = storage._nw_project(conn, owner, project)
        self.chapter = dict(storage._nw_chapter(conn, owner, project, chapter))

    def settings(self) -> Snapshot:
        return json.loads(self.project['settings_json'])

    def basis(self, chapter: Record) -> list[Snapshot]:
        return self.storage._nw_basis(self.conn, chapter)

    def prior_ready(self) -> bool:
        return self.storage._nw_prior_ready(self.conn, self.chapter)

    def prior_chapters(self) -> list[Record]:
        return [dict(row) for row in self.conn.execute(
            'SELECT * FROM novel_v2_chapters WHERE project_id=? AND chapter_order<? ORDER BY chapter_order',
            (self.chapter['project_id'], self.chapter['chapter_order']))]

    def version(self, chapter_id: str, version_id: str) -> Record:
        return self.storage._nw_decode(self.storage._nw_record(self.conn, 'novel_v2_versions', chapter_id, version_id))

    def plan(self, plan_id: str) -> Record:
        return self.storage._nw_decode(self.storage._nw_record(self.conn, 'novel_v2_plans', self.chapter['id'], plan_id))

    def review(self, review_id: str | None) -> Record:
        return self.storage._nw_decode(self.storage._nw_record(self.conn, 'novel_v2_reviews', self.chapter['id'], review_id))

    def confirmed_fact(self, acceptance_id: str) -> Record | None:
        row = self.conn.execute("SELECT f.* FROM novel_v2_facts f JOIN novel_v2_tasks t ON t.id=f.task_id WHERE f.acceptance_id=? AND t.kind='correct_facts' ORDER BY f.rowid DESC LIMIT 1", (acceptance_id,)).fetchone()
        return self.storage._nw_decode(row)

    def has_facts(self, acceptance_id: str) -> bool:
        return self.conn.execute('SELECT 1 FROM novel_v2_facts WHERE acceptance_id=?', (acceptance_id,)).fetchone() is not None

    def successful_revisions(self) -> list[Record]:
        return [self.storage._nw_decode(row) for row in self.conn.execute(
            "SELECT * FROM novel_v2_tasks WHERE chapter_id=? AND kind='revise' AND status='succeeded'", (self.chapter['id'],))]


class SqliteTaskCreationRepository:
    def __init__(self, storage: Storage):
        self.storage = storage

    @contextmanager
    def transaction(self, owner: str, project: str, chapter: str) -> Iterator[TaskCreationTransaction]:
        with self.storage.transaction() as conn:
            yield SqliteTaskCreationTransaction(self.storage, conn, owner, project, chapter)


class SqliteTaskCreationTransaction(SqliteTaskInputReader):
    @property
    def revision(self) -> int:
        return self.project['revision']

    def find_request(self, key: str) -> StoredTaskRequest | None:
        row = self.conn.execute('SELECT * FROM novel_v2_tasks WHERE chapter_id=? AND request_key=?', (self.chapter['id'], key)).fetchone()
        return StoredTaskRequest(row['request_json'], self.storage._nw_decode(row)) if row else None

    def has_active_task(self) -> bool:
        return self.conn.execute("SELECT 1 FROM novel_v2_tasks WHERE chapter_id=? AND kind != 'extract_facts' AND status IN ('queued','running')", (self.chapter['id'],)).fetchone() is not None

    def enqueue(self, command: CreateTaskCommand, data: Snapshot, request_json: str) -> Snapshot:
        task_id = _id('task')
        self.conn.execute('INSERT INTO novel_v2_tasks(id, chapter_id, kind, input_json, request_key, request_json) VALUES (?,?,?,?,?,?)',
                          (task_id, self.chapter['id'], command.kind, _json(data), command.request_key, request_json))
        return self.storage._nw_decode(self.storage._nwt_row(self.conn, self.owner, task_id))
