"""Guard the paired validation inputs, scoring and evidence requirements offline."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import validate_workspace_review as validation
from campus_lite.novel_workspace_models import ChapterPlanContent


class ReviewValidationTest(unittest.TestCase):
    def test_output_budget_is_explicit_equal_in_pairs_and_can_reproduce_old_requests(self):
        models = {'dashscope': 'qwen4-35b-a3b', 'deepseek': 'deepseek-flash'}
        current = validation.build_jobs(models)
        legacy = validation.build_jobs(models, 4096)
        self.assertTrue(all(j['request']['max_tokens'] == 8192 for j in current))
        for a, b in zip(current, legacy):
            self.assertEqual(b['request']['max_tokens'], 4096)
            normalized = copy.deepcopy(a)
            normalized['request']['max_tokens'] = 4096
            self.assertEqual(normalized, b)
        with self.assertRaises(ValueError):
            validation.build_jobs(models, 999999)

    def test_new_cases_preserve_author_and_body_sources(self):
        cases = {c['id']: c for c in validation.build_cases()}
        self.assertEqual(len(cases), 12)
        for case in cases.values():
            ChapterPlanContent.model_validate(case['input']['plan'])
        a, b = [cases[key]['input'] for key in ('body-over-summary-positive', 'body-over-summary-negative')]
        self.assertEqual(a['previous'], b['previous'])
        self.assertIn('温青保管', a['previous'][0]['accepted_body'])
        self.assertIn('杜川保管', a['previous'][0]['facts']['facts'][0]['statement'])
        self.assertEqual(cases['author-complete']['input']['revision_request'], cases['author-partial']['input']['revision_request'])
        self.assertNotEqual(cases['author-complete']['expected']['revision:author'], cases['author-partial']['expected']['revision:author'])

    def test_all_pairs_change_only_system_text_and_disable_deepseek_thinking(self):
        jobs = validation.build_jobs({'dashscope': 'qwen4-35b-a3b', 'deepseek': 'deepseek-flash'})
        self.assertEqual(len(jobs), 48)
        for a, b in zip(jobs[::2], jobs[1::2]):
            self.assertEqual(a['case']['input'], b['case']['input'])
            self.assertEqual(a['case']['expected'], b['case']['expected'])
            aa, bb = copy.deepcopy(a['request']), copy.deepcopy(b['request'])
            self.assertNotEqual(aa['messages'][0], bb['messages'][0])
            aa['messages'][0] = bb['messages'][0]
            self.assertEqual(aa, bb)
            if a['provider'] == 'deepseek':
                self.assertEqual(aa['thinking'], {'type': 'disabled'})
            else:
                self.assertNotIn('thinking', aa)
            self.assertNotIn('expected', json.loads(aa['messages'][1]['content']))

    def test_allowed_uncertainty_never_turns_an_invalid_report_into_a_pass(self):
        case = next(c for c in validation.build_cases() if c['id'] == 'ambiguous-stop')
        for verdict, expected in [('unavailable', True), ('needs_changes', True), ('passed', False)]:
            scores = validation.score(case, {'parsed': {'checks': [{'id': 'boundary:0', 'verdict': verdict}]}})
            self.assertEqual(scores['boundary:0']['correct'], expected)
        self.assertFalse(validation.score(case, {})['boundary:0']['correct'])
        jobs = validation.build_jobs({'dashscope': 'qwen4-35b-a3b', 'deepseek': 'deepseek-flash'})
        result = {'provider': 'dashscope', 'variant': 'candidate', 'status': 'invalid', 'case': 'failed',
                  'scores': validation.score(case, {})}
        summary = validation.summary([result], jobs)['dashscope-candidate']
        self.assertEqual((summary['planned'], summary['attempted'], summary['valid'], summary['exact_cases']), (12, 1, 0, 0))

    def test_candidate_still_requires_real_unique_evidence_and_all_targets(self):
        data = next(c for c in validation.build_cases() if c['id'] == 'map-note')['input']
        report = {'checks': [{'id': t['id'], 'verdict': 'passed', 'explanation': '正文记录了下一次申请。',
                             'evidence_ids': ['p1'], 'suggestion': ''}
                            for t in validation.baseline.task_review_targets(data)]}
        validation.baseline.parse_model_result(json.dumps(report), 'review', data)
        for ids in ([], ['missing'], ['p1', 'p1']):
            value = copy.deepcopy(report)
            value['checks'][0]['evidence_ids'] = ids
            with self.assertRaises(ValueError):
                validation.baseline.parse_model_result(json.dumps(value), 'review', data)
        report['checks'].pop()
        with self.assertRaises(ValueError):
            validation.baseline.parse_model_result(json.dumps(report), 'review', data)
