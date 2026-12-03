"""Policy tests without a database and transaction tests using isolated SQLite."""
import unittest
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock, patch

from campus_lite.features.novel.workspace_context import build_task_input, revision_request, serialize_input
from campus_lite.features.novel.workspace_task_creation import CreateTaskCommand, CreateWorkspaceTask, StoredTaskRequest
from campus_lite.novel_workspace_errors import NovelWorkspaceConflictError, StoragePayloadError
from campus_lite.novel_workspace_models import ChapterPlanContent
from campus_lite.storage import Storage
from campus_lite.storage_parts.workspace_task_creation import SqliteTaskCreationRepository
from test_support import OfflineTestCase


class ContextPolicyTest(unittest.TestCase):
    def setUp(self):
        self.basis = [{'settings_revision': 1}]
        self.chapter = {'id': 'current', 'title': '本章', 'selected_plan_id': 'plan', 'candidate_plan_id': 'candidate',
                        'working_version_id': 'draft', 'accepted_version_id': 'accepted-current',
                        'acceptance_id': 'adopt-current', 'dependency_status': 'current'}
        prior = {'id': 'prior', 'chapter_order': 1, 'acceptance_id': 'adopt-prior', 'accepted_version_id': 'accepted-prior'}
        self.versions = {
            'accepted-prior': {'id': 'accepted-prior', 'title': '前章', 'body': '  完整前章\r\n保留结尾。  '},
            'draft': {'id': 'draft', 'title': '本章', 'body': '手写稿', 'plan_id': 'plan', 'basis': self.basis, 'source': 'manual', 'origin_id': 'draft'},
            'accepted-current': {'id': 'accepted-current', 'title': '采用本章', 'body': '已采用内容'},
        }
        self.reader = SimpleNamespace(chapter=self.chapter,
            basis=Mock(return_value=self.basis), prior_ready=Mock(return_value=True),
            prior_chapters=Mock(return_value=[prior]),
            version=Mock(side_effect=lambda chapter, version: self.versions[version]),
            confirmed_fact=Mock(return_value=None), has_facts=Mock(return_value=True),
            successful_revisions=Mock(return_value=[]), settings=Mock(return_value={'worldview': '书店'}),
            plan=Mock(return_value={'basis': self.basis, 'content': ChapterPlanContent(goal='本章目标', end_state='结束状态').model_dump()}))

    def test_context_keeps_exact_accepted_prose_and_labels_unconfirmed_facts(self):
        data = build_task_input(self.reader, 'generate')
        self.assertEqual(data['previous'], [{'chapter_order': 1, 'version_id': 'accepted-prior', 'title': '前章',
            'accepted_body': '  完整前章\r\n保留结尾。  ', 'facts_omitted_reason': 'unconfirmed'}])
        self.reader.version.assert_called_once_with('prior', 'accepted-prior')
        self.assertNotIn('body', data)  # Current working prose is not a generation prerequisite.

    def test_budget_discards_only_auxiliary_facts_and_rejects_if_prose_still_does_not_fit(self):
        self.reader.confirmed_fact.return_value = {'id': 'fact', 'basis': self.basis, 'content': {'facts': ['辅助事实' * 1000]}}
        with patch('campus_lite.features.novel.workspace_context.CONTEXT_LIMIT', 2000):
            data = build_task_input(self.reader, 'generate')
        self.assertEqual(data['previous'][0]['accepted_body'], self.versions['accepted-prior']['body'])
        self.assertEqual(data['previous'][0]['facts_omitted_reason'], 'capacity')
        self.assertNotIn('facts', data['previous'][0])
        self.assertIn('facts', self.reader.confirmed_fact.return_value['content'])
        with patch('campus_lite.features.novel.workspace_context.CONTEXT_LIMIT', 1), self.assertRaisesRegex(StoragePayloadError, '完整正文不能由摘要替代'):
            build_task_input(self.reader, 'generate')

    def test_revision_lineage_cycle_stops_without_borrowing_an_unrelated_task(self):
        self.reader.successful_revisions.return_value = [{'result': {'version_id': 'unrelated'}, 'input': {'instruction': '不能串用'}}]
        self.assertIsNone(revision_request(self.reader, self.versions['draft'], self.basis))
        self.reader.version.assert_called_once_with('current', 'draft')

    def test_fact_input_uses_adopted_body_and_never_reads_plan_or_working_draft(self):
        self.reader.plan.side_effect = AssertionError('facts must not read plan')
        self.reader.prior_chapters.side_effect = AssertionError('facts must not include prior prose')
        data = build_task_input(self.reader, 'extract_facts')
        self.assertEqual(data['body'], '已采用内容')
        self.assertIsNone(data['plan_id'])
        self.reader.version.assert_called_once_with('current', 'accepted-current')


class TaskCreationPolicyTest(unittest.TestCase):
    def setUp(self):
        self.command = CreateTaskCommand('owner', 'project', 'chapter', 'generate', 3, 'key')
        self.tx = SimpleNamespace(revision=3, find_request=Mock(return_value=None),
                                  has_active_task=Mock(return_value=False), enqueue=Mock())

        @contextmanager
        def transaction(owner, project, chapter):
            self.assertEqual((owner, project, chapter), ('owner', 'project', 'chapter'))
            yield self.tx

        self.use_case = CreateWorkspaceTask(SimpleNamespace(transaction=transaction))

    def test_replay_returns_frozen_task_before_rechecking_revision_active_task_or_context(self):
        request = serialize_input({'kind': 'generate', 'instruction': '', 'review_id': None, 'expected_revision': 3})
        original = {'id': 'old-task', 'input': {'basis': ['frozen']}}
        self.tx.find_request.return_value = StoredTaskRequest(request, original)
        self.tx.revision = 9
        self.assertEqual(self.use_case.execute(self.command), original)
        self.tx.has_active_task.assert_not_called()
        self.tx.enqueue.assert_not_called()
        with self.assertRaisesRegex(NovelWorkspaceConflictError, '同一请求'):
            self.use_case.execute(replace(self.command, expected_revision=9))

    def test_active_task_stale_revision_and_invalid_parameters_never_enqueue(self):
        self.tx.has_active_task.return_value = True
        with self.assertRaisesRegex(NovelWorkspaceConflictError, '已有'):
            self.use_case.execute(self.command)
        with self.assertRaisesRegex(NovelWorkspaceConflictError, '作品已经变化'):
            self.use_case.execute(replace(self.command, expected_revision=1))
        for change in ({'kind': 'unknown'}, {'instruction': 'unexpected'}, {'request_key': ''}, {'kind': 'revise', 'instruction': '字' * 4001}):
            with self.subTest(change=change), self.assertRaises(StoragePayloadError):
                self.use_case.execute(replace(self.command, **change))
        self.tx.enqueue.assert_not_called()


class TaskCreationStorageTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.store = Storage(self.test_root / 'task.db')
        self.owner, _ = self.store.resolve_visitor('author')
        self.pid = self.store.create_novel_workspace(self.owner, '作品')['id']
        self.cid = self.store.create_novel_workspace_chapter(self.owner, self.pid, '第一章', expected_revision=0)['chapter_id']
        plan = self.store.save_novel_workspace_plan(self.owner, self.pid, self.cid, {'goal': '目标', 'end_state': '完成'}, expected_revision=1)['plan_id']
        self.store.select_novel_workspace_plan(self.owner, self.pid, self.cid, plan, expected_revision=2)
        self.command = CreateTaskCommand(self.owner, self.pid, self.cid, 'generate', 3, 'one')

    def concurrent(self, commands):
        stores = [Storage(self.store.db_path) for _ in commands]
        barrier = Barrier(len(commands))

        def run(pair):
            storage, command = pair
            barrier.wait(timeout=5)
            try:
                return CreateWorkspaceTask(SqliteTaskCreationRepository(storage)).execute(command)
            except NovelWorkspaceConflictError as error:
                return error

        with ThreadPoolExecutor(max_workers=len(commands)) as pool:
            return list(pool.map(run, zip(stores, commands)))

    def test_same_request_across_connections_creates_exactly_one_frozen_task(self):
        first, second = self.concurrent([self.command, self.command])
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(first['input'], second['input'])
        self.assertEqual(len(self.store.workspace_activity(self.owner, self.pid, self.cid)['tasks']), 1)

    def test_different_requests_across_connections_admit_only_one_active_task(self):
        results = self.concurrent([self.command, replace(self.command, request_key='two')])
        self.assertEqual(sum(isinstance(r, NovelWorkspaceConflictError) for r in results), 1)
        self.assertEqual(len(self.store.workspace_activity(self.owner, self.pid, self.cid)['tasks']), 1)

    def test_saved_snapshot_is_unchanged_after_project_edit_and_old_task_cannot_start(self):
        task = CreateWorkspaceTask(SqliteTaskCreationRepository(self.store)).execute(self.command)
        project = self.store.get_novel_workspace(self.owner, self.pid)
        self.store.update_novel_workspace(self.owner, self.pid, project['title'], {**project['settings'], 'worldview': 'changed'}, expected_revision=project['revision'])
        self.assertEqual(self.store.workspace_task(self.owner, task['id'])['input'], task['input'])
        self.assertIsNone(self.store.claim_workspace_task(self.owner, task['id']))
        self.assertEqual(self.store.workspace_task(self.owner, task['id'])['status'], 'superseded')
