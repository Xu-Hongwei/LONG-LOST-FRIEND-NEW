"""Persistent task inputs, guarded publication and accepted-text context only."""
import json
from ..novel_workspace_models import plan_ready
from datetime import datetime, timezone

from .common import StoragePayloadError
from .novel_workspace import NovelWorkspaceConflictError, NovelWorkspaceNotFoundError, _id, _json, _text

ACTIVE = ('queued', 'running')
CONTEXT_LIMIT = 60000  # Explicit character budget. No silent trimming of prior chapters.
_UNSPECIFIED_FACT = object()


def context_sources(data):
    """Describe this task's frozen inputs, including older summary-only tasks."""
    return [{'chapter_order': entry['chapter_order'], 'title': entry['title'],
             'version_id': entry['version_id'], 'has_body': 'accepted_body' in entry,
             'body_characters': len(entry.get('accepted_body', '')),
             'has_facts': 'facts' in entry, 'fact_count': len(entry.get('facts', {}).get('facts', [])),
             'fact_snapshot_id': entry.get('fact_snapshot_id'),
             'facts_omitted_reason': entry.get('facts_omitted_reason', '')}
            for entry in data.get('previous', [])]


class NovelWorkspaceTaskStorageMixin:
    def _nwt_row(self, conn, owner, task_id):
        row = conn.execute('SELECT t.*, c.project_id FROM novel_v2_tasks t JOIN novel_v2_chapters c ON c.id=t.chapter_id JOIN novel_v2_projects p ON p.id=c.project_id WHERE t.id=? AND p.owner_id=?', (task_id, owner)).fetchone()
        if row is None:
            raise NovelWorkspaceNotFoundError('任务不存在')
        return row

    def _nwt_context(self, conn, chapter):
        if not self._nw_prior_ready(conn, chapter):
            raise NovelWorkspaceConflictError('前文尚未连续采用或需要复核，请先处理前文')
        context = []
        for prior in conn.execute('SELECT * FROM novel_v2_chapters WHERE project_id=? AND chapter_order<? ORDER BY chapter_order', (chapter['project_id'], chapter['chapter_order'])):
            # Only explicit author corrections/confirmations become auxiliary memory.
            # Historical model snapshots retain their contents but are not silently confirmed.
            fact = conn.execute("SELECT f.* FROM novel_v2_facts f JOIN novel_v2_tasks t ON t.id=f.task_id WHERE f.acceptance_id=? AND t.kind='correct_facts' ORDER BY f.rowid DESC LIMIT 1", (prior['acceptance_id'],)).fetchone()
            version = self._nw_record(conn, 'novel_v2_versions', prior['id'], prior['accepted_version_id'])
            entry = {'chapter_order': prior['chapter_order'], 'version_id': version['id'], 'title': version['title'],
                     'accepted_body': version['body']}
            if fact and json.loads(fact['basis_json']) == self._nw_basis(conn, prior):
                entry['facts'] = json.loads(fact['content_json'])
                entry['fact_snapshot_id'] = fact['id']
            elif conn.execute('SELECT 1 FROM novel_v2_facts WHERE acceptance_id=?', (prior['acceptance_id'],)).fetchone():
                entry['facts_omitted_reason'] = 'unconfirmed'
            context.append(entry)
        return context

    def _nwt_revision_request(self, conn, chapter, version, basis):
        """Follow explicit version lineage, never the latest unrelated task.

        Manual saves/restores preserve provenance. A fresh generation, changed
        plan/basis, or historical version without provenance ends the chain.
        """
        tasks = {json.loads(row['result_json']).get('version_id'): row for row in conn.execute(
            "SELECT * FROM novel_v2_tasks WHERE chapter_id=? AND kind='revise' AND status='succeeded'", (chapter['id'],))}
        seen = set()
        while version and version['id'] not in seen:
            seen.add(version['id'])
            if version['plan_id'] != chapter['selected_plan_id'] or json.loads(version['basis_json']) != basis:
                return None
            task = tasks.get(version['id'])
            if task:
                original = json.loads(task['input_json'])
                if original['plan_id'] != chapter['selected_plan_id'] or original['basis'] != basis:
                    return None
                if original.get('instruction', '').strip():
                    return {'task_id': task['id'], 'source_version_id': original['version_id'],
                            'instruction': original['instruction'], 'original_body': original['body']}
                # A revision without a new author instruction keeps the request
                # already checked for this exact input version, if present.
                return original.get('revision_request')
            if version['source'] not in ('manual', 'restore') or not version['origin_id']:
                return None
            version = self._nw_record(conn, 'novel_v2_versions', chapter['id'], version['origin_id'])
        return None

    def _nwt_input(self, conn, owner, project_id, chapter_id, kind, instruction='', review_id=None):
        project = self._nw_project(conn, owner, project_id)
        chapter = self._nw_chapter(conn, owner, project_id, chapter_id)
        basis = self._nw_basis(conn, chapter)
        if kind == 'extract_facts':
            if not chapter['acceptance_id'] or chapter['dependency_status'] != 'current' or not self._nw_prior_ready(conn, chapter):
                raise NovelWorkspaceConflictError('本章尚未采用或前文依据需要复核')
            version = self._nw_record(conn, 'novel_v2_versions', chapter_id, chapter['accepted_version_id'])
            return {'version_id': version['id'], 'acceptance_id': chapter['acceptance_id'], 'basis': basis,
                    'body': version['body'], 'plan_id': None, 'title': version['title']}
        plan_id = chapter['selected_plan_id']
        if not plan_id:
            raise StoragePayloadError('请先保存并采用章节计划，明确本章完成条件')
        plan = self._nw_record(conn, 'novel_v2_plans', chapter_id, plan_id)
        if json.loads(plan['basis_json']) != basis:
            raise NovelWorkspaceConflictError('计划依据已变化，请核对并重新保存、采用计划')
        content = json.loads(plan['content_json'])
        if not plan_ready(content):
            raise StoragePayloadError('请填写创作目标和完整的完成条件；旧计划需填写结束状态')
        if content['material_refs']:
            raise StoragePayloadError('本阶段尚未接入素材快照，请先清除未解析的素材引用，避免静默跳过')
        previous = self._nwt_context(conn, chapter)
        data = {'basis': basis, 'plan_id': plan_id, 'plan': content,
                'working_version_id': chapter['working_version_id'], 'candidate_plan_id': chapter['candidate_plan_id'],
                'settings': json.loads(project['settings_json']), 'previous': previous, 'context_policy': 'accepted_body_v1',
                'title': chapter['title'], 'instruction': instruction, 'review_id': review_id}
        if kind in ('review', 'revise'):
            if not chapter['working_version_id']:
                raise StoragePayloadError('请先保存正文')
            version = self._nw_record(conn, 'novel_v2_versions', chapter_id, chapter['working_version_id'])
            if not version['body'].strip():
                raise StoragePayloadError('空正文不能检查或修改')
            if json.loads(version['basis_json']) != basis:
                raise NovelWorkspaceConflictError('正文依据已过期，请核对后重新保存')
            data.update(body=version['body'], title=version['title'], version_id=version['id'])
            revision_request = self._nwt_revision_request(conn, chapter, version, basis)
            if revision_request:
                data['revision_request'] = revision_request
            if kind == 'revise':
                review = self._nw_record(conn, 'novel_v2_reviews', chapter_id, review_id)
                if review['version_id'] != version['id'] or review['plan_id'] != plan_id or json.loads(review['basis_json']) != basis:
                    raise NovelWorkspaceConflictError('检查报告与当前正文、计划或前文不匹配，请重新检查')
                data['review'] = json.loads(review['content_json'])
        if len(_json(data)) > CONTEXT_LIMIT:
            # Summaries are optional aids. Never make room by deleting story evidence.
            for entry in previous:
                if 'facts' in entry:
                    entry.pop('facts')
                    entry.pop('fact_snapshot_id', None)
                    entry['facts_omitted_reason'] = 'capacity'
        if len(_json(data)) > CONTEXT_LIMIT:
            raise StoragePayloadError('已采用前文与本章输入超过容量；完整正文不能由摘要替代，本次未发送模型请求。请减少不必要的作品资料或本章输入；若仍超限，需要后续长篇上下文方案，不会静默截断正文')
        return data

    def create_workspace_task(self, owner, project_id, chapter_id, kind, *, expected_revision, request_key, instruction='', review_id=None):
        if kind not in ('generate', 'review', 'revise'):
            raise StoragePayloadError('不支持的任务')
        if kind != 'revise' and (instruction or review_id):
            raise StoragePayloadError('修改意见与检查报告引用只用于明确发起的修改任务')
        _text(request_key, '请求标识', 120, True)
        _text(instruction, '修改意见', 4000)
        request = _json({'kind': kind, 'instruction': instruction, 'review_id': review_id, 'expected_revision': expected_revision})
        with self.transaction() as conn:
            project = self._nw_project(conn, owner, project_id)
            self._nw_chapter(conn, owner, project_id, chapter_id)
            old = conn.execute('SELECT * FROM novel_v2_tasks WHERE chapter_id=? AND request_key=?', (chapter_id, request_key)).fetchone()
            if old:
                if old['request_json'] != request:
                    raise NovelWorkspaceConflictError('同一请求标识不能提交不同任务')
                return self._nw_decode(old)
            self._nw_check_revision(project, expected_revision)
            if conn.execute("SELECT 1 FROM novel_v2_tasks WHERE chapter_id=? AND kind != 'extract_facts' AND status IN ('queued','running')", (chapter_id,)).fetchone():
                raise NovelWorkspaceConflictError('本章已有写作或检查任务，请等待或取消后再发起')
            data = self._nwt_input(conn, owner, project_id, chapter_id, kind, instruction, review_id)
            task_id = _id('task')
            conn.execute('INSERT INTO novel_v2_tasks(id, chapter_id, kind, input_json, request_key, request_json) VALUES (?,?,?,?,?,?)', (task_id, chapter_id, kind, _json(data), request_key, request))
            return self._nw_decode(self._nwt_row(conn, owner, task_id))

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
