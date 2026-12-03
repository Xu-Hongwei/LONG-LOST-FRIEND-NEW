"""Persistent task inputs, guarded publication and accepted-text context only."""
import json
from datetime import datetime, timezone

from .common import StoragePayloadError
from .novel_workspace import NovelWorkspaceConflictError, NovelWorkspaceNotFoundError, _id, _json

ACTIVE = ('queued', 'running')
_UNSPECIFIED_FACT = object()


# Compatibility import for callers displaying older frozen task snapshots.
from ..features.novel.workspace_context import context_sources, CONTEXT_LIMIT


class NovelWorkspaceTaskStorageMixin:
    def _nwt_row(self, conn, owner, task_id):
        row = conn.execute('SELECT t.*, c.project_id FROM novel_v2_tasks t JOIN novel_v2_chapters c ON c.id=t.chapter_id JOIN novel_v2_projects p ON p.id=c.project_id WHERE t.id=? AND p.owner_id=?', (task_id, owner)).fetchone()
        if row is None:
            raise NovelWorkspaceNotFoundError('任务不存在')
        return row

    def _nwt_input(self, conn, owner, project_id, chapter_id, kind, instruction='', review_id=None):
        from ..features.novel.workspace_context import build_task_input
        from .workspace_task_creation import SqliteTaskInputReader
        reader = SqliteTaskInputReader(self, conn, owner, project_id, chapter_id)
        return build_task_input(reader, kind, instruction, review_id)

    def create_workspace_task(self, owner, project_id, chapter_id, kind, *, expected_revision, request_key, instruction='', review_id=None):
        """Compatibility entry for scripts and existing executor tests."""
        from ..features.novel.workspace_task_creation import CreateWorkspaceTask, CreateTaskCommand
        from .workspace_task_creation import SqliteTaskCreationRepository
        command = CreateTaskCommand(owner, project_id, chapter_id, kind, expected_revision, request_key, instruction, review_id)
        return CreateWorkspaceTask(SqliteTaskCreationRepository(self)).execute(command)

    def workspace_task(self, owner, task_id):
        with self.connect() as conn:
            return self._nw_decode(self._nwt_row(conn, owner, task_id))

    def workspace_activity(self, owner, project_id, chapter_id):
        with self.connect() as conn:
            chapter = self._nw_chapter(conn, owner, project_id, chapter_id)
            basis = self._nw_basis(conn, chapter)
            reviews = [self._nw_decode(r) for r in conn.execute('SELECT * FROM novel_v2_reviews WHERE chapter_id=? ORDER BY rowid DESC', (chapter_id,))]
            for review in reviews:
                review['stale'] = (review['version_id'] != chapter['working_version_id'] or review['plan_id'] != chapter['selected_plan_id'] or review['basis'] != basis or not self._nw_prior_ready(conn, chapter))
            facts = [self._nw_decode(r) for r in conn.execute("SELECT f.*, CASE WHEN t.kind='correct_facts' THEN 'confirmed' ELSE 'candidate' END AS confirmation_status FROM novel_v2_facts f LEFT JOIN novel_v2_tasks t ON t.id=f.task_id WHERE f.chapter_id=? ORDER BY f.rowid DESC", (chapter_id,))]
            for fact in facts:
                fact['stale'] = fact['id'] != facts[0]['id'] or fact['acceptance_id'] != chapter['acceptance_id'] or fact['basis'] != basis or chapter['dependency_status'] != 'current'
            tasks = [self._nw_decode(r) for r in conn.execute('SELECT * FROM novel_v2_tasks WHERE chapter_id=? ORDER BY rowid DESC', (chapter_id,))]
            # Polling does not repeatedly transfer full prompt snapshots.
            for task in tasks:
                task['context_sources'] = context_sources(task['input']) if 'previous' in task['input'] else None
                task.pop('input', None)
            return {'tasks': tasks, 'reviews': reviews, 'facts': facts, 'working_version_id': chapter['working_version_id']}

    def _nwt_valid(self, conn, row):
        chapter = conn.execute('SELECT * FROM novel_v2_chapters WHERE id=?', (row['chapter_id'],)).fetchone()
        data = json.loads(row['input_json'])
        if data['basis'] != self._nw_basis(conn, chapter) or not self._nw_prior_ready(conn, chapter):
            return False
        if row['kind'] == 'extract_facts':
            return chapter['acceptance_id'] == row['acceptance_id'] and chapter['dependency_status'] == 'current'
        return (data['plan_id'] == chapter['selected_plan_id'] and data['working_version_id'] == chapter['working_version_id'] and data['candidate_plan_id'] == chapter['candidate_plan_id'])

    def _nwt_event(self, conn, row, step, status=None, error=None):
        events = json.loads(row['events_json'])
        events.append({'step': step, 'at': datetime.now(timezone.utc).isoformat()})
        conn.execute("UPDATE novel_v2_tasks SET status=?, events_json=?, error_json=?, updated_at=datetime('now') WHERE id=?", (status or row['status'], _json(events), _json(error or {}), row['id']))

    def claim_workspace_task(self, owner, task_id):
        with self.transaction() as conn:
            row = self._nwt_row(conn, owner, task_id)
            if row['status'] != 'queued':
                return None
            if not self._nwt_valid(conn, row):
                self._nwt_event(conn, row, '输入已变化', 'superseded')
                return None
            if row['kind'] == 'extract_facts':
                data = self._nwt_input(conn, owner, row['project_id'], row['chapter_id'], 'extract_facts')
                conn.execute('UPDATE novel_v2_tasks SET input_json=? WHERE id=?', (_json(data), task_id))
            conn.execute('UPDATE novel_v2_tasks SET attempts=attempts+1 WHERE id=?', (task_id,))
            self._nwt_event(conn, row, '开始执行', 'running')
            return self._nw_decode(self._nwt_row(conn, owner, task_id))

    def workspace_task_step(self, owner, task_id, step):
        with self.transaction() as conn:
            row = self._nwt_row(conn, owner, task_id)
            if row['status'] != 'running':
                return False
            if not self._nwt_valid(conn, row):
                self._nwt_event(conn, row, '输入已变化', 'superseded')
                return False
            self._nwt_event(conn, row, step)
            return True

    def publish_workspace_task(self, owner, task_id, content):
        with self.transaction() as conn:
            row = self._nwt_row(conn, owner, task_id)
            if row['status'] != 'running':
                return False
            if not self._nwt_valid(conn, row):
                self._nwt_event(conn, row, '输入已变化，结果未应用', 'superseded')
                return False
            data = json.loads(row['input_json'])
            chapter = self._nw_chapter(conn, owner, row['project_id'], row['chapter_id'])
            if row['kind'] in ('generate', 'revise'):
                version_id = self._nw_insert_version(conn, chapter, data['title'], content['body'], data['plan_id'], 'model', data.get('version_id'))
                result = {'version_id': version_id}
                self._nw_bump(conn, row['project_id'])
            else:
                table = 'novel_v2_reviews' if row['kind'] == 'review' else 'novel_v2_facts'
                result_id = _id('review' if row['kind'] == 'review' else 'facts')
                conn.execute(f'INSERT INTO {table}(id, chapter_id, task_id, version_id, plan_id, acceptance_id, basis_json, content_json) VALUES (?,?,?,?,?,?,?,?)', (result_id, row['chapter_id'], task_id, data['version_id'], data.get('plan_id'), row['acceptance_id'], _json(data['basis']), _json(content)))
                result = {'report_id': result_id}
            conn.execute('UPDATE novel_v2_tasks SET result_json=? WHERE id=?', (_json(result), task_id))
            self._nwt_event(conn, row, '结果已保存', 'succeeded')
            return True

    def stop_workspace_task(self, owner, task_id, status='cancelled', error=None, partial=None):
        with self.transaction() as conn:
            row = self._nwt_row(conn, owner, task_id)
            if row['status'] in ACTIVE:
                self._nwt_event(conn, row, {'cancelled': '已取消', 'failed': '执行失败', 'interrupted': '服务中断'}[status], status, error)
                if partial:
                    conn.execute('UPDATE novel_v2_tasks SET result_json=? WHERE id=?', (_json({'incomplete_body': partial}), task_id))
            return self._nw_decode(self._nwt_row(conn, owner, task_id))

    def retry_workspace_facts(self, owner, project_id, chapter_id, *, expected_revision):
        with self._nw_write(owner, project_id, expected_revision) as conn:
            data = self._nwt_input(conn, owner, project_id, chapter_id, 'extract_facts')
            row = conn.execute('SELECT * FROM novel_v2_tasks WHERE acceptance_id=?', (data['acceptance_id'],)).fetchone()
            if row['status'] not in (*ACTIVE, 'succeeded'):
                conn.execute('UPDATE novel_v2_tasks SET input_json=?, result_json=? WHERE id=?', (_json(data), '{}', row['id']))
                self._nwt_event(conn, row, '作者重试事实整理', 'queued')
            return self._nw_decode(self._nwt_row(conn, owner, row['id']))

    def interrupt_workspace_tasks(self):
        with self.transaction() as conn:
            for row in conn.execute("SELECT * FROM novel_v2_tasks WHERE status IN ('queued','running')").fetchall():
                self._nwt_event(conn, row, '服务重启，请明确重试', 'interrupted', {'code': 'interrupted', 'message': '服务已重启，任务未自动重发'})

    def correct_workspace_facts(self, owner, project_id, chapter_id, acceptance_id, content, *, expected_revision, expected_fact_id=_UNSPECIFIED_FACT):
        from ..features.novel.workspace_execution import parse_result
        with self._nw_write(owner, project_id, expected_revision) as conn:
            chapter = self._nw_chapter(conn, owner, project_id, chapter_id)
            if chapter['acceptance_id'] != acceptance_id:
                raise NovelWorkspaceConflictError('采用正文已变化，请重新核对事实')
            data = self._nwt_input(conn, owner, project_id, chapter_id, 'extract_facts')
            if expected_fact_id is not _UNSPECIFIED_FACT:
                latest = conn.execute('SELECT id, basis_json FROM novel_v2_facts WHERE acceptance_id=? ORDER BY rowid DESC LIMIT 1', (acceptance_id,)).fetchone()
                current_id = latest['id'] if latest and json.loads(latest['basis_json']) == data['basis'] else None
                if expected_fact_id != current_id:
                    raise NovelWorkspaceConflictError('事实摘要已更新，当前输入保留；请复制补录内容，取消编辑后重新核对最新摘要')
            try:
                content = parse_result(_json(content), 'extract_facts', data)
            except ValueError as exc:
                raise StoragePayloadError('确认事实必须保留对应正文的原文证据、有效位置与人物归属') from exc
            task_id, fact_id = _id('task'), _id('facts')
            # A manual correction is its own immutable snapshot, not a rewrite of model history.
            conn.execute("INSERT INTO novel_v2_tasks(id, chapter_id, kind, status, input_json, result_json) VALUES (?,?,'correct_facts','succeeded',?,?)", (task_id, chapter_id, _json(data), _json({'report_id': fact_id})))
            conn.execute('INSERT INTO novel_v2_facts(id, chapter_id, task_id, version_id, acceptance_id, basis_json, content_json) VALUES (?,?,?,?,?,?,?)', (fact_id, chapter_id, task_id, data['version_id'], acceptance_id, _json(data['basis']), _json(content)))
            conn.execute('UPDATE novel_v2_chapters SET fact_revision=fact_revision+1 WHERE id=?', (chapter_id,))
            conn.execute("UPDATE novel_v2_chapters SET dependency_status='stale' WHERE project_id=? AND chapter_order>? AND acceptance_id IS NOT NULL", (project_id, chapter['chapter_order']))
            # Stop a late extractor replacing the correction, and invalidate dependent tasks.
            conn.execute("UPDATE novel_v2_tasks SET status='superseded' WHERE chapter_id IN (SELECT id FROM novel_v2_chapters WHERE project_id=? AND chapter_order>=?) AND status IN ('queued','running')", (project_id, chapter['chapter_order']))
            self._nw_bump(conn, project_id)
            return self.get_novel_workspace(owner, project_id)
