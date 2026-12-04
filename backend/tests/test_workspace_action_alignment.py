"""Check that experimental action alignment cannot bypass production evidence rules."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import evaluate_workspace_alignment as experiment
from workspace_action_alignment import parse_aligned_review


class ActionAlignmentTest(unittest.TestCase):
    def setUp(self):
        self.jobs = experiment.build_jobs({'dashscope': 'qwen4-35b-a3b', 'deepseek': 'deepseek-flash'})
        self.data = next(j['case']['input'] for j in self.jobs if j['id'] == 'map-note-aligned')

    def report(self):
        targets = experiment.baseline.task_review_targets(self.data)
        required = {t['id'] for t in experiment.validation.baseline.task_review_targets(self.data) if t['id'].startswith('requirement:')}
        return {'checks': [{'id': t['id'], 'verdict': 'passed', 'explanation': '正文记录了未来申请动作。',
                 'evidence_ids': ['p1'], 'suggestion': '',
                 **({'alignment': {'required_action': '写下下次申请修复M-8的安排',
                                  'observed_action': '本子上写下下次递交申请', 'state': 'demonstrated'}} if t['id'] in required else {})}
                for t in targets]}

    def test_valid_alignment_retains_exact_production_evidence(self):
        parsed = parse_aligned_review(json.dumps(self.report()), 'review', self.data)
        self.assertEqual(parsed['status'], 'passed')
        self.assertEqual(parsed['checks'][0]['evidence'], [self.data['body']])
        self.assertEqual(parsed['action_alignment']['requirement:todo']['state'], 'demonstrated')

    def test_contradictory_missing_and_empty_alignment_are_rejected_not_rewritten(self):
        for mutation in ('contradiction', 'missing', 'blank'):
            value = self.report()
            if mutation == 'contradiction':
                value['checks'][0]['alignment']['state'] = 'not_demonstrated'
            elif mutation == 'missing':
                value['checks'][0].pop('alignment')
            else:
                value['checks'][0]['alignment']['observed_action'] = '  '
            with self.assertRaises(ValueError):
                parse_aligned_review(json.dumps(value), 'review', self.data)

    def test_alignment_cannot_bypass_evidence_or_completeness(self):
        for ids in ([], ['unknown'], ['p1', 'p1']):
            value = self.report()
            value['checks'][0]['evidence_ids'] = ids
            with self.assertRaises(ValueError):
                parse_aligned_review(json.dumps(value), 'review', self.data)
        value = self.report()
        value['checks'].pop()
        with self.assertRaises(ValueError):
            parse_aligned_review(json.dumps(value), 'review', self.data)

    def test_same_body_can_have_a_positive_question_goal_or_negative_action_goal(self):
        jobs = {j['id']: j for j in self.jobs if j['provider'] == 'deepseek'}
        for prefix in ('archive', 'map'):
            action = jobs[prefix + '-application-aligned']
            question = jobs[prefix + '-question-goal-aligned']
            self.assertEqual(action['case']['input']['body'], question['case']['input']['body'])
            self.assertEqual(action['case']['input']['previous'], question['case']['input']['previous'])
            self.assertEqual(list(action['case']['expected'].values()), ['needs_changes'])
            self.assertEqual(list(question['case']['expected'].values()), ['passed'])
        self.assertTrue(all(j['request']['thinking'] == {'type': 'disabled'} for j in jobs.values()))

    def test_two_experiments_keep_their_variables_separate(self):
        self.assertEqual(len(self.jobs), 30)
        semantic = [j for j in self.jobs if j['case']['group'] == 'action-alignment']
        for a, b in zip(semantic[::2], semantic[1::2]):
            self.assertEqual(a['case']['input'], b['case']['input'])
            aa, bb = copy.deepcopy(a['request']), copy.deepcopy(b['request'])
            self.assertEqual(aa['max_tokens'], 8192)
            aa['messages'][0] = bb['messages'][0]
            self.assertEqual(aa, bb)
        budget = self.jobs[-6:]
        self.assertEqual([j['request']['max_tokens'] for j in budget], [4096, 8192, 16384, 16384, 8192, 4096])
        for job in budget:
            self.assertEqual(job['request']['messages'], budget[0]['request']['messages'])
            self.assertEqual(job['case']['expected'], budget[0]['case']['expected'])


class EvaluatorParserTest(unittest.IsolatedAsyncioTestCase):
    async def test_custom_parser_failure_stays_invalid_and_preserves_raw_response(self):
        case = {'id': 'parser', 'group': 'test', 'input': {}, 'expected': {'goal': 'passed'}}
        config = {'name': 'test', 'model': 'test', 'base_url': 'https://example.invalid', 'api_key': 'dummy'}
        def reject(raw, kind, data):
            raise ValueError('diagnostic only')
        with tempfile.TemporaryDirectory() as directory:
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200,
                    json={'choices': [{'finish_reason': 'stop', 'message': {'content': '{}'}}]}))) as client:
                result = await experiment.baseline.evaluate_case(client, config, case, {}, Path(directory), parse=reject)
            self.assertEqual(result['status'], 'invalid')
            self.assertFalse(result['scores']['goal']['correct'])
            self.assertEqual((Path(directory) / 'test-parser.response.txt').read_text(), '{}')
