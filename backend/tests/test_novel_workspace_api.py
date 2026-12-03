"""M2 HTTP workflow and atomic legacy migration, with isolated databases."""
import json
import sqlite3
import runpy
from pathlib import Path
from contextlib import closing
from unittest.mock import patch

from fastapi.testclient import TestClient
from fastapi.exceptions import ResponseValidationError
from campus_lite.api import create_app
from campus_lite.storage import Storage
from campus_lite.features.novel.concurrency import NovelOperationGuard, NovelConflictError
from campus_lite.features.novel.workspace_execution import parse_model_result, review_targets
from test_support import OfflineTestCase


class WorkspaceApiTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.store = Storage(self.test_root / "api.db")
        self.owner, _ = self.store.resolve_visitor("author")
        self.other, _ = self.store.resolve_visitor("someone-else")
        self.client = TestClient(create_app(storage=self.store))
        self.prefix = "/api/novel/v2"
        self.project = self.request("POST", "/projects", {"title": "电话预约"}).json()
        self.pid = self.project["id"]
        self.project = self.request("POST", f"/projects/{self.pid}/chapters", {"title": "第一章", "expected_revision": 0}).json()
        self.cid = self.project["chapters"][0]["id"]

    def request(self, method, path, payload=None, owner=None):
        return self.client.request(method, self.prefix + path, params={"visitor_id": owner or self.owner}, **({"json": payload} if payload is not None else {}))

    def action(self, name, **payload):
        response = self.request("POST", f"/projects/{self.pid}/chapters/{self.cid}/{name}", {"expected_revision": self.project["revision"], **payload})
        if response.status_code == 200:
            self.project = response.json()
        return response

    def legacy(self, chapters=1):
        session = self.store.create_or_get_session(self.owner, "lin_wanzhi")
        pid = self.store.create_novel_project(session, self.owner, "lin_wanzhi", "旧作品", "悬疑", "克制", "主角", "书店", "", "完成预约后查档", {})
        ids = [self.store.create_novel_chapter(pid, f"第{i + 1}章", "完成预约", body=f"第{i + 1}章原文", scene_card={"current_scene": "书店", "ending_beat": "预约成功"}) for i in range(chapters)]
        self.store.update_novel_project(pid, {"story_canvas": {"chapters": [
            {"id": f"c{i}", "chapter_order": i + 1, "goal": "准备预约", "scene_consequence": "预约成功", "scene_ids": [f"s{i}a", f"s{i}b"]} for i in range(chapters)],
            "scenes": [item for i in range(chapters) for item in [{"id": f"s{i}a", "chapter_id": f"c{i}", "current_scene": "书店"}, {"id": f"s{i}b", "chapter_id": f"c{i}", "current_scene": "电话亭"}]]}})
        return pid, ids

    def migration(self, source, adopt=False):
        preview = self.request("GET", f"/legacy-projects/{source}/preview").json()
        payload = {"fingerprint": preview["source_fingerprint"], "choices": [{"chapter_id": c["chapter_id"], "plan_source": "canvas", "adopt_current": adopt} for c in preview["chapters"]]}
        return payload

    def test_http_save_select_write_adopt_restore(self):
        self.assertEqual(self.action("plans", content={"goal": "完成预约", "end_state": "预约成立"}).status_code, 200)
        plan = self.project["chapters"][0]["candidate_plan_id"]
        self.assertEqual(self.action("plan-selection", plan_id=plan).status_code, 200)
        self.action("versions", title="第一章", body="已经约好明早查档。")
        original = self.project["chapters"][0]["working_version_id"]
        self.assertEqual(self.action("acceptance", version_id=original, plan_id=plan, request_key="adopt").status_code, 200)
        self.action("versions", title="第一章", body="这是试改草稿。")
        self.action("restore", version_id=original, restore_plan=True)
        chapter = self.project["chapters"][0]
        self.assertEqual(chapter["accepted_version_id"], original)
        self.assertNotEqual(chapter["working_version_id"], original)
        self.assertEqual(chapter["working_version"]["body"], "已经约好明早查档。")
        with self.store.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)

    def test_acceptance_launch_observes_committed_receipt_and_keeps_workspace_response(self):
        self.action('versions', title='第一章', body='已完成预约。')
        version = self.project['chapters'][0]['working_version_id']
        launched = []

        def launch(owner, task_id):
            # A separate connection can see the task only after the outer route transaction commits.
            self.assertIsNone(self.store._transaction_connection.get())
            with closing(sqlite3.connect(self.store.db_path)) as conn:
                row = conn.execute('SELECT t.acceptance_id, a.version_id FROM novel_v2_tasks t JOIN novel_v2_acceptances a ON a.id=t.acceptance_id WHERE t.id=?', (task_id,)).fetchone()
                self.assertEqual(row[1], version)
            launched.append((owner, task_id))

        with patch.object(self.client.app.state.workspace_executor, 'launch', side_effect=launch):
            result = self.action('acceptance', version_id=version, plan_id=None, request_key='committed')
        self.assertEqual(result.status_code, 200, result.text)
        payload = result.json()
        self.assertEqual(payload['id'], self.pid)
        self.assertIn('settings', payload)
        self.assertIn('origin', payload)
        head = payload['chapters'][0]
        self.assertEqual(head['accepted_version_id'], version)
        self.assertEqual(launched, [(self.owner, head['fact_task']['id'])])

    def test_acceptance_rollback_does_not_launch_or_change_workspace(self):
        self.action('versions', title='第一章', body='已完成预约。')
        before = self.store.get_novel_workspace(self.owner, self.pid)
        with self.store.connect() as conn:
            conn.execute("CREATE TRIGGER fail_acceptance_task BEFORE INSERT ON novel_v2_tasks BEGIN SELECT RAISE(ABORT, 'task insert failed'); END")
        with patch.object(self.client.app.state.workspace_executor, 'launch') as launch:
            with self.assertRaises(sqlite3.IntegrityError):
                self.action('acceptance', version_id=before['chapters'][0]['working_version_id'], request_key='rollback')
            launch.assert_not_called()
        self.assertEqual(self.store.get_novel_workspace(self.owner, self.pid), before)
        with self.store.connect() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM novel_v2_acceptances').fetchone()[0], 0)

    def test_model_task_launch_sees_committed_input_and_foreign_replay_is_rejected(self):
        self.action('plans', content={'goal': '目标', 'end_state': '完成'})
        self.action('plan-selection', plan_id=self.project['chapters'][0]['candidate_plan_id'])
        launched = []

        def launch(owner, task_id):
            self.assertIsNone(self.store._transaction_connection.get())
            with closing(sqlite3.connect(self.store.db_path)) as conn:
                row = conn.execute('SELECT input_json, status FROM novel_v2_tasks WHERE id=?', (task_id,)).fetchone()
                self.assertEqual(json.loads(row[0])['context_policy'], 'accepted_body_v1')
                self.assertEqual(row[1], 'queued')
            launched.append((owner, task_id))

        path = f'/projects/{self.pid}/chapters/{self.cid}/model-tasks/generate'
        payload = {'expected_revision': self.project['revision'], 'request_key': 'http-task'}
        with patch.object(self.client.app.state.workspace_executor, 'launch', side_effect=launch):
            response = self.request('POST', path, payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self.request('POST', path, payload, owner=self.other).status_code, 404)
        self.assertEqual(launched, [(self.owner, response.json()['id'])])
        self.assertIn('input', response.json())
        self.assertEqual(response.json()['kind'], 'generate')

    def test_ownership_missing_objects_stale_edits_and_strict_validation(self):
        path = f"/projects/{self.pid}"
        self.assertEqual(self.request("GET", path, owner=self.other).status_code, 404)
        self.assertEqual(self.request("GET", "/projects", owner=self.other).json(), [])
        self.assertEqual(self.request("GET", path + f"/chapters/{self.cid}/history", owner=self.other).status_code, 404)
        self.assertEqual(self.request("POST", path + "/chapters", {"title": "旧请求", "expected_revision": 0}).status_code, 409)
        self.assertEqual(self.action("plans", content={"goal": "x", "generation_progress": {}}).status_code, 422)
        self.assertEqual(self.request("POST", path + "/chapters", {"title": "bad", "expected_revision": True}).status_code, 422)

    def test_settings_change_invalidates_plan_but_title_only_does_not(self):
        self.action("plans", content={"goal": "预约", "end_state": "成功"})
        plan = self.project["chapters"][0]["candidate_plan_id"]
        self.action("plan-selection", plan_id=plan)
        self.action("versions", title="正文", body="预约成功")
        self.action("acceptance", version_id=self.project["chapters"][0]["working_version_id"], plan_id=plan, request_key="adopt")
        response = self.request("PATCH", f"/projects/{self.pid}", {"title": "新标题", "settings": self.project["settings"], "expected_revision": self.project["revision"]})
        self.project = response.json()
        self.assertFalse(self.project["chapters"][0]["plan_stale"])
        response = self.request("PATCH", f"/projects/{self.pid}", {"title": "新标题", "settings": {**self.project["settings"], "worldview": "不一样的世界"}, "expected_revision": self.project["revision"]})
        self.assertTrue(response.json()["chapters"][0]["plan_stale"])
        self.assertEqual(response.json()["chapters"][0]["dependency_status"], "stale")

    def test_migration_archives_all_history_preserves_scenes_and_is_idempotent(self):
        source, ids = self.legacy()
        self.store.update_novel_chapter(ids[0], {"body": "新一版旧正文"})
        before = dict(self.store.get_novel_chapter(ids[0]))
        versions = [dict(row) for row in self.store.list_novel_versions(ids[0])]
        payload = self.migration(source)
        result = self.request("POST", f"/legacy-projects/{source}/import", payload)
        self.assertEqual(result.status_code, 200, result.text)
        imported = result.json(); head = imported["chapters"][0]
        self.assertIsNone(head["accepted_version_id"])
        self.assertEqual(len(head["candidate_plan"]["content"]["scenes"]), 2)
        self.assertEqual(head["working_version"]["body"], before["body"])
        history = self.request("GET", f"/projects/{imported['id']}/chapters/{head['id']}/history").json()
        self.assertEqual(len(history["versions"]), len(versions) + 1)
        self.assertEqual({v["legacy_version_id"] for v in history["versions"] if v["legacy_version_id"]}, {v["id"] for v in versions})
        archive = self.request("GET", f"/projects/{imported['id']}/source-archive").json()
        self.assertEqual(archive["chapters"][0], before)
        self.assertEqual({v["id"] for v in archive["versions"]}, {v["id"] for v in versions})
        self.assertEqual(self.request("POST", f"/legacy-projects/{source}/import", payload).json()["id"], imported["id"])
        self.assertEqual(dict(self.store.get_novel_chapter(ids[0])), before)
        self.assertEqual(self.request("GET", "/legacy-projects").json(), [])

    def test_adopting_migration_baseline_and_rejecting_old_writes(self):
        source, ids = self.legacy()
        guard = NovelOperationGuard(self.store, source, self.store.get_novel_project(source)["revision"])
        payload = self.migration(source, adopt=True)
        result = self.request("POST", f"/legacy-projects/{source}/import", payload)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIsNotNone(result.json()["chapters"][0]["accepted_version_id"])
        with self.assertRaises(NovelConflictError):
            guard.check()
        old_version = self.store.list_novel_versions(ids[0])[0]["id"]
        for method, path, data in [("PATCH", f"/api/novel/projects/{source}", {"title": "不应保存"}),
                                   ("PATCH", f"/api/novel/chapters/{ids[0]}", {"body": "不应保存"}),
                                   ("POST", f"/api/novel/versions/{old_version}/restore", {})]:
            self.assertEqual(self.client.request(method, path, json=data).status_code, 409)

    def test_changed_source_or_foreign_owner_cannot_migrate(self):
        source, ids = self.legacy()
        payload = self.migration(source)
        self.assertEqual(self.request("POST", f"/legacy-projects/{source}/import", payload, owner=self.other).status_code, 404)
        self.store.update_novel_chapter(ids[0], {"body": "已变化"})
        self.assertEqual(self.request("POST", f"/legacy-projects/{source}/import", payload).status_code, 409)
        self.assertEqual(len(self.request("GET", "/projects").json()), 1)

    def test_invalid_noncontiguous_baseline_rolls_back_whole_migration(self):
        source, _ = self.legacy(chapters=2)
        payload = self.migration(source)
        payload["choices"][1]["adopt_current"] = True
        result = self.request("POST", f"/legacy-projects/{source}/import", payload)
        self.assertEqual(result.status_code, 409)
        self.assertEqual(len(self.request("GET", "/projects").json()), 1)
        self.assertEqual(self.store.get_novel_project(source)["status"], "active")

    def test_overlong_or_missing_choices_cannot_silently_lose_content(self):
        source, ids = self.legacy()
        payload = self.migration(source); payload["choices"] = []
        self.assertEqual(self.request("POST", f"/legacy-projects/{source}/import", payload).status_code, 422)
        with self.store.connect() as conn:
            conn.execute("UPDATE novel_chapters SET body = ? WHERE id = ?", ("字" * 21000, ids[0]))
        payload = self.migration(source)
        self.assertEqual(self.request("POST", f"/legacy-projects/{source}/import", payload).status_code, 422)
        self.assertEqual(len(self.store.get_novel_chapter(ids[0])["body"]), 21000)

    def test_imported_history_restores_its_own_plan(self):
        source, ids = self.legacy()
        self.store.update_novel_chapter(ids[0], {"body": "带画布快照的正文"})
        imported = self.request("POST", f"/legacy-projects/{source}/import", self.migration(source)).json()
        head = imported["chapters"][0]
        history = self.request("GET", f"/projects/{imported['id']}/chapters/{head['id']}/history").json()
        legacy = next(v for v in history["versions"] if v["body"] == "带画布快照的正文" and v["legacy_version_id"])
        self.assertIsNotNone(legacy["plan_id"])
        restored = self.request("POST", f"/projects/{imported['id']}/chapters/{head['id']}/restore", {"version_id": legacy["id"], "restore_plan": True, "expected_revision": imported["revision"]})
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()["chapters"][0]["candidate_plan"]["origin_id"], legacy["plan_id"])

    def test_all_v2_routes_publish_response_schemas_and_generated_types_match(self):
        schema = self.client.app.openapi()
        routes = [r for r in self.client.app.routes if getattr(r, 'path', '').startswith(self.prefix)]
        self.assertTrue(routes)
        for route in routes:
            with self.subTest(path=route.path, methods=route.methods):
                self.assertIsNotNone(route.response_model)
                self.assertTrue(route.response_model_exclude_unset)
                for method in route.methods:
                    response = schema['paths'][route.path][method.lower()]['responses']['200']
                    self.assertTrue(response['content']['application/json']['schema'])
        generator = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'scripts/generate-workspace-types.py'))
        self.assertEqual(generator['TARGET'].read_text(encoding='utf-8'), generator['render'](),
                         'Run python scripts/generate-workspace-types.py after changing response models')

    def test_workspace_and_history_preserve_old_snapshots_and_null_fields(self):
        self.action('plans', content={'goal': '目标', 'end_state': '完成'})
        plan = self.project['chapters'][0]['candidate_plan']
        # Existing immutable plans predate completion_mode; reading cannot add it.
        content = dict(plan['content']); content.pop('completion_mode')
        with self.store.connect() as conn:
            historical_id = plan['id'] + '_historical'
            conn.execute('INSERT INTO novel_v2_plans(id, chapter_id, revision, content_json, basis_json, source) VALUES (?,?,?,?,?,?)',
                         (historical_id, self.cid, plan['revision'] + 1, json.dumps(content), json.dumps(plan['basis']), 'manual'))
            conn.execute('UPDATE novel_v2_chapters SET candidate_plan_id=? WHERE id=?', (historical_id, self.cid))
        self.action('versions', title='第一章', body='  原文\n保留空白。\n')
        version = self.project['chapters'][0]['working_version_id']
        with patch.object(self.client.app.state.workspace_executor, 'launch'):
            self.action('acceptance', version_id=version, request_key='contract-adoption')
        project_path = f'/projects/{self.pid}'
        self.assertEqual(self.request('GET', project_path).json(), self.store.get_novel_workspace(self.owner, self.pid))
        history = self.request('GET', project_path + f'/chapters/{self.cid}/history').json()
        self.assertEqual(history, self.store.list_novel_workspace_history(self.owner, self.pid, self.cid))
        self.assertNotIn('completion_mode', next(p for p in history['plans'] if p['id'] == historical_id)['content'])
        self.assertEqual(len(history['acceptances']), 1)
        self.assertIsNone(history['acceptances'][0]['plan_id'])
        self.assertIsNone(self.request('GET', project_path + '/source-archive').json())
        self.assertEqual(self.request('GET', '/projects').json(), self.store.list_novel_workspaces(self.owner))

    def test_task_responses_preserve_replay_failure_and_lightweight_activity(self):
        self.action('plans', content={'goal': '目标', 'end_state': '完成'})
        self.action('plan-selection', plan_id=self.project['chapters'][0]['candidate_plan_id'])
        path = f'/projects/{self.pid}/chapters/{self.cid}/model-tasks/generate'
        payload = {'expected_revision': self.project['revision'], 'request_key': 'contract-task'}
        with patch.object(self.client.app.state.workspace_executor, 'launch'):
            first = self.request('POST', path, payload).json()
            replay = self.request('POST', path, payload).json()
        self.assertEqual(first, self.store.workspace_task(self.owner, first['id']))
        self.assertEqual(replay, {k: v for k, v in first.items() if k != 'project_id'})
        self.assertEqual(first['result'], {})
        self.assertEqual(first['error'], {})
        self.assertIsNone(first['acceptance_id'])
        self.store.claim_workspace_task(self.owner, first['id'])
        failed = self.store.stop_workspace_task(self.owner, first['id'], 'failed',
                                               {'code': 'incomplete', 'message': '正文中断'}, partial='未完正文\n')
        self.assertEqual(self.request('GET', f"/tasks/{first['id']}").json(), failed)
        self.assertEqual(self.request('POST', f"/tasks/{first['id']}/cancel").json(), failed)
        activity = self.request('GET', f'/projects/{self.pid}/chapters/{self.cid}/activity').json()
        self.assertEqual(activity, self.store.workspace_activity(self.owner, self.pid, self.cid))
        self.assertNotIn('input', activity['tasks'][0])
        self.assertNotIn('project_id', activity['tasks'][0])
        self.assertEqual(activity['tasks'][0]['context_sources'], [])

    def test_review_facts_and_context_roundtrip_without_revalidating_historical_evidence(self):
        self.action('plans', content={'goal': '预约', 'end_state': '约好时间'})
        self.action('plan-selection', plan_id=self.project['chapters'][0]['candidate_plan_id'])
        self.action('versions', title='第一章', body='约好明天十点。')
        task = self.store.create_workspace_task(self.owner, self.pid, self.cid, 'review',
                    expected_revision=self.project['revision'], request_key='review-contract')
        self.store.claim_workspace_task(self.owner, task['id'])
        # Historical reports have no targets; old evidence may be a string or lack offsets.
        self.store.publish_workspace_task(self.owner, task['id'], {'status': 'passed', 'checks': [
            {'id': 'goal', 'verdict': 'passed', 'explanation': '已约好', 'evidence': ['明天十点'], 'suggestion': ''}]})
        head = self.project['chapters'][0]
        with patch.object(self.client.app.state.workspace_executor, 'launch'):
            self.action('acceptance', version_id=head['working_version_id'],
                        plan_id=head['selected_plan_id'], request_key='facts-contract')
        fact_task = self.project['chapters'][0]['fact_task']
        self.store.claim_workspace_task(self.owner, fact_task['id'])
        self.store.publish_workspace_task(self.owner, fact_task['id'], {'facts': [
            {'category': 'event', 'subject': '', 'statement': '约好时间', 'evidence': '明天十点'},
            {'category': 'event', 'subject': '', 'statement': '预约', 'evidence': [{'text': '明天十点', 'start': None}]}]})
        activity_path = f'/projects/{self.pid}/chapters/{self.cid}/activity'
        result = self.request('GET', activity_path).json()
        self.assertEqual(result, self.store.workspace_activity(self.owner, self.pid, self.cid))
        self.assertNotIn('targets', result['reviews'][0]['content'])
        self.assertNotIn('end', result['facts'][0]['content']['facts'][1]['evidence'][0])
        self.assertEqual(result['facts'][0]['confirmation_status'], 'candidate')
        corrected = self.action('facts-correction', acceptance_id=fact_task['acceptance_id'],
            expected_fact_id=result['facts'][0]['id'], content={'facts': [
                {'category': 'event', 'subject': '', 'statement': '约好时间', 'evidence': '明天十点'}]})
        self.assertEqual(corrected.status_code, 200, corrected.text)
        self.assertEqual(corrected.json(), self.store.get_novel_workspace(self.owner, self.pid))
        self.assertEqual(self.request('GET', activity_path).json(), self.store.workspace_activity(self.owner, self.pid, self.cid))
        second = self.store.create_novel_workspace_chapter(self.owner, self.pid, '第二章', expected_revision=self.project['revision'])['chapter_id']
        plan = self.store.save_novel_workspace_plan(self.owner, self.pid, second, {'goal': '赴约', 'end_state': '到达'},
                    expected_revision=self.store.get_novel_workspace(self.owner, self.pid)['revision'])
        self.store.select_novel_workspace_plan(self.owner, self.pid, second, plan['plan_id'], expected_revision=plan['revision'])
        self.store.create_workspace_task(self.owner, self.pid, second, 'generate', request_key='context-contract',
                    expected_revision=self.store.get_novel_workspace(self.owner, self.pid)['revision'])
        activity = self.request('GET', f'/projects/{self.pid}/chapters/{second}/activity').json()
        self.assertEqual(activity, self.store.workspace_activity(self.owner, self.pid, second))
        self.assertTrue(activity['tasks'][0]['context_sources'][0]['has_facts'])

    def test_migration_preview_and_archive_preserve_all_source_fields(self):
        source, ids = self.legacy()
        preview = self.request('GET', f'/legacy-projects/{source}/preview').json()
        self.assertEqual(preview, self.store.preview_novel_workspace_migration(self.owner, source))
        imported = self.request('POST', f'/legacy-projects/{source}/import', self.migration(source)).json()
        with self.store.connect() as conn:
            raw = conn.execute('SELECT source_json FROM novel_v2_imports WHERE target_project_id=?', (imported['id'],)).fetchone()[0]
        self.assertEqual(self.request('GET', f"/projects/{imported['id']}/source-archive").json(), json.loads(raw))
        # Preview reports malformed legacy metadata rather than narrowing or dropping it.
        with self.store.connect() as conn:
            conn.execute('UPDATE novel_chapters SET body=?, scene_card_json=? WHERE id=?',
                         ('字' * 20001, json.dumps({'active_version_id': {'old': 42}}), ids[0]))
        preview = self.request('GET', f'/legacy-projects/{source}/preview').json()
        self.assertEqual(preview, self.store.preview_novel_workspace_migration(self.owner, source))
        self.assertEqual(preview['chapters'][0]['active_version_id'], {'old': 42})
        self.assertEqual(preview['issues'][0]['characters'], 20001)

    def test_model_report_protocol_metadata_is_preserved(self):
        self.action('plans', content={'goal': '预约', 'end_state': '约好时间'})
        self.action('plan-selection', plan_id=self.project['chapters'][0]['candidate_plan_id'])
        self.action('versions', title='第一章', body='约好明天十点。')
        review = self.store.create_workspace_task(self.owner, self.pid, self.cid, 'review',
                    expected_revision=self.project['revision'], request_key='referenced-review')
        claimed = self.store.claim_workspace_task(self.owner, review['id'])
        report = parse_model_result(json.dumps({'checks': [
            {'id': item['id'], 'verdict': 'passed', 'explanation': '正文有依据', 'evidence_ids': ['p1'], 'suggestion': ''}
            for item in review_targets(claimed['input']['plan'])]}), 'review', claimed['input'])
        self.store.publish_workspace_task(self.owner, review['id'], report)
        head = self.project['chapters'][0]
        with patch.object(self.client.app.state.workspace_executor, 'launch'):
            self.action('acceptance', version_id=head['working_version_id'],
                        plan_id=head['selected_plan_id'], request_key='referenced-facts')
        task = self.project['chapters'][0]['fact_task']
        claimed = self.store.claim_workspace_task(self.owner, task['id'])
        facts = parse_model_result(json.dumps({'facts': [{'category': 'event', 'subject': '',
            'statement': '约好时间', 'evidence_ids': ['p1']}]}), 'extract_facts', claimed['input'])
        self.store.publish_workspace_task(self.owner, task['id'], facts)
        response = self.request('GET', f'/projects/{self.pid}/chapters/{self.cid}/activity')
        self.assertEqual(response.status_code, 200, response.text)
        activity = response.json()
        self.assertEqual(activity, self.store.workspace_activity(self.owner, self.pid, self.cid))
        self.assertEqual(activity['reviews'][0]['content'], report)
        self.assertEqual(activity['facts'][0]['content'], facts)
        self.assertEqual(report['protocol_version'], 2)
        self.assertEqual(facts['protocol_version'], 3)

    def test_response_validation_rejects_drift_instead_of_silently_filtering_it(self):
        for change in ({'unexpected_column': 'must not disappear'}, {'revision': True}):
            with self.subTest(change=change):
                bad = {**self.project, **change}
                with patch.object(self.store, 'get_novel_workspace', return_value=bad):
                    with self.assertRaises(ResponseValidationError):
                        self.request('GET', f'/projects/{self.pid}')
