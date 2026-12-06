"""Offline checks prevent a failed or empty extraction from passing positive cases."""
import json
from pathlib import Path
import sys

from test_support import OfflineTestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import evaluate_bond_quality as benchmark


class BondQualityEvaluationTest(OfflineTestCase):
    def test_corpus_contains_positive_negative_and_no_growth_controls(self):
        cases = json.loads(benchmark.FIXTURE.read_text(encoding='utf-8'))['cases']
        self.assertLessEqual(len(cases), 24)
        self.assertEqual(len(cases), len({c['id'] for c in cases}))
        labels = {label for c in cases for label in c['expected']}
        self.assertEqual(labels, set(benchmark.EVENT_WEIGHTS))
        self.assertGreater(sum(not c['expected'] for c in cases), 5)

    def test_invalid_or_filtered_model_payload_cannot_pass_contract(self):
        for content in ('broken', 'null', '[]', '{}', '{"events": [{"event_type": "bogus"}]}'):
            self.assertFalse(benchmark.valid_contract(content, []))
        self.assertTrue(benchmark.valid_contract('{"events": []}', []))

    def test_transport_failure_and_zero_for_positive_are_failures(self):
        empty = dict(applied_delta=dict.fromkeys(benchmark.DIMENSIONS, 0.), accepted_events_count=0)
        self.assertFalse(benchmark.grade({'expected': []}, [], empty, False))
        self.assertFalse(benchmark.grade({'expected': ['trust_signal']}, [], empty, True))
        self.assertTrue(benchmark.grade({'expected': []}, [], empty, True))
        positive = dict(applied_delta=dict(empty['applied_delta'], trust_level=.02), accepted_events_count=1)
        self.assertTrue(benchmark.grade({'expected': ['trust_signal']}, [{'event_type': 'trust_signal'}], positive, True))
        wrong = dict(applied_delta=dict(positive['applied_delta'], closeness_level=.01), accepted_events_count=1)
        self.assertFalse(benchmark.grade({'expected': ['trust_signal']}, [{'event_type': 'trust_signal'}], wrong, True))
