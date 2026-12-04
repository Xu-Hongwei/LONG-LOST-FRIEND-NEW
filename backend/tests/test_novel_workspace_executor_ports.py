"""Orchestration contracts without SQLite or a provider connection."""
import asyncio
import unittest

from campus_lite.features.novel.workspace_execution import WorkspaceExecutor
from test_support import OfflineTestCase


class TaskStore:
    def __init__(self):
        self.task = {'kind': 'extract_facts', 'input': {'body': '已经预约。'}}
        self.status = 'queued'
        self.steps = []
        self.published = []
        self.error = None
        self.partial = None
        self.allow_step = True

    def claim_workspace_task(self, owner, task_id):
        if self.status != 'queued':
            return None
        self.status = 'running'
        return self.task

    def workspace_task_step(self, owner, task_id, step):
        self.steps.append(step)
        return self.allow_step and self.status == 'running'

    def publish_workspace_task(self, owner, task_id, content):
        if self.status != 'running':
            return False
        self.published.append(content)
        self.status = 'succeeded'
        return True

    def stop_workspace_task(self, owner, task_id, status='cancelled', error=None, partial=None):
        if owner != 'author':
            raise PermissionError('foreign owner')
        if self.status in ('queued', 'running'):
            self.status, self.error, self.partial = status, error, partial
        return {'status': self.status}

    def interrupt_workspace_tasks(self):
        if self.status in ('queued', 'running'):
            self.status = 'interrupted'


class Model:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []
        self.before_answer = lambda: None

    def configured(self):
        return True

    async def chat_complete(self, messages, **options):
        self.calls.append((messages, options))
        self.before_answer()
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class ExecutorPortTest(OfflineTestCase, unittest.IsolatedAsyncioTestCase):
    async def test_unclaimed_or_invalidated_task_never_calls_provider(self):
        for status, allowed in [('succeeded', True), ('queued', False)]:
            store, model = TaskStore(), Model()
            store.status, store.allow_step = status, allowed
            await WorkspaceExecutor(store, model).execute('author', 'task')
            self.assertEqual(model.calls, [])
            self.assertEqual(store.published, [])

    async def test_valid_result_publishes_through_minimal_port(self):
        store, model = TaskStore(), Model('{"facts":[]}')
        await WorkspaceExecutor(store, model).execute('author', 'task')
        self.assertEqual(store.status, 'succeeded')
        self.assertEqual(store.published[0]['facts'], [])
        self.assertEqual(len(model.calls), 1)
        self.assertTrue(model.calls[0][1]['require_complete'])
        self.assertEqual(model.calls[0][1]['response_format'], {'type': 'json_object'})

    async def test_late_result_cannot_override_store_invalidation(self):
        store, model = TaskStore(), Model('{"facts":[]}')
        model.before_answer = lambda: setattr(store, 'status', 'superseded')
        await WorkspaceExecutor(store, model).execute('author', 'task')
        self.assertEqual(store.status, 'superseded')
        self.assertEqual(store.published, [])

    async def test_invalid_result_repairs_at_most_once(self):
        store, model = TaskStore(), Model('{}', '{}')
        await WorkspaceExecutor(store, model).execute('author', 'task')
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(len(store.steps), 2)
        self.assertEqual(store.error['code'], 'invalid_result')
        self.assertEqual(store.published, [])

    async def test_provider_error_does_not_persist_sensitive_exception(self):
        store, model = TaskStore(), Model(RuntimeError('secret-header-example'))
        await WorkspaceExecutor(store, model).execute('author', 'task')
        self.assertEqual(store.error['code'], 'provider_error')
        self.assertNotIn('secret-header-example', str(store.error))
        self.assertEqual(store.published, [])

    async def test_cancel_checks_owner_before_cancelling_local_future(self):
        store = TaskStore()
        executor = WorkspaceExecutor(store, Model())
        future = asyncio.create_task(asyncio.Event().wait())
        executor.running['task'] = future
        try:
            with self.assertRaises(PermissionError):
                executor.cancel('other', 'task')
            self.assertFalse(future.cancelling())
            self.assertEqual(executor.cancel('author', 'task'), {'status': 'cancelled'})
            self.assertTrue(future.cancelling())
            # A late interruption cannot replace the explicit cancellation.
            store.stop_workspace_task('author', 'task', 'interrupted')
            self.assertEqual(store.status, 'cancelled')
        finally:
            future.cancel()
            await asyncio.gather(future, return_exceptions=True)
