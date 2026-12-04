"""M3 boundaries, failures and dependency propagation; no real network calls."""
import asyncio
import json
import unittest
from pathlib import Path

from campus_lite.storage import Storage
from campus_lite.storage_parts.common import StoragePayloadError
from campus_lite.storage_parts.novel_workspace import NovelWorkspaceConflictError, NovelWorkspaceNotFoundError
from campus_lite.features.novel.workspace_execution import WorkspaceExecutor, messages_for, parse_result, parse_model_result, source_quote, evidence_sources, review_targets
from campus_lite.features.novel.workspace_execution import parse_repaired_result, fact_repair_scope, FactRepairRegressionError
from campus_lite.features.novel.workspace_execution import task_review_targets
from campus_lite.llm_parts.chat import IncompleteCompletionError
from test_support import OfflineTestCase

BODY = '林遥拨通了电话。管理员说：“明天十点带身份证和旧信来。”林遥答应了。她怀疑旧信与父亲有关。'


class FakeModel:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []
        self.options = []
        self.gate = None

    def configured(self):
        return True

    async def chat_complete(self, messages, **kwargs):
        self.calls.append(messages)
        self.options.append(kwargs)
        if self.gate:
            await self.gate.wait()
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def report(verdict='passed'):
    return json.dumps({'checks': [{'id': key, 'verdict': verdict, 'explanation': '正文已约好时间和材料',
                                   'evidence_ids': ['p1'], 'suggestion': ''}
                                  for key in ('goal', 'end_state', 'continuity', 'clue_consistency')]}, ensure_ascii=False)


def facts(references=True):
    if references:
        value = json.loads(facts(False))
        for fact in value['facts']:
            fact.pop('evidence')
            fact['evidence_id'] = 'p1'
        return json.dumps(value, ensure_ascii=False)
    return json.dumps({'facts': [
        {'category': 'event', 'subject': '', 'statement': '约好明天十点到访', 'evidence': '明天十点带身份证和旧信来。'},
        {'category': 'knowledge', 'subject': '林遥', 'statement': '她怀疑旧信与父亲有关，尚未证实', 'evidence': '她怀疑旧信与父亲有关。'}]}, ensure_ascii=False)


class WorkspaceExecutionTest(OfflineTestCase, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.s = Storage(self.test_root / 'workspace.db')
        self.owner, _ = self.s.resolve_visitor('author')
        self.other, _ = self.s.resolve_visitor('other')
        self.pid = self.s.create_novel_workspace(self.owner, '预约')['id']
        self.cid = self.s.create_novel_workspace_chapter(self.owner, self.pid, '第一章', expected_revision=0)['chapter_id']
        self.plan()
        self.counter = 0

    def project(self):
        return self.s.get_novel_workspace(self.owner, self.pid)

    def chapter(self):
        return next(c for c in self.project()['chapters'] if c['id'] == self.cid)

    def plan(self, goal='完成预约', end='约好时间和所需材料'):
        r = self.s.save_novel_workspace_plan(self.owner, self.pid, self.cid, {'goal': goal, 'end_state': end}, expected_revision=self.project()['revision'])
        self.s.select_novel_workspace_plan(self.owner, self.pid, self.cid, r['plan_id'], expected_revision=r['revision'])

    def save(self, body=BODY):
        return self.s.save_novel_workspace_text(self.owner, self.pid, self.cid, '第一章', body, expected_revision=self.project()['revision'])['version_id']

    def task(self, kind='generate', **extra):
        self.counter += 1
        return self.s.create_workspace_task(self.owner, self.pid, self.cid, kind, expected_revision=self.project()['revision'], request_key=str(self.counter), **extra)

    def adopt(self):
        c = self.chapter()
        return self.s.accept_novel_workspace_text(self.owner, self.pid, self.cid, c['working_version_id'], plan_id=c['selected_plan_id'], expected_revision=self.project()['revision'], request_key=str(self.project()['revision']))

    def activity(self):
        return self.s.workspace_activity(self.owner, self.pid, self.cid)

    async def execute(self, task, *answers):
        llm = FakeModel(*answers)
        await WorkspaceExecutor(self.s, llm).execute(self.owner, task['id'])
        return llm

    async def test_explicit_generate_review_revise_adopt_facts(self):
        plan_id = self.chapter()['selected_plan_id']
        generation = self.task()
        llm = await self.execute(generation, BODY)
        self.assertEqual(len(llm.calls), 1)
        self.assertIsNone(llm.options[0]['response_format'])
        self.assertIsNone(self.chapter()['accepted_version_id'])
        self.assertEqual(self.chapter()['selected_plan_id'], plan_id)
        generated = self.chapter()['working_version_id']
        reviewed = await self.execute(self.task('review'), report('needs_changes'))
        self.assertEqual(reviewed.options[0]['response_format'], {'type': 'json_object'})
        review = self.activity()['reviews'][0]
        self.assertEqual(self.chapter()['working_version_id'], generated)
        revised = await self.execute(self.task('revise', review_id=review['id'], instruction='保留电话内容'), BODY + '她记下了时间。')
        self.assertIsNone(revised.options[0]['response_format'])
        self.assertTrue(self.activity()['reviews'][0]['stale'])
        adoption = self.adopt()
        extracted = await self.execute({'id': adoption['task_id']}, facts())
        self.assertEqual(extracted.options[0]['response_format'], {'type': 'json_object'})
        self.assertEqual(self.activity()['facts'][0]['version_id'], self.chapter()['accepted_version_id'])
        self.assertEqual(len(self.project()['chapters']), 1)
        self.assertEqual(self.chapter()['selected_plan_id'], plan_id)

    async def test_plan_change_and_edit_during_generation_never_overwrite(self):
        for action in ('plan', 'text'):
            llm = FakeModel('旧输出'); llm.gate = asyncio.Event()
            task = self.task(); execution = asyncio.create_task(WorkspaceExecutor(self.s, llm).execute(self.owner, task['id']))
            await asyncio.sleep(0)
            if action == 'plan':
                self.plan(goal='新的目标')
            else:
                self.save('作者刚保存的正文')
            before = self.chapter()['working_version_id']
            llm.gate.set(); await execution
            self.assertEqual(self.chapter()['working_version_id'], before)
            self.assertEqual(self.s.workspace_task(self.owner, task['id'])['status'], 'superseded')

    async def make_author_revision(self, instruction='只收好索引纸，不开始填写申请。'):
        self.save('她拿到了索引纸。')
        await self.execute(self.task('review'), report())
        review = self.activity()['reviews'][0]
        task = self.task('revise', review_id=review['id'], instruction=instruction)
        await self.execute(task, '她收好索引纸，却又拿出申请表开始填写。')
        return task, self.chapter()['working_version_id']

    async def test_revision_review_freezes_author_request_and_cannot_omit_its_verdict(self):
        revision, version_id = await self.make_author_revision()
        task = self.task('review'); data = task['input']
        self.assertEqual(data['revision_request']['task_id'], revision['id'])
        self.assertEqual(data['revision_request']['original_body'], '她拿到了索引纸。')
        self.assertEqual(data['version_id'], version_id)
        self.assertEqual(task_review_targets(data)[-1]['id'], 'revision:author')
        payload = json.loads(messages_for('review', data)[1]['content'])
        self.assertEqual(payload['revision_request'], data['revision_request'])
        with self.assertRaisesRegex(ValueError, '完整'):
            parse_model_result(report(), 'review', data)
        value = json.loads(report())
        value['checks'].append({'id':'revision:author','verdict':'passed','explanation':'已核对','evidence_ids':[],'suggestion':''})
        with self.assertRaisesRegex(ValueError, 'revision:author'):
            parse_model_result(json.dumps(value), 'review', data)
        value['checks'][-1].update(verdict='unavailable', explanation='停止位置含义需要作者确认', evidence_ids=['p1'])
        await self.execute(task, json.dumps(value))
        stored = self.activity()['reviews'][0]['content']
        self.assertEqual(stored['status'], 'unavailable')
        self.assertEqual(stored['targets'][-1]['text'], data['revision_request']['instruction'])

    async def test_revision_request_follows_manual_and_restore_lineage_but_not_new_plan_or_generation(self):
        revision, revised = await self.make_author_revision()
        manual = self.save('她收好索引纸，决定明日再来。')
        self.assertEqual(self.chapter()['working_version']['origin_id'], revised)
        task = self.task('review')
        self.assertEqual(task['input']['revision_request']['task_id'], revision['id'])
        self.s.stop_workspace_task(self.owner, task['id'])
        self.s.restore_novel_workspace_text(self.owner, self.pid, self.cid, revised, expected_revision=self.project()['revision'])
        task = self.task('review')
        self.assertEqual(task['input']['revision_request']['task_id'], revision['id'])
        self.s.stop_workspace_task(self.owner, task['id'])
        self.plan(goal='新的创作目标')
        self.save('新的计划和正文。')
        task = self.task('review')
        self.assertNotIn('revision_request', task['input'])
        self.s.stop_workspace_task(self.owner, task['id'])
        await self.execute(self.task('generate'), '重新生成的正文。')
        task = self.task('review')
        self.assertNotIn('revision_request', task['input'])

    async def test_revision_without_new_instruction_keeps_existing_request_and_restore_does_not_use_latest_task(self):
        first, first_version = await self.make_author_revision()
        task = self.task('review')
        checks = json.loads(report())['checks']
        checks.append({'id':'revision:author','verdict':'needs_changes','explanation':'仍然开始填写','evidence_ids':['p1'],'suggestion':'删去填写动作'})
        await self.execute(task, json.dumps({'checks': checks}))
        review = self.activity()['reviews'][0]
        second = self.task('revise', review_id=review['id'], instruction='')
        await self.execute(second, '她收好了索引纸。')
        task = self.task('review')
        self.assertEqual(task['input']['revision_request']['task_id'], first['id'])
        self.s.stop_workspace_task(self.owner, task['id'])
        # An explicit restore to the pre-revision input must not pick a newer request.
        self.s.restore_novel_workspace_text(self.owner,self.pid,self.cid,first['input']['version_id'],expected_revision=self.project()['revision'])
        self.assertNotIn('revision_request', self.task('review')['input'])

    async def test_cancel_ignores_late_result_and_has_no_content_side_effect(self):
        llm = FakeModel(BODY); llm.gate = asyncio.Event()
        task = self.task(); executor = WorkspaceExecutor(self.s, llm)
        running = asyncio.create_task(executor.execute(self.owner, task['id']))
        await asyncio.sleep(0)
        self.s.stop_workspace_task(self.owner, task['id'])
        llm.gate.set(); await running
        self.assertEqual(self.s.workspace_task(self.owner, task['id'])['status'], 'cancelled')
        self.assertIsNone(self.chapter()['working_version_id'])

    async def test_idempotency_ownership_and_restart(self):
        revision = self.project()['revision']; task = self.task()
        again = self.s.create_workspace_task(self.owner, self.pid, self.cid, 'generate', expected_revision=revision, request_key='1')
        self.assertEqual(task['id'], again['id'])
        with self.assertRaises(NovelWorkspaceConflictError):
            self.s.create_workspace_task(self.owner, self.pid, self.cid, 'review', expected_revision=revision, request_key='1')
        with self.assertRaises(NovelWorkspaceNotFoundError):
            self.s.workspace_task(self.other, task['id'])
        with self.assertRaises(NovelWorkspaceNotFoundError):
            self.s.stop_workspace_task(self.other, task['id'])
        self.s.claim_workspace_task(self.owner, task['id'])
        reopened = Storage(self.s.db_path)
        reopened.interrupt_workspace_tasks()
        self.assertEqual(reopened.workspace_task(self.owner, task['id'])['status'], 'interrupted')
        llm = await self.execute(task, BODY)
        self.assertEqual(len(llm.calls), 0)

    async def test_malformed_review_repairs_once_then_stays_unavailable(self):
        self.save(); task = self.task('review')
        llm = await self.execute(task, '{}', '{}')
        self.assertEqual(len(llm.calls), 2)
        self.assertTrue(all(options['response_format'] == {'type': 'json_object'} for options in llm.options))
        self.assertEqual(self.s.workspace_task(self.owner, task['id'])['error']['code'], 'invalid_result')
        self.assertEqual(self.activity()['reviews'], [])
        self.assertEqual(self.chapter()['working_version']['body'], BODY)
        # A review failure never prevents an explicit author adoption.
        self.assertTrue(self.adopt()['active'])

    async def test_fact_failure_retry_does_not_rewrite_or_read_plan(self):
        self.save(); adoption = self.adopt(); task = {'id': adoption['task_id']}
        llm = await self.execute(task, RuntimeError('private provider url and credential'))
        saved = self.s.workspace_task(self.owner, task['id'])
        self.assertNotIn('private', json.dumps(saved))
        self.assertEqual(self.chapter()['accepted_version_id'], adoption['version_id'])
        retried = self.s.retry_workspace_facts(self.owner, self.pid, self.cid, expected_revision=self.project()['revision'])
        self.assertEqual(retried['id'], task['id'])
        llm = await self.execute(retried, facts())
        self.assertEqual(set(json.loads(llm.calls[0][1]['content'])), {'sources'})
        self.assertEqual(self.s.workspace_task(self.owner, task['id'])['attempts'], 2)
        self.assertEqual(len(self.activity()['facts']), 1)

    async def test_old_acceptance_result_cannot_become_current_fact(self):
        self.save(); adopted = self.adopt()
        llm = FakeModel(facts()); llm.gate = asyncio.Event()
        execution = asyncio.create_task(WorkspaceExecutor(self.s, llm).execute(self.owner, adopted['task_id']))
        await asyncio.sleep(0)
        self.save(BODY + '新版本'); current = self.adopt()
        llm.gate.set(); await execution
        self.assertEqual(self.activity()['facts'], [])
        self.assertNotEqual(current['acceptance_id'], adopted['acceptance_id'])

    async def test_previous_context_keeps_accepted_body_with_facts_never_draft_or_boundary(self):
        first = self.cid
        self.save(); adopted = self.adopt()
        self.save('不应进入前文的试改')
        self.cid = self.s.create_novel_workspace_chapter(self.owner, self.pid, '第二章', expected_revision=self.project()['revision'])['chapter_id']
        self.plan('进入档案馆', '找到值班员')
        task = self.task()
        previous = task['input']['previous']
        self.assertEqual(previous[0]['accepted_body'], BODY)
        self.assertNotIn('plan', previous[0])
        self.s.stop_workspace_task(self.owner, task['id'])
        await self.execute({'id': adopted['task_id']}, facts())
        task = self.task()
        self.assertNotIn('facts', task['input']['previous'][0])
        self.assertEqual(task['input']['previous'][0]['facts_omitted_reason'], 'unconfirmed')
        self.s.stop_workspace_task(self.owner, task['id'])
        candidate = self.s.workspace_activity(self.owner, self.pid, first)['facts'][0]
        self.assertEqual(candidate['confirmation_status'], 'candidate')
        self.s.correct_workspace_facts(self.owner, self.pid, first, adopted['acceptance_id'],
            {'facts': candidate['content']['facts']}, expected_revision=self.project()['revision'], expected_fact_id=candidate['id'])
        self.plan('进入档案馆', '找到值班员')
        task = self.task()
        self.assertIn('facts', task['input']['previous'][0])
        self.assertEqual(task['input']['previous'][0]['accepted_body'], BODY)
        self.assertEqual(task['input']['previous'][0]['fact_snapshot_id'], self.s.workspace_activity(self.owner, self.pid, first)['facts'][0]['id'])
        sources = self.activity()['tasks'][0]['context_sources']
        self.assertEqual(sources[0]['body_characters'], len(BODY))
        self.assertTrue(sources[0]['has_body']); self.assertTrue(sources[0]['has_facts'])
        self.assertNotIn('input', self.activity()['tasks'][0])
        self.s.stop_workspace_task(self.owner, task['id'])
        self.cid = first; self.adopt()
        self.cid = self.project()['chapters'][1]['id']
        with self.assertRaises(NovelWorkspaceConflictError):
            self.task()

    async def test_empty_summary_cannot_hide_accepted_events(self):
        self.save(); adopted = self.adopt()
        await self.execute({'id': adopted['task_id']}, '{"facts":[]}')
        candidate = self.activity()['facts'][0]
        self.s.correct_workspace_facts(self.owner, self.pid, self.cid, adopted['acceptance_id'],
            {'facts': []}, expected_revision=self.project()['revision'], expected_fact_id=candidate['id'])
        self.cid = self.s.create_novel_workspace_chapter(self.owner, self.pid, '第二章', expected_revision=self.project()['revision'])['chapter_id']
        self.plan(); self.save('第二章正文')
        for kind in ('generate', 'review'):
            task = self.task(kind)
            entry = task['input']['previous'][0]
            self.assertEqual(entry['accepted_body'], BODY)
            self.assertEqual(entry['facts']['facts'], [])
            source = json.loads(messages_for(kind, task['input'])[1]['content'])
            self.assertEqual(source['previous'][0]['accepted_body'], BODY)
            self.s.stop_workspace_task(self.owner, task['id'])

    async def test_capacity_drops_auxiliary_summary_not_body_and_blocks_if_body_cannot_fit(self):
        from unittest.mock import patch
        self.save(); adopted = self.adopt()
        repeated = json.loads(facts())
        repeated['facts'] *= 30
        await self.execute({'id': adopted['task_id']}, json.dumps(repeated))
        candidate = self.activity()['facts'][0]
        self.s.correct_workspace_facts(self.owner, self.pid, self.cid, adopted['acceptance_id'],
            {'facts': candidate['content']['facts']}, expected_revision=self.project()['revision'], expected_fact_id=candidate['id'])
        self.cid = self.s.create_novel_workspace_chapter(self.owner, self.pid, '第二章', expected_revision=self.project()['revision'])['chapter_id']
        self.plan()
        with patch('campus_lite.features.novel.workspace_context.CONTEXT_LIMIT', 2500):
            task = self.task()
        entry = task['input']['previous'][0]
        self.assertEqual(entry['accepted_body'], BODY)
        self.assertNotIn('facts', entry)
        self.assertEqual(entry['facts_omitted_reason'], 'capacity')
        self.assertFalse(self.activity()['tasks'][0]['context_sources'][0]['has_facts'])
        self.s.stop_workspace_task(self.owner, task['id'])
        before = len(self.activity()['tasks'])
        with patch('campus_lite.features.novel.workspace_context.CONTEXT_LIMIT', 10):
            with self.assertRaisesRegex(StoragePayloadError, '完整正文不能由摘要替代'):
                self.task()
        self.assertEqual(len(self.activity()['tasks']), before)

    async def test_manual_fact_addition_without_model_snapshot_and_late_model_result(self):
        self.save(); adopted = self.adopt()
        self.s.claim_workspace_task(self.owner, adopted['task_id'])
        self.s.correct_workspace_facts(self.owner, self.pid, self.cid, adopted['acceptance_id'],
            json.loads(facts(False)), expected_revision=self.project()['revision'], expected_fact_id=None)
        self.assertEqual(self.chapter()['accepted_version_id'], adopted['version_id'])
        self.assertEqual(len(self.activity()['facts'][0]['content']['facts']), 2)
        self.assertFalse(self.s.publish_workspace_task(self.owner, adopted['task_id'], {'facts': []}))

    async def test_fact_editor_detects_summary_arriving_while_manual_addition_is_open(self):
        self.save(); adopted = self.adopt()
        revision = self.project()['revision']
        await self.execute({'id': adopted['task_id']}, facts())
        self.assertEqual(self.project()['revision'], revision)
        with self.assertRaisesRegex(NovelWorkspaceConflictError, '事实摘要已更新'):
            self.s.correct_workspace_facts(self.owner, self.pid, self.cid, adopted['acceptance_id'],
                {'facts': []}, expected_revision=revision, expected_fact_id=None)
        self.assertEqual(len(self.activity()['facts']), 1)

    async def test_context_source_history_describes_old_summary_only_inputs_truthfully(self):
        from campus_lite.storage_parts.novel_workspace_tasks import context_sources
        source = context_sources({'previous': [{'chapter_order': 1, 'version_id': 'old', 'title': '旧章', 'facts': {'facts': []}}]})[0]
        self.assertFalse(source['has_body']); self.assertTrue(source['has_facts'])
        self.assertIsNone(source['fact_snapshot_id'])

    async def test_incomplete_output_is_separate_candidate_and_no_mock_fallback(self):
        original = self.save('保留原稿')
        task = self.task()
        await self.execute(task, IncompleteCompletionError('还没写完'))
        result = self.s.workspace_task(self.owner, task['id'])
        self.assertEqual(result['result']['incomplete_body'], '还没写完')
        self.assertEqual(self.chapter()['working_version_id'], original)
        task = self.task(); llm = FakeModel(); llm.configured = lambda: False
        await WorkspaceExecutor(self.s, llm).execute(self.owner, task['id'])
        self.assertEqual(self.s.workspace_task(self.owner, task['id'])['status'], 'failed')
        self.assertEqual(llm.calls, [])

    async def test_forged_quotes_missing_targets_and_unknown_knowledge_subject_rejected(self):
        self.save(); data = self.task('review')['input']
        bad = json.loads(report()); bad['checks'][0]['evidence'] = ['正文里没有这句话']
        with self.assertRaises(ValueError): parse_model_result(json.dumps(bad), 'review', data)
        bad = json.loads(report()); bad['checks'].pop()
        with self.assertRaises(ValueError): parse_model_result(json.dumps(bad), 'review', data)
        bad = json.loads(facts()); bad['facts'][1]['subject'] = ''
        with self.assertRaises(ValueError): parse_model_result(json.dumps(bad), 'extract_facts', {'body': BODY})

    async def test_context_limit_rejects_without_creating_task(self):
        from unittest.mock import patch
        with patch('campus_lite.features.novel.workspace_context.CONTEXT_LIMIT', 10):
            with self.assertRaisesRegex(StoragePayloadError, '容量'):
                self.task()
        self.assertEqual(self.activity()['tasks'], [])

    async def test_settings_change_invalidates_running_task(self):
        task = self.task(); self.s.claim_workspace_task(self.owner, task['id'])
        p = self.project()
        self.s.update_novel_workspace(self.owner, self.pid, p['title'], {**p['settings'], 'worldview': '改变世界规则'}, expected_revision=p['revision'])
        self.assertFalse(self.s.publish_workspace_task(self.owner, task['id'], {'body': BODY}))
        self.assertIsNone(self.chapter()['working_version_id'])

    async def test_author_fact_correction_preserves_history_and_invalidates_later_plan(self):
        self.save(); adopted = self.adopt()
        await self.execute({'id': adopted['task_id']}, facts())
        first = self.cid
        self.cid = self.s.create_novel_workspace_chapter(self.owner, self.pid, '第二章', expected_revision=self.project()['revision'])['chapter_id']
        self.plan('到访', '见到管理员')
        second = self.cid
        self.cid = first
        corrected = json.loads(facts(False)); corrected['facts'].pop(0)
        self.s.correct_workspace_facts(self.owner, self.pid, first, adopted['acceptance_id'], corrected, expected_revision=self.project()['revision'])
        result = self.activity()['facts']
        self.assertEqual(len(result), 2)
        self.assertFalse(result[0]['stale']); self.assertTrue(result[1]['stale'])
        self.assertEqual(self.chapter()['accepted_version_id'], adopted['version_id'])
        self.cid = second
        self.assertTrue(self.chapter()['plan_stale'])
        with self.assertRaises(NovelWorkspaceConflictError): self.task()

    async def test_http_background_tasks_and_owner_scoped_polling(self):
        from campus_lite.api import create_app
        from fastapi.testclient import TestClient
        from campus_lite.llm import LlmClient
        from unittest.mock import patch
        # Reuse the real configured interface but a deterministic offline transport substitute.
        llm = LlmClient(); fake = FakeModel(BODY, report(), facts())
        llm.configured = fake.configured; llm.chat_complete = fake.chat_complete
        with TestClient(create_app(storage=self.s, llm=llm)) as client:
            root = f'/api/novel/v2/projects/{self.pid}/chapters/{self.cid}'
            query = {'visitor_id': self.owner}
            response = client.post(root + '/model-tasks/generate', params=query, json={'expected_revision': self.project()['revision'], 'request_key': 'http'})
            self.assertEqual(response.status_code, 200)
            task_id = response.json()['id']
            # The fake completion has no network await; a portal drain observes its committed result.
            client.portal.call(asyncio.sleep, 0)
            state = client.get(f'/api/novel/v2/tasks/{task_id}', params=query).json()
            self.assertEqual(state['status'], 'succeeded')
            foreign = client.get(f'/api/novel/v2/tasks/{task_id}', params={'visitor_id': self.other})
            self.assertEqual(foreign.status_code, 404)
            c = self.chapter()
            response = client.post(root + '/acceptance', params=query, json={'expected_revision': self.project()['revision'], 'request_key': 'adopt-http', 'version_id': c['working_version_id'], 'plan_id': c['selected_plan_id']})
            self.assertEqual(response.status_code, 200)
            client.portal.call(asyncio.sleep, 0)
            # Fact extraction gets a deliberately wrong response first, then one structural repair.
            activity = client.get(root + '/activity', params=query).json()
            self.assertEqual(activity['tasks'][0]['status'], 'succeeded')
            self.assertEqual(len(activity['facts']), 1)
            self.assertEqual(len(fake.calls), 3)

    async def test_m1_outbox_schema_upgrade_retains_pending_task(self):
        self.save(); adopted = self.adopt()
        with self.s.transaction() as conn:
            conn.execute('DROP TABLE novel_v2_facts'); conn.execute('DROP TABLE novel_v2_reviews')
            conn.execute('ALTER TABLE novel_v2_tasks RENAME TO upgraded_tasks')
            conn.execute("CREATE TABLE novel_v2_tasks(id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL, acceptance_id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL CHECK(kind='extract_facts'), status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','superseded')), input_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')))")
            conn.execute('INSERT INTO novel_v2_tasks(id,chapter_id,acceptance_id,kind,status,input_json,created_at) SELECT id,chapter_id,acceptance_id,kind,status,input_json,created_at FROM upgraded_tasks')
            conn.execute('DROP TABLE upgraded_tasks')
        reopened = Storage(self.s.db_path)
        task = reopened.workspace_task(self.owner, adopted['task_id'])
        self.assertEqual(task['status'], 'queued')
        self.assertEqual(task['acceptance_id'], adopted['acceptance_id'])

    async def test_provider_partial_finish_is_not_treated_as_a_complete_chapter(self):
        from unittest.mock import patch
        from campus_lite.llm import LlmClient
        import httpx
        llm = LlmClient(); llm.provider = {'model': 'test', 'api_key': 'fake', 'base_url': 'https://example.invalid', 'timeout_ms': 1000}
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={'choices': [{'finish_reason': 'length', 'message': {'content': '半章正文'}}]})))
        with patch('campus_lite.llm_parts.chat.httpx.AsyncClient', return_value=client):
            with self.assertRaises(IncompleteCompletionError) as caught:
                await llm.chat_complete([], require_complete=True)
        self.assertEqual(caught.exception.content, '半章正文')

    async def test_total_timeout_fails_single_task_without_fallback(self):
        from unittest.mock import patch
        task = self.task(); llm = FakeModel(BODY); llm.gate = asyncio.Event()
        with patch('campus_lite.features.novel.workspace_execution.NOVEL_GENERATION_TIMEOUT_MS', 10):
            await WorkspaceExecutor(self.s, llm).execute(self.owner, task['id'])
        self.assertEqual(len(llm.calls), 1)
        self.assertEqual(self.s.workspace_task(self.owner, task['id'])['error']['code'], 'provider_error')
        self.assertIsNone(self.chapter()['working_version_id'])

    async def test_model_capacity_is_actionable_and_preserves_saved_prose(self):
        from unittest.mock import patch
        from campus_lite.llm import LlmClient
        import httpx
        version_id = self.save()
        task = self.task('review')
        before = self.chapter()
        calls = []
        def handle(request):
            calls.append(json.loads(request.content))
            return httpx.Response(400, json={'error': {'code': 'InvalidParameter',
                'message': 'Range of input length should be [1, 32768] secret-provider-details'}})
        model = LlmClient()
        model.provider = {'model': 'test', 'api_key': 'dummy', 'base_url': 'https://example.invalid', 'timeout_ms': 1000}
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with patch('campus_lite.llm_parts.chat.httpx.AsyncClient', return_value=client):
            await WorkspaceExecutor(self.s, model).execute(self.owner, task['id'])
        result = self.s.workspace_task(self.owner, task['id'])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['error']['code'], 'model_capacity')
        self.assertIn('输入容量不足', result['error']['message'])
        self.assertNotIn('secret-provider-details', str(result['error']))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['messages'], messages_for('review', result['input']))
        self.assertEqual(self.chapter()['working_version_id'], version_id)
        self.assertEqual(self.chapter()['working_version'], before['working_version'])
        self.assertEqual(self.chapter()['accepted_version_id'], before['accepted_version_id'])
        self.assertEqual(self.activity()['reviews'], [])

    def fact_repair_case(self):
        return json.loads((Path(__file__).parent / 'fixtures/workspace_fact_repair_case.json').read_text(encoding='utf-8'))

    async def test_real_fact_repair_cannot_drop_evidence_from_unchanged_claim(self):
        case = self.fact_repair_case()
        self.save(case['body']); adoption = self.adopt()
        # The old repair is structurally valid, but drops the handover citation.
        parse_model_result(case['old_repair'], 'extract_facts', case)
        bad = json.loads(case['old_repair'])['facts'][0]
        llm = await self.execute({'id': adoption['task_id']}, case['original'], json.dumps({'facts': [bad]}))
        task = self.s.workspace_task(self.owner, adoption['task_id'])
        self.assertEqual(task['status'], 'failed')
        self.assertEqual(task['error']['code'], 'invalid_result')
        self.assertIn('减少了有效引用', task['error']['message'])
        self.assertEqual(len(llm.calls), 2)
        self.assertEqual(self.activity()['facts'], [])
        self.assertEqual(self.chapter()['accepted_version']['body'], case['body'])

    async def test_targeted_fact_repair_preserves_valid_rows_and_all_their_sources(self):
        case = self.fact_repair_case()
        self.save(case['body']); adoption = self.adopt()
        repaired = {'facts': [
            {'category': 'event', 'subject': '林岚', 'statement': '林岚填好查询祖父修桥记录的申请表。', 'evidence_ids': ['p2', 'p3']},
            {'category': 'event', 'subject': '林岚', 'statement': '林岚把申请表交给周衡，周衡接过申请表。', 'evidence_ids': ['p5', 'p6']},
        ]}
        llm = await self.execute({'id': adoption['task_id']}, case['original'], json.dumps(repaired))
        self.assertEqual(len(llm.calls), 2)
        result = self.activity()['facts'][0]
        self.assertEqual(result['confirmation_status'], 'candidate')
        expected = parse_model_result(json.dumps({'facts': json.loads(case['original'])['facts'][1:]}), 'extract_facts', case)
        self.assertEqual(result['content']['facts'][:3], expected['facts'])
        self.assertEqual(len(result['content']['facts']), 5)
        self.assertEqual(len(result['content']['facts'][1]['evidence']), 3)
        self.assertIn('第一时间通知', result['content']['facts'][2]['statement'])

    async def test_fact_repair_rejects_rewriting_preserved_rows_and_whitespace_evasion(self):
        case = self.fact_repair_case()
        protected, invalid = fact_repair_scope(case['original'], case)
        with self.assertRaisesRegex(FactRepairRegressionError, '无需补正'):
            parse_repaired_result(json.dumps({'facts': [{**protected[0], 'evidence_ids': ['p12']}]}), case['original'], 'extract_facts', case)
        fixed = {'category': 'event', 'subject': '林岚', 'statement': '林岚交出申请表。', 'evidence_ids': ['p5']}
        echoed = parse_repaired_result(json.dumps({'facts': [fixed, *protected, protected[0]]}), case['original'], 'extract_facts', case)
        self.assertEqual(len(echoed['facts']), len(protected) + 1)
        self.assertEqual(echoed['facts'][:len(protected)], parse_model_result(json.dumps({'facts': protected}), 'extract_facts', case)['facts'])
        changed = {**invalid[0], 'statement': ' ' + invalid[0]['statement'] + '\n', 'evidence_ids': ['p1', 'p2', 'p3']}
        with self.assertRaisesRegex(FactRepairRegressionError, '减少了有效引用'):
            parse_repaired_result(json.dumps({'facts': [changed]}), case['original'], 'extract_facts', case)

    async def test_fact_repair_allows_unknown_id_correction_but_does_not_truncate_merge(self):
        fact = {'category': 'event', 'subject': '', 'statement': '拨通电话', 'evidence_ids': ['p1', 'missing']}
        fixed = {**fact, 'evidence_ids': ['p1']}
        parsed = parse_repaired_result(json.dumps({'facts': [fixed]}), json.dumps({'facts': [fact]}), 'extract_facts', {'body': BODY})
        self.assertEqual(len(parsed['facts']), 1)
        original = {'facts': [{**fixed, 'statement': str(i)} for i in range(99)] + [fact]}
        with self.assertRaises(ValueError):
            parse_repaired_result(json.dumps({'facts': [fixed, {**fixed, 'statement': '另一件事'}]}), json.dumps(original), 'extract_facts', {'body': BODY})

    async def test_real_model_split_repair_with_exact_echo_keeps_handover_and_time_sources(self):
        case = self.fact_repair_case()
        self.save(case['body']); adoption = self.adopt()
        await self.execute({'id': adoption['task_id']}, case['original'], case['repair_with_exact_echo'])
        snapshot = self.activity()['facts'][0]
        rows = snapshot['content']['facts']
        self.assertEqual(len(rows), 5)
        by_statement = {row['statement']: row for row in rows}
        self.assertEqual(len(by_statement), len(rows))
        submitted = next(row for row in rows if '提交了' in row['statement'])
        self.assertTrue(any('申请表递给他' in span['text'] for span in submitted['evidence']))
        timing = next(row for row in rows if '核验时间不定' in row['statement'])
        self.assertTrue(any('具体时间我也说不准' in span['text'] for span in timing['evidence']))
        self.assertEqual(snapshot['confirmation_status'], 'candidate')

    async def test_undecodable_fact_document_repairs_once_without_guessing_json_boundaries(self):
        self.save(); adoption = self.adopt()
        llm = await self.execute({'id': adoption['task_id']}, facts() + ' trailing junk', facts())
        self.assertEqual(len(llm.calls), 2)
        self.assertTrue(all(options['response_format'] == {'type': 'json_object'} for options in llm.options))
        self.assertEqual(len(self.activity()['facts'][0]['content']['facts']), 2)
        self.assertIsNone(fact_repair_scope(facts() + ' trailing junk', {'body': BODY}))

    async def test_evidence_whitespace_is_located_but_words_cannot_be_rewritten(self):
        body = '她拨通电话。\n\n管理员答应预约。'
        self.assertEqual(source_quote('她拨通电话。管理员答应预约。', body), body)
        with self.assertRaises(ValueError): source_quote('林遥拨通电话。', body)
        with self.assertRaises(ValueError): source_quote('管理员没有答应预约。', body)

    async def test_multiple_fact_sources_remain_disjoint_and_confirmation_is_required(self):
        body = '唯一木雕编号M-42。\n窗外下雨。\n这尊木雕的裂缝修好了。'
        self.save(body); adoption = self.adopt()
        raw = json.dumps({'facts': [{'category': 'event', 'subject': '', 'statement': 'M-42裂缝已修补', 'evidence_ids': ['p1', 'p3']}]})
        await self.execute({'id': adoption['task_id']}, raw)
        candidate = self.activity()['facts'][0]
        self.assertEqual(candidate['confirmation_status'], 'candidate')
        self.assertEqual(candidate['content']['protocol_version'], 3)
        spans = candidate['content']['facts'][0]['evidence']
        self.assertEqual(len(spans), 2)
        self.assertNotIn('下雨', json.dumps(spans, ensure_ascii=False))
        for span in spans:
            self.assertEqual(body[span['start']:span['end']], span['text'])
        self.s.correct_workspace_facts(self.owner, self.pid, self.cid, adoption['acceptance_id'],
            {'facts': candidate['content']['facts']}, expected_revision=self.project()['revision'], expected_fact_id=candidate['id'])
        activity = self.activity()
        self.assertEqual(activity['facts'][0]['confirmation_status'], 'confirmed')
        self.assertEqual(activity['facts'][0]['content']['facts'][0]['evidence'], spans)
        self.assertTrue(activity['facts'][1]['stale'])
        self.assertEqual(activity['facts'][1]['confirmation_status'], 'candidate')

    async def test_multispan_fact_rejects_forged_offsets_and_duplicate_or_mixed_references(self):
        data = {'body': '相同。\n其他。\n相同。'}
        fact = {'category': 'event', 'subject': '', 'statement': '原文陈述', 'evidence': [{'text': '相同。', 'start': 8, 'end': 11}]}
        parsed = parse_result(json.dumps({'facts': [fact]}), 'extract_facts', data)
        self.assertEqual(parsed['facts'][0]['evidence'][0]['start'], 8)
        for evidence in ([{'text': '伪造。', 'start': 8, 'end': 11}], [{'text': '相同。', 'start': 0}],
                         [{'text': '相同。'}, {'text': '相同。'}], [{'text': '缺失。'}], [{'text': '相同。'}] * 4):
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                parse_result(json.dumps({'facts': [{**fact, 'evidence': evidence}]}), 'extract_facts', data)
        base = {k:v for k,v in fact.items() if k != 'evidence'}
        for refs in ({'evidence_ids': ['p1','p1']}, {'evidence_ids': ['p9']}, {'evidence_ids': ['p1'], 'evidence_id': 'p1'}):
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                parse_model_result(json.dumps({'facts': [{**base, **refs}]}), 'extract_facts', data)

    async def test_model_references_resolve_exact_quotes_without_normalizing_punctuation(self):
        body = '  她写下：“以后再申请。”\r\n\r\n她没有交表。'
        spans = evidence_sources(body)
        self.assertEqual([s['text'] for s in spans], ['  她写下：“以后再申请。”', '她没有交表。'])
        for span in spans:
            self.assertEqual(body[span['start']:span['end']], span['text'])
        value = {'facts': [{'category': 'knowledge', 'subject': '她', 'statement': '她打算以后申请', 'evidence_id': 'p1'}]}
        result = parse_model_result(json.dumps(value), 'extract_facts', {'body': body})
        self.assertEqual(result['facts'][0]['evidence'], spans[0]['text'].lstrip())
        self.assertEqual(result['protocol_version'], 2)
        value['facts'][0]['evidence_id'] = 'p999'
        with self.assertRaisesRegex(ValueError, '不存在'):
            parse_model_result(json.dumps(value), 'extract_facts', {'body': body})

    async def test_compound_end_state_cannot_pass_with_omitted_clause(self):
        self.plan(end='核对日期；记录疑问；将编号加入下次申请清单。')
        self.save(); data = self.task('review')['input']
        targets = review_targets(data['plan'])
        self.assertEqual([r['id'] for r in targets if r['id'].startswith('end_state')], ['end_state:1', 'end_state:2', 'end_state:3'])
        checks = [{'id': r['id'], 'verdict': 'passed', 'explanation': r['text'], 'evidence_ids': ['p1'], 'suggestion': ''} for r in targets]
        checks[3]['verdict'] = 'needs_changes'
        result = parse_model_result(json.dumps({'checks': checks}), 'review', data)
        self.assertEqual(result['status'], 'needs_changes')
        checks.pop(3)
        with self.assertRaisesRegex(ValueError, '完整'):
            parse_model_result(json.dumps({'checks': checks}), 'review', data)

    async def test_conditions_are_shared_by_generation_revision_and_review(self):
        content = {'completion_mode': 'conditions', 'goal': '保留疑问并形成安排', 'end_state': '',
                   'requirements': [{'id': 'compare', 'text': '核对日期'}, {'id': 'arrange', 'text': '记下下次申请安排'}],
                   'boundaries': ['本章不提交申请']}
        saved = self.s.save_novel_workspace_plan(self.owner, self.pid, self.cid, content, expected_revision=self.project()['revision'])
        self.s.select_novel_workspace_plan(self.owner, self.pid, self.cid, saved['plan_id'], expected_revision=saved['revision'])
        self.save('她核对了日期，记下下次申请安排。')
        data = self.task('review')['input']
        data['review'] = {}; data['instruction'] = '只修改表达'
        prompts = [json.loads(messages_for(kind, data)[1]['content']) for kind in ('generate', 'revise', 'review')]
        expected = [{'id': 'requirement:compare', 'text': '核对日期'}, {'id': 'requirement:arrange', 'text': '记下下次申请安排'}]
        self.assertTrue(all(p['completion_conditions'] == expected for p in prompts))
        targets = prompts[-1]['targets']
        self.assertEqual([t['id'] for t in targets], ['requirement:compare', 'requirement:arrange', 'continuity', 'clue_consistency', 'boundary:0'])
        checks = [{'id': t['id'], 'verdict': 'passed', 'explanation': '已核对', 'evidence_ids': ['p1']} for t in targets]
        self.assertEqual(parse_model_result(json.dumps({'checks': checks}), 'review', data)['status'], 'passed')
        checks[1]['evidence_ids'] = []
        with self.assertRaisesRegex(ValueError, 'requirement:arrange'):
            parse_model_result(json.dumps({'checks': checks}), 'review', data)
        checks.pop(1)
        with self.assertRaisesRegex(ValueError, '完整'):
            parse_model_result(json.dumps({'checks': checks}), 'review', data)

    async def test_long_paragraph_sources_are_bounded_and_lossless(self):
        body = ('这是长段落的句子。' * 150) + ('a' * 1300)
        sources = evidence_sources(body)
        self.assertEqual(''.join(s['text'] for s in sources), body)
        self.assertTrue(all(len(s['text']) <= 600 for s in sources))

    async def test_reference_review_rejects_duplicate_and_blank_reason(self):
        self.save(); data = self.task('review')['input']
        for field, invalid in [('evidence_ids', ['p1', 'p1']), ('explanation', '  ')]:
            value = json.loads(report()); value['checks'][0][field] = invalid
            with self.assertRaises(ValueError):
                parse_model_result(json.dumps(value), 'review', data)

    async def test_manual_fact_correction_still_requires_original_quotes(self):
        self.save(); adopted = self.adopt()
        await self.execute({'id': adopted['task_id']}, facts())
        stored = self.activity()['facts'][0]['content']
        self.s.correct_workspace_facts(self.owner, self.pid, self.cid, adopted['acceptance_id'], {'facts': stored['facts']}, expected_revision=self.project()['revision'])
        forged = json.loads(facts(False)); forged['facts'][0]['evidence'] = '她已经取得档案全文。'
        with self.assertRaises(StoragePayloadError):
            self.s.correct_workspace_facts(self.owner, self.pid, self.cid, adopted['acceptance_id'], forged, expected_revision=self.project()['revision'])

    async def test_absence_of_conflict_needs_no_quote_but_completed_goal_does(self):
        self.save(); data = self.task('review')['input']
        value = json.loads(report())
        for check in value['checks']:
            if check['id'] in ('continuity', 'clue_consistency'):
                check['evidence_ids'] = []
                check.pop('suggestion')
        self.assertEqual(parse_model_result(json.dumps(value), 'review', data)['status'], 'passed')
        value['checks'][0]['evidence_ids'] = []
        with self.assertRaisesRegex(ValueError, 'goal'):
            parse_model_result(json.dumps(value), 'review', data)
