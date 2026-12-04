"""Offline checks for frozen diagnostics and safe provider telemetry."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import evaluate_workspace_context as baseline
import evaluate_workspace_diagnostics as diagnostics


class DiagnosticsEvaluationTest(unittest.TestCase):
    def jobs(self):
        return diagnostics.build_jobs({'dashscope': 'qwen-plus-character', 'deepseek': 'deepseek-flash'})

    def test_capacity_control_preserves_all_chapters_and_the_anchor(self):
        full, reduced = self.jobs()[:2]
        anchor = diagnostics.load(baseline.FIXTURE)['anchor']
        for job in (full, reduced):
            previous = job['case']['input']['previous']
            self.assertEqual(len(previous), 12)
            self.assertEqual(sum(anchor in c['accepted_body'] for c in previous), 1)
        self.assertLess(len(baseline.serialize_input(reduced['case']['input'])), 30000)
        self.assertGreater(len(baseline.serialize_input(full['case']['input'])), 55000)

    def test_paired_jobs_change_only_system_prompt_and_alternate_order(self):
        jobs = self.jobs()
        paired = jobs[2:18]
        self.assertEqual(len(jobs), 21)
        self.assertEqual(len(paired), 16)
        for index in range(0, len(paired), 2):
            a, b = paired[index:index + 2]
            self.assertEqual(a['case']['input'], b['case']['input'])
            self.assertEqual(a['case']['expected'], b['case']['expected'])
            self.assertEqual(a['request']['messages'][1:], b['request']['messages'][1:])
            self.assertNotEqual(a['request']['messages'][0], b['request']['messages'][0])
            self.assertEqual(a['request']['max_tokens'], b['request']['max_tokens'])
        self.assertEqual([j['group'] for j in paired[:4]],
                         ['paired-current', 'paired-candidate', 'paired-candidate', 'paired-current'])

    def test_repair_is_a_recorded_failure_and_budget_controls_are_separate(self):
        jobs = self.jobs()
        repair = next(j for j in jobs if j['group'] == 'repair-replay')
        raw = diagnostics.load(diagnostics.REPLAY)['raw']
        with self.assertRaises(ValueError):
            baseline.parse_model_result(raw, 'review', repair['case']['input'])
        self.assertEqual(repair['request']['messages'][-2], {'role': 'assistant', 'content': raw})
        self.assertEqual([j['request']['max_tokens'] for j in jobs[-2:]], [4096, 8192])
        self.assertTrue(all(j['request']['thinking'] == {'type': 'disabled'} for j in jobs if j['provider'] == 'deepseek'))
        self.assertEqual(jobs[-1]['request']['thinking'], {'type': 'disabled'})
        self.assertEqual(jobs[-1]['request']['messages'], jobs[-2]['request']['messages'])

    def test_error_classifier_never_copies_provider_text(self):
        secret = 'secret-key https://private.example/credential'
        for message, category in [(secret + ' Range of input length should be [1, 32768]', 'input_length'),
                                  (secret, 'invalid_parameter')]:
            response = httpx.Response(400, json={'error': {'code': 'InvalidParameter', 'message': message, 'request_id': secret}})
            result = baseline.safe_http_error(response)
            self.assertEqual(result['provider_error_category'], category)
            self.assertNotIn(secret, json.dumps(result))
            if category == 'input_length':
                self.assertEqual(result['reported_input_token_limit'], 32768)
        self.assertEqual(baseline.safe_http_error(httpx.Response(500, text=secret)),
                         {'http_status': 500, 'provider_error_category': 'unknown'})

    def test_reasoning_usage_is_numeric_only(self):
        self.assertEqual(baseline.usage_only({'usage': {'completion_tokens_details': {'reasoning_tokens': 100, 'secret': 'x'}}}),
                         {'reasoning_tokens': 100})
        self.assertEqual(baseline.usage_only({'usage': {'completion_tokens_details': {'reasoning_tokens': 'secret'}}}), {})

    def test_preparation_is_offline_frozen_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            # Keep source paths under the real ROOT; only the output root guard is redirected.
            output = ROOT / 'runtime' / ('test-diagnostics-' + root.name)
            try:
                with patch.object(diagnostics.httpx, 'AsyncClient', side_effect=AssertionError('No network')), \
                     patch.object(diagnostics.subprocess, 'check_output', return_value='test-revision\n'):
                    jobs, out = diagnostics.prepare(output, {'dashscope': 'qwen-plus-character', 'deepseek': 'deepseek-flash'})
                manifest = diagnostics.load(out / 'manifest.json')
                self.assertEqual(manifest['maximum_calls'], 21)
                self.assertEqual(manifest['jobs_sha256'], baseline.digest(jobs))
                for job in jobs:
                    path = out / (job['provider'] + '-' + job['id'] + '.request.json')
                    self.assertEqual(baseline.digest(diagnostics.load(path)), manifest['request_sha256'][job['id']])
                with self.assertRaises(FileExistsError):
                    diagnostics.prepare(output, {'dashscope': 'qwen-plus-character', 'deepseek': 'deepseek-flash'})
            finally:
                import shutil
                resolved = output.resolve()
                resolved.relative_to((ROOT / 'runtime').resolve())
                if resolved.exists():
                    shutil.rmtree(resolved)


if __name__ == '__main__':
    unittest.main()
