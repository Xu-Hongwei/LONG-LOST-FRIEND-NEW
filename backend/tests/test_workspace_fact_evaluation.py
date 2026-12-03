"""Protocol isolation and traceability, not a claim of model semantic accuracy."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from workspace_fact_evaluation import atomic_messages, parse_atomic, support_messages, parse_support
from evaluate_workspace_facts import jobs


class FactEvaluationTest(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads((ROOT / 'backend/tests/fixtures/workspace_fact_cases.json').read_text(encoding='utf-8'))

    def fact(self, ids):
        return json.dumps({'facts': [{'category': 'event', 'subject': '', 'statement': '蓝色B-9盒子', 'evidence_ids': ids}]})

    def test_disjoint_evidence_keeps_exact_offsets_and_excludes_gap(self):
        body = 'B-9盒子。\n无关文字。\n盒子是蓝色的。'
        fact = parse_atomic(self.fact(['p1', 'p3']), body)['facts'][0]
        self.assertEqual(len(fact['evidence_spans']), 2)
        for span in fact['evidence_spans']:
            self.assertEqual(body[span['start']:span['end']], span['text'])
        self.assertNotIn('无关文字', json.dumps(fact, ensure_ascii=False))

    def test_empty_duplicate_unknown_and_excessive_references_rejected(self):
        for ids in ([], ['p1', 'p1'], ['p9'], ['p1', 'p2', 'p3', 'p4']):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                parse_atomic(self.fact(ids), '正文')

    def test_support_sees_only_cited_text_and_never_gold_labels(self):
        case = self.fixture['support'][0]
        item = json.loads(support_messages([case])[1]['content'])['items'][0]
        self.assertEqual(item['evidence'], ['工作人员给她索引单并说明流程。'])
        self.assertEqual(set(item), {'id', 'statement', 'evidence'})

    def test_support_requires_complete_unique_results(self):
        cases = self.fixture['support'][:2]
        check = {'id': cases[0]['id'], 'verdict': 'supported', 'explanation': '示例'}
        for checks in ([check], [check, check], [dict(check, id='unknown'), check]):
            with self.assertRaises(ValueError):
                parse_support(json.dumps({'checks': checks}), cases)

    def test_parser_does_not_pretend_source_existence_proves_truth(self):
        result = parse_atomic(self.fact(['p1']), '盒子是红色的。')
        self.assertNotIn('status', result)
        self.assertNotIn('verdict', result['facts'][0])

    def test_pairs_share_body_and_requests_omit_acceptance_labels(self):
        work = list(jobs(self.fixture))
        self.assertEqual(len(work), 11)
        for case in self.fixture['extraction']:
            paired = [messages for name, messages, _, _ in work if name.startswith(case['id'] + '-')]
            self.assertEqual(len(paired), 2)
            self.assertEqual(json.loads(paired[0][1]['content']), json.loads(paired[1][1]['content']))
            for messages in paired:
                self.assertNotIn(case['acceptance'], str(messages))

    def test_fact_candidate_never_reads_plan_or_previous_chapters(self):
        self.assertEqual(set(json.loads(atomic_messages('正文')[1]['content'])), {'sources'})

    def test_holdout_only_sends_body_and_retains_both_frozen_protocols(self):
        fixture = json.loads((ROOT / 'backend/tests/fixtures/workspace_fact_holdout.json').read_text(encoding='utf-8'))
        work = list(jobs(fixture))
        self.assertEqual(len(work), 8)
        self.assertEqual(len({name for name, *_ in work}), 8)
        for case in fixture['extraction']:
            self.assertEqual(len(case['essentials']), 6)
            pair = [messages for name, messages, _, _ in work if name.startswith(case['id'] + '-')]
            self.assertEqual(len(pair), 2)
            self.assertEqual(json.loads(pair[0][1]['content']), json.loads(pair[1][1]['content']))
            payload = json.loads(pair[0][1]['content'])
            self.assertEqual(set(payload), {'sources'})
            ids = {s['id'] for s in payload['sources']}
            self.assertEqual(len({e['id'] for e in case['essentials']}), 6)
            for essential in case['essentials']:
                self.assertTrue(set(essential['sources']) <= ids)
