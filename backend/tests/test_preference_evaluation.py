"""Calibration must reject empty output on positives and permanent temporary records."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys

from test_support import OfflineTestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import evaluate_memory_preferences as benchmark


class PreferenceEvaluationTest(OfflineTestCase):
    def row(self, **changes):
        return SimpleNamespace(status='active', memory_scope='session', content='两小时安静',
            expires_at='2026-12-06 02:00:00', source_created_at='2026-12-06 00:00:00', **changes)

    def test_temporary_case_requires_correct_lifetime_not_just_successful_request(self):
        case = dict(expected=[dict(horizon='temporary', scope='session', ttl=2)])
        extracted = [dict(memory_type='user_preference', operation='add', preference_horizon='temporary')]
        result = SimpleNamespace(rejected=[])
        row = self.row()
        self.assertTrue(benchmark.grade(case, extracted, result, {'m': row}, None, None, True))
        self.assertFalse(benchmark.grade(case, extracted, result, {'m': row}, None, None, False))
        self.assertFalse(benchmark.grade(case, [], result, {}, None, None, True))
        row.expires_at = None
        self.assertFalse(benchmark.grade(case, extracted, result, {'m': row}, None, None, True))

    def test_no_memory_case_rejects_leak_via_another_type(self):
        case = dict(expected=[])
        result = SimpleNamespace(rejected=[])
        self.assertTrue(benchmark.grade(case, [], result, {}, None, None, True))
        self.assertFalse(benchmark.grade(case, [], result, {'m': self.row()}, None, None, True))
        self.assertFalse(benchmark.grade(case, [dict(memory_type='open_thread')], result, {}, None, None, True))

    def test_fixed_corpus_is_bounded_and_has_positive_and_negative_controls(self):
        cases = json.loads(benchmark.FIXTURE.read_text(encoding='utf-8'))['cases']
        self.assertLessEqual(len(cases), 24)
        self.assertEqual(len(cases), len({c['id'] for c in cases}))
        self.assertGreater(sum(not c['expected'] for c in cases), 4)
        self.assertTrue({'temporary_exception', 'explicit_correction', 'explicit_restore', 'temporary_restore'}
                        <= {c['id'] for c in cases})
