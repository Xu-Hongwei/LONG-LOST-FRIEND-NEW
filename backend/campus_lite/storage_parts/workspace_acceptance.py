"""SQLite adapter for explicit text adoption; joins an existing migration transaction."""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import TYPE_CHECKING, Iterator

from ..features.novel.workspace_acceptance import (
    AcceptTextCommand, AcceptanceReceipt, AcceptanceTransaction, AcceptanceVersion, Basis, SavedAcceptance,
)
from .novel_workspace import _id, _json

if TYPE_CHECKING:
    from ..storage import Storage


class SqliteAcceptanceRepository:
    def __init__(self, storage: Storage):
        self.storage = storage

    @contextmanager
    def transaction(self, owner_id: str, project_id: str, chapter_id: str) -> Iterator[AcceptanceTransaction]:
        with self.storage.transaction() as conn:
            project = self.storage._nw_project(conn, owner_id, project_id)
            chapter = self.storage._nw_chapter(conn, owner_id, project_id, chapter_id)
            yield SqliteAcceptanceTransaction(self.storage, conn, project, chapter)


class SqliteAcceptanceTransaction:
    def __init__(self, storage, conn, project, chapter):
        self.storage, self.conn, self.project, self.chapter = storage, conn, project, chapter
        self.revision = project['revision']
        self.selected_plan_id = chapter['selected_plan_id']

    def find_request(self, key: str) -> SavedAcceptance | None:
        row = self.conn.execute("SELECT * FROM novel_v2_acceptances WHERE chapter_id = ? AND request_key = ?",
                                (self.chapter['id'], key)).fetchone()
        if row is None:
            return None
        task = self.conn.execute("SELECT id FROM novel_v2_tasks WHERE acceptance_id = ?", (row['id'],)).fetchone()
        return SavedAcceptance(row['request_json'], AcceptanceReceipt(row['id'], row['version_id'], task['id'],
                                self.chapter['acceptance_id'] == row['id'], self.revision))

    def version(self, version_id: str) -> AcceptanceVersion:
        row = self.storage._nw_record(self.conn, 'novel_v2_versions', self.chapter['id'], version_id)
        return AcceptanceVersion(row['body'], row['source'], json.loads(row['basis_json']))

    def basis(self) -> Basis:
        return self.storage._nw_basis(self.conn, self.chapter)

    def prior_ready(self) -> bool:
        return self.storage._nw_prior_ready(self.conn, self.chapter)

    def plan_basis(self, plan_id: str) -> Basis:
        return json.loads(self.storage._nw_record(self.conn, 'novel_v2_plans', self.chapter['id'], plan_id)['basis_json'])

    def persist(self, command: AcceptTextCommand, basis: Basis, request_json: str) -> AcceptanceReceipt:
        conn, chapter = self.conn, self.chapter
        acceptance_id, task_id = _id('accept'), _id('task')
        review = conn.execute('SELECT id FROM novel_v2_reviews WHERE chapter_id=? AND version_id=? AND plan_id IS ? AND basis_json=? ORDER BY rowid DESC LIMIT 1',
                              (chapter['id'], command.version_id, command.plan_id, _json(basis))).fetchone()
        conn.execute('INSERT INTO novel_v2_acceptances(id, chapter_id, version_id, plan_id, basis_json, request_key, request_json, review_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                     (acceptance_id, chapter['id'], command.version_id, command.plan_id, _json(basis), command.request_key, request_json, review['id'] if review else None))
        conn.execute("UPDATE novel_v2_chapters SET accepted_version_id = ?, acceptance_id = ?, dependency_status = 'current' WHERE id = ?",
                     (command.version_id, acceptance_id, chapter['id']))
        conn.execute("UPDATE novel_v2_chapters SET dependency_status = 'stale' WHERE project_id = ? AND chapter_order > ? AND acceptance_id IS NOT NULL",
                     (chapter['project_id'], chapter['chapter_order']))
        conn.execute("UPDATE novel_v2_tasks SET status = 'superseded' WHERE chapter_id IN (SELECT id FROM novel_v2_chapters WHERE project_id = ? AND chapter_order >= ?) AND status IN ('queued', 'running')",
                     (chapter['project_id'], chapter['chapter_order']))
        conn.execute("INSERT INTO novel_v2_tasks(id, chapter_id, acceptance_id, kind, input_json) VALUES (?, ?, ?, 'extract_facts', ?)",
                     (task_id, chapter['id'], acceptance_id, _json({'version_id': command.version_id, 'acceptance_id': acceptance_id, 'basis': basis})))
        self.storage._nw_bump(conn, chapter['project_id'])
        return AcceptanceReceipt(acceptance_id, command.version_id, task_id, True, self.revision + 1)
