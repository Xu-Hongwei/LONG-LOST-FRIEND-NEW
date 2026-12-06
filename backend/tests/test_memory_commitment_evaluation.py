"""Guard the opt-in commitment benchmark against false-positive results."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys

from test_support import OfflineTestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import evaluate_memory_commitments as benchmark


class CommitmentEvaluationTest(OfflineTestCase):
    def row(self, mid, status='active', **extra):
        return SimpleNamespace(id=mid, status=status, revision=1, memory_type='open_thread', memory_scope='character', **extra)

    def test_invalid_or_discarded_output_cannot_pass(self):
        for raw in ['invalid', '{}', '[{"memory_type":"unknown"}]']:
            self.assertFalse(benchmark.valid_output(raw, []))
        self.assertTrue(benchmark.valid_output('```json\n[]\n```', []))

    def test_failed_transport_stale_copy_or_recall_leak_cannot_pass(self):
        case = dict(completed=['a', 'b'])
        seeded = dict(a='one', b='two')
        result = SimpleNamespace(rejected=[], changed_count=2)
        complete = [self.row('one', 'completed'), self.row('two', 'completed')]
        self.assertTrue(benchmark.grade(case, seeded, complete, [], result, True))
        self.assertFalse(benchmark.grade(case, seeded, complete, [], result, False))
        self.assertFalse(benchmark.grade(case, seeded, complete, ['two'], result, True))
        self.assertFalse(benchmark.grade(case, seeded, [complete[0], self.row('two')], [], result, True))
        self.assertFalse(benchmark.grade(case, seeded, complete + [self.row('new_copy')], [], result, True))

    def test_corpus_covers_completion_and_controls(self):
        cases = json.loads(benchmark.FIXTURE.read_text(encoding='utf-8'))['cases']
        self.assertEqual(len(cases), len({c['id'] for c in cases}))
        self.assertLessEqual(len(cases), 16)
        self.assertTrue({'new_commitment', 'legacy_completion', 'partial_completion', 'quoted_not_done',
                         'hypothetical', 'closed_history', 'explicit_restart'} <= {c['id'] for c in cases})
