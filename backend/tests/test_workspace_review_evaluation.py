"""Offline validation for the opt-in review benchmark and experimental grounding."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from evaluate_workspace_review import score
from workspace_review_grounding import basis_sources, grounded_messages, parse_grounded
from campus_lite.features.novel.workspace_execution import review_targets


class ReviewEvaluationTest(unittest.TestCase):
    def setUp(self):
        self.cases = json.loads((ROOT / 'backend/tests/fixtures/workspace_review_cases.json').read_text(encoding='utf-8'))['cases']
        self.data = copy.deepcopy(next(c for c in self.cases if c['id'] == 'holdout_invented_donor')['input'])

    def report(self):
        return {'clue_claims': [], 'checks': [
            {'id': target['id'], 'verdict': 'passed', 'explanation': '待校验判断', 'evidence_ids': ['p1']}
            for target in review_targets(self.data['plan'])]}

    def claim(self, **extra):
        return {'statement': '登记卡记载捐赠人周延', 'evidence_ids': ['p1'], 'basis_ids': [],
                'relation': 'unsupported', 'explanation': '上游未给出此身份', **extra}

    def test_current_body_cannot_be_used_as_upstream_evidence(self):
        value = self.report(); value['clue_claims'] = [self.claim(basis_ids=['p1'], relation='supported')]
        with self.assertRaises(ValueError): parse_grounded(json.dumps(value), self.data)
        self.assertTrue(all(s['id'].startswith(('setting:', 'previous:', 'plan:')) for s in basis_sources(self.data)))

    def test_unsupported_clue_overrides_contradictory_overall_pass(self):
        value = self.report(); value['clue_claims'] = [self.claim()]
        result = parse_grounded(json.dumps(value), self.data)
        self.assertEqual(result['status'], 'needs_changes')
        self.assertEqual(next(c for c in result['checks'] if c['id'] == 'clue_consistency')['verdict'], 'needs_changes')

    def test_supported_claim_requires_real_unique_upstream_reference(self):
        for ids in ([], ['setting:missing:p1'], ['setting:worldview:p1'] * 2):
            value = self.report(); value['clue_claims'] = [self.claim(basis_ids=ids, relation='supported')]
            with self.assertRaises(ValueError): parse_grounded(json.dumps(value), self.data)

    def test_uncertain_claim_cannot_become_passed(self):
        value = self.report(); value['clue_claims'] = [self.claim(relation='uncertain')]
        result = parse_grounded(json.dumps(value), self.data)
        self.assertEqual(result['status'], 'unavailable')

    def test_all_frozen_labels_refer_to_real_targets(self):
        for case in self.cases:
            ids = {target['id'] for target in review_targets(case['input']['plan'])}
            self.assertTrue(set(case['expected']) <= ids | {'*'})

    def test_benchmark_counts_false_alarm_on_clean_control(self):
        result = {'checks': [{'id': 'goal', 'verdict': 'passed'}, {'id': 'continuity', 'verdict': 'needs_changes'}]}
        scored = score(result, {'*': 'passed'})
        self.assertTrue(scored['goal']['correct']); self.assertFalse(scored['continuity']['correct'])

    def test_grounding_preserves_inputs_and_marks_plan_as_permission(self):
        before = copy.deepcopy(self.data)
        messages = grounded_messages(self.data)
        source = json.loads(messages[1]['content'])
        self.assertEqual(self.data, before)
        self.assertEqual(source['settings'], before['settings'])
        self.assertTrue(all(s['role'] == 'current_plan_permission_not_completed_event' for s in source['basis_sources'] if s['id'].startswith('plan:')))
