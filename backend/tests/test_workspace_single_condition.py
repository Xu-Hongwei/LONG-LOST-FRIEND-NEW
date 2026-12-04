import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import evaluate_workspace_single_condition as diagnostic


class SingleConditionTest(unittest.TestCase):
    def setUp(self):
        self.jobs = diagnostic.build_jobs({'dashscope': 'qwen4-35b-a3b', 'deepseek': 'deepseek-flash'})
        self.data = next(j['case']['input'] for j in self.jobs if j['id'] == 'archive-application-excerpt')

    def result(self, **kwargs):
        return json.dumps(dict(id='end_state:2', verdict='unsupported',
                               explanation='原文展示了另一个动作。', evidence_ids=['p6'], **kwargs))

    def test_exact_citation_and_single_target_are_preserved(self):
        value = diagnostic.parse_single(self.result(), 'review', self.data)
        self.assertEqual(value['checks'][0]['evidence'], [self.data['sources'][0]['text']])
        self.assertEqual(value['checks'][0]['verdict'], 'unsupported')
        self.assertEqual(value['scope'], 'evidence_support_only')

    def test_invalid_reference_target_schema_or_source_is_rejected(self):
        for field, value in [('id', 'goal'), ('verdict', 'passed'), ('explanation', '  '),
                             ('evidence_ids', []), ('evidence_ids', ['p1']), ('evidence_ids', ['p6', 'p6']),
                             ('unknown', True)]:
            report = json.loads(self.result())
            report[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                diagnostic.parse_single(json.dumps(report), 'review', self.data)
        for change in ('text', 'span'):
            data = copy.deepcopy(self.data)
            if change == 'text':
                data['sources'][0]['text'] += '补写'
            else:
                data['sources'][0]['start'] = -1
            with self.assertRaises(ValueError):
                diagnostic.parse_single(self.result(), 'review', data)

    def test_uncertainty_does_not_turn_into_whole_chapter_failure(self):
        value = json.loads(self.result())
        value.update(verdict='uncertain', evidence_ids=[])
        parsed = diagnostic.parse_single(json.dumps(value), 'review', self.data)
        self.assertEqual(parsed['checks'][0]['verdict'], 'uncertain')
        self.assertNotIn('status', parsed)

    def test_requests_are_bounded_and_do_not_leak_labels_or_hidden_body(self):
        self.assertEqual(len(self.jobs), 40)
        for job in self.jobs:
            request = job['request']
            self.assertEqual(request['max_tokens'], 8192)
            if job['provider'] == 'deepseek':
                self.assertEqual(request['thinking'], {'type': 'disabled'})
            payload = json.loads(request['messages'][1]['content'])
            self.assertNotIn('expected', payload)
            self.assertNotIn('source_body', payload)
            if job['variant'] != 'report':
                self.assertEqual(set(payload), {'target', 'sources', 'coverage'})
                data = job['case']['input']
                for source in payload['sources']:
                    self.assertEqual(data['source_body'][source['start']:source['end']], source['text'])

    def test_same_evidence_opposite_targets_and_missing_controls_are_separate(self):
        jobs = {j['id']: j for j in self.jobs if j['provider'] == 'dashscope'}
        a, b = [jobs[k]['case'] for k in ('archive-application-excerpt', 'archive-question-excerpt')]
        self.assertEqual(a['input']['sources'], b['input']['sources'])
        self.assertNotEqual(a['expected'], b['expected'])
        single = jobs['archive-application-single']['request']
        excerpt = jobs['archive-application-excerpt']['request']
        self.assertEqual(single['messages'][0], excerpt['messages'][0])
        controls = [j for j in self.jobs if j['case']['group'] == 'missing-evidence-control']
        self.assertEqual(len(controls), 4)
        self.assertTrue(all(list(j['case']['expected'].values()) == ['uncertain'] for j in controls))
        summary = diagnostic.summarize([], self.jobs)
        self.assertEqual(summary['single-condition']['dashscope-excerpt']['planned'], 6)
        self.assertEqual(summary['missing-evidence-control']['dashscope-excerpt']['planned'], 2)
