"""Build frozen task inputs from explicit author choices, without SQL or model calls."""
from __future__ import annotations

import json
from typing import Any, Mapping, Protocol

from ...novel_workspace_errors import NovelWorkspaceConflictError, StoragePayloadError
from ...novel_workspace_models import plan_ready

CONTEXT_LIMIT = 60000  # Character budget for serialized input; never truncate accepted prose.
Record = Mapping[str, Any]
Snapshot = dict[str, Any]


def serialize_input(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class TaskInputReader(Protocol):
    chapter: Record

    def settings(self) -> Snapshot: ...
    def basis(self, chapter: Record) -> list[Snapshot]: ...
    def prior_ready(self) -> bool: ...
    def prior_chapters(self) -> list[Record]: ...
    def version(self, chapter_id: str, version_id: str) -> Record: ...
    def plan(self, plan_id: str) -> Record: ...
    def review(self, review_id: str | None) -> Record: ...
    def confirmed_fact(self, acceptance_id: str) -> Record | None: ...
    def has_facts(self, acceptance_id: str) -> bool: ...
    def successful_revisions(self) -> list[Record]: ...


def context_sources(data):
    """Describe this task's frozen inputs, including older summary-only tasks."""
    return [{'chapter_order': entry['chapter_order'], 'title': entry['title'],
             'version_id': entry['version_id'], 'has_body': 'accepted_body' in entry,
             'body_characters': len(entry.get('accepted_body', '')),
             'has_facts': 'facts' in entry, 'fact_count': len(entry.get('facts', {}).get('facts', [])),
             'fact_snapshot_id': entry.get('fact_snapshot_id'),
             'facts_omitted_reason': entry.get('facts_omitted_reason', '')}
            for entry in data.get('previous', [])]


def accepted_context(reader: TaskInputReader) -> list[Snapshot]:
    if not reader.prior_ready():
        raise NovelWorkspaceConflictError('前文尚未连续采用或需要复核，请先处理前文')
    context = []
    for prior in reader.prior_chapters():
        # Only explicit author corrections/confirmations become auxiliary memory.
        # Historical model snapshots retain their contents but are not silently confirmed.
        fact = reader.confirmed_fact(prior['acceptance_id'])
        version = reader.version(prior['id'], prior['accepted_version_id'])
        entry = {'chapter_order': prior['chapter_order'], 'version_id': version['id'], 'title': version['title'],
                 'accepted_body': version['body']}
        if fact and fact['basis'] == reader.basis(prior):
            entry['facts'] = fact['content']
            entry['fact_snapshot_id'] = fact['id']
        elif reader.has_facts(prior['acceptance_id']):
            entry['facts_omitted_reason'] = 'unconfirmed'
        context.append(entry)
    return context


def revision_request(reader: TaskInputReader, version: Record, basis: list[Snapshot]) -> Snapshot | None:
    """Follow explicit version lineage, never the latest unrelated task.

    Manual saves/restores preserve provenance. A fresh generation, changed
    plan/basis, or historical version without provenance ends the chain.
    """
    chapter = reader.chapter
    tasks = {row['result'].get('version_id'): row for row in reader.successful_revisions()}
    seen = set()
    while version and version['id'] not in seen:
        seen.add(version['id'])
        if version['plan_id'] != chapter['selected_plan_id'] or version['basis'] != basis:
            return None
        task = tasks.get(version['id'])
        if task:
            original = task['input']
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
        version = reader.version(chapter['id'], version['origin_id'])
    return None


def build_task_input(reader: TaskInputReader, kind: str, instruction: str = '', review_id: str | None = None) -> Snapshot:
    chapter = reader.chapter
    chapter_id = chapter['id']
    basis = reader.basis(chapter)
    if kind == 'extract_facts':
        if not chapter['acceptance_id'] or chapter['dependency_status'] != 'current' or not reader.prior_ready():
            raise NovelWorkspaceConflictError('本章尚未采用或前文依据需要复核')
        version = reader.version(chapter_id, chapter['accepted_version_id'])
        return {'version_id': version['id'], 'acceptance_id': chapter['acceptance_id'], 'basis': basis,
                'body': version['body'], 'plan_id': None, 'title': version['title']}
    plan_id = chapter['selected_plan_id']
    if not plan_id:
        raise StoragePayloadError('请先保存并采用章节计划，明确本章完成条件')
    plan = reader.plan(plan_id)
    if plan['basis'] != basis:
        raise NovelWorkspaceConflictError('计划依据已变化，请核对并重新保存、采用计划')
    content = plan['content']
    if not plan_ready(content):
        raise StoragePayloadError('请填写创作目标和完整的完成条件；旧计划需填写结束状态')
    if content['material_refs']:
        raise StoragePayloadError('本阶段尚未接入素材快照，请先清除未解析的素材引用，避免静默跳过')
    previous = accepted_context(reader)
    data = {'basis': basis, 'plan_id': plan_id, 'plan': content,
            'working_version_id': chapter['working_version_id'], 'candidate_plan_id': chapter['candidate_plan_id'],
            'settings': reader.settings(), 'previous': previous, 'context_policy': 'accepted_body_v1',
            'title': chapter['title'], 'instruction': instruction, 'review_id': review_id}
    if kind in ('review', 'revise'):
        if not chapter['working_version_id']:
            raise StoragePayloadError('请先保存正文')
        version = reader.version(chapter_id, chapter['working_version_id'])
        if not version['body'].strip():
            raise StoragePayloadError('空正文不能检查或修改')
        if version['basis'] != basis:
            raise NovelWorkspaceConflictError('正文依据已过期，请核对后重新保存')
        data.update(body=version['body'], title=version['title'], version_id=version['id'])
        provenance = revision_request(reader, version, basis)
        if provenance:
            data['revision_request'] = provenance
        if kind == 'revise':
            review = reader.review(review_id)
            if review['version_id'] != version['id'] or review['plan_id'] != plan_id or review['basis'] != basis:
                raise NovelWorkspaceConflictError('检查报告与当前正文、计划或前文不匹配，请重新检查')
            data['review'] = review['content']
    if len(serialize_input(data)) > CONTEXT_LIMIT:
        # Summaries are optional aids. Never make room by deleting story evidence.
        for entry in previous:
            if 'facts' in entry:
                entry.pop('facts')
                entry.pop('fact_snapshot_id', None)
                entry['facts_omitted_reason'] = 'capacity'
    if len(serialize_input(data)) > CONTEXT_LIMIT:
        raise StoragePayloadError('已采用前文与本章输入超过容量；完整正文不能由摘要替代，本次未发送模型请求。请减少不必要的作品资料或本章输入；若仍超限，需要后续长篇上下文方案，不会静默截断正文')
    return data
