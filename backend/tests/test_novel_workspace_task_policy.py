"""Dependency policy and atomic task publication against independent connections."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from campus_lite.features.novel.workspace_task_policy import (
    task_input_current, review_stale, fact_stale, facts_retryable,
)
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class TaskPolicyTest(TestCase):
    def setUp(self):
        self.basis = [{'settings_revision': 2}]
        self.head = {'selected_plan_id': 'plan', 'candidate_plan_id': 'candidate',
                     'working_version_id': 'draft', 'acceptance_id': 'accepted', 'dependency_status': 'current'}
        self.data = {'basis': deepcopy(self.basis), 'plan_id': 'plan',
                     'candidate_plan_id': 'candidate', 'working_version_id': 'draft'}

    def test_model_tasks_require_each_frozen_head_and_prior_basis(self):
        for kind in ('generate', 'review', 'revise'):
            self.assertTrue(task_input_current(kind, self.data, None, self.head, self.basis, True))
            for field in ('selected_plan_id', 'candidate_plan_id', 'working_version_id'):
                with self.subTest(kind=kind, field=field):
                    self.assertFalse(task_input_current(kind, self.data, None,
                        {**self.head, field: 'changed'}, self.basis, True))
            self.assertFalse(task_input_current(kind, self.data, None, self.head, [], True))
            self.assertFalse(task_input_current(kind, self.data, None, self.head, self.basis, False))

    def test_extraction_depends_on_adoption_not_unadopted_edits(self):
        data = {'basis': self.basis}  # No plan or working-version keys are needed.
        changed = {**self.head, 'selected_plan_id': None, 'candidate_plan_id': 'new', 'working_version_id': 'new'}
        self.assertTrue(task_input_current('extract_facts', data, 'accepted', changed, self.basis, True))
        for field, value in [('acceptance_id', 'new'), ('dependency_status', 'stale')]:
            self.assertFalse(task_input_current('extract_facts', data, 'accepted',
                {**self.head, field: value}, self.basis, True))
        self.assertFalse(task_input_current('extract_facts', data, 'accepted', self.head, [], True))
        self.assertFalse(task_input_current('extract_facts', data, 'accepted', self.head, self.basis, False))

    def test_review_freshness_tracks_saved_text_and_selected_plan(self):
        review = {'version_id': 'draft', 'plan_id': 'plan', 'basis': self.basis}
        self.assertFalse(review_stale(review, self.head, self.basis, True))
        self.assertFalse(review_stale(review, {**self.head, 'candidate_plan_id': 'new'}, self.basis, True))
        for field in ('working_version_id', 'selected_plan_id'):
            self.assertTrue(review_stale(review, {**self.head, field: None}, self.basis, True))
        self.assertTrue(review_stale(review, self.head, [], True))
        self.assertTrue(review_stale(review, self.head, self.basis, False))

    def test_facts_require_latest_snapshot_current_adoption_and_basis(self):
        fact = {'id': 'fact', 'acceptance_id': 'accepted', 'basis': self.basis}
        self.assertFalse(fact_stale(fact, 'fact', self.head, self.basis))
        self.assertTrue(fact_stale(fact, 'new', self.head, self.basis))
        self.assertTrue(fact_stale(fact, 'fact', self.head, []))
        for field, value in [('acceptance_id', 'new'), ('dependency_status', 'stale')]:
            self.assertTrue(fact_stale(fact, 'fact', {**self.head, field: value}, self.basis))

    def test_retry_never_requeues_active_or_successful_extraction(self):
        for status in ('queued', 'running', 'succeeded'):
            self.assertFalse(facts_retryable(status))
        for status in ('failed', 'cancelled', 'interrupted', 'superseded'):
            self.assertTrue(facts_retryable(status))


class TaskTransactionTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.store = Storage(self.test_root / 'tasks.db')
        self.owner, _ = self.store.resolve_visitor('author')
        self.pid = self.store.create_novel_workspace(self.owner, '作品')['id']
        self.cid = self.store.create_novel_workspace_chapter(self.owner, self.pid, '第一章', expected_revision=0)['chapter_id']
        plan = self.store.save_novel_workspace_plan(self.owner, self.pid, self.cid,
                    {'goal': '预约', 'end_state': '约好'}, expected_revision=1)
        self.store.select_novel_workspace_plan(self.owner, self.pid, self.cid, plan['plan_id'], expected_revision=plan['revision'])
        self.revision = self.store.get_novel_workspace(self.owner, self.pid)['revision']
        self.task = self.store.create_workspace_task(self.owner, self.pid, self.cid, 'generate',
                    expected_revision=self.revision, request_key='task')['id']
        self.store.claim_workspace_task(self.owner, self.task)
        self.other = Storage(self.store.db_path)

    def test_cancel_committed_by_another_connection_blocks_publication(self):
        self.other.stop_workspace_task(self.owner, self.task)
        self.assertFalse(self.store.publish_workspace_task(self.owner, self.task, {'body': '迟到正文'}))
        self.assertEqual(self.store.workspace_task(self.owner, self.task)['status'], 'cancelled')
        self.assertEqual(self.store.list_novel_workspace_history(self.owner, self.pid, self.cid)['versions'], [])
        self.assertEqual(self.store.get_novel_workspace(self.owner, self.pid)['revision'], self.revision)

    def test_successful_publication_survives_late_cancel_and_duplicate_publish(self):
        self.assertTrue(self.other.publish_workspace_task(self.owner, self.task, {'body': '完整正文'}))
        before = self.store.workspace_task(self.owner, self.task)
        self.assertEqual(self.store.stop_workspace_task(self.owner, self.task), before)
        self.assertFalse(self.store.publish_workspace_task(self.owner, self.task, {'body': '重复正文'}))
        versions = self.store.list_novel_workspace_history(self.owner, self.pid, self.cid)['versions']
        self.assertEqual([v['body'] for v in versions], ['完整正文'])
        self.assertEqual(self.store.get_novel_workspace(self.owner, self.pid)['revision'], self.revision + 1)

    def test_activity_reads_one_snapshot_when_another_connection_publishes(self):
        # WAL is enabled only in this temporary fixture to allow the interleaved
        # writer to commit while a read snapshot remains open.
        with self.store.connect() as conn:
            conn.execute('PRAGMA journal_mode=WAL')
        before = self.store.workspace_activity(self.owner, self.pid, self.cid)
        basis = self.store._nw_basis

        def publish_between_reads(conn, chapter):
            self.assertTrue(self.other.publish_workspace_task(self.owner, self.task, {'body': '完整正文'}))
            return basis(conn, chapter)

        with patch.object(self.store, '_nw_basis', side_effect=publish_between_reads):
            during = self.store.workspace_activity(self.owner, self.pid, self.cid)
        self.assertEqual(during, before)
        after = self.store.workspace_activity(self.owner, self.pid, self.cid)
        self.assertEqual(after['tasks'][0]['status'], 'succeeded')
        self.assertEqual(after['working_version_id'], after['tasks'][0]['result']['version_id'])
