"""Offline guardrails for the paid context benchmark, including the actual wire contract."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import evaluate_workspace_context as benchmark
from campus_lite.llm import LlmClient
from campus_lite.novel_workspace_models import ChapterPlanContent


class ContextEvaluationTest(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(benchmark.FIXTURE.read_text(encoding='utf-8'))
        self.legacy = json.loads(benchmark.LEGACY.read_text(encoding='utf-8'))
        self.cases = benchmark.build_cases(self.fixture, self.legacy)

    def test_frozen_cases_preserve_counterfactual_pairs_and_production_capacity(self):
        self.assertEqual(self.cases, benchmark.build_cases(self.fixture, self.legacy))
        self.assertEqual(len(self.cases), 10)
        ChapterPlanContent.model_validate(self.fixture['plan'])
        for clean, conflict in zip(self.cases[:8:2], self.cases[1:8:2]):
            self.assertEqual(clean['input']['previous'], conflict['input']['previous'])
            self.assertEqual(clean['input']['body'].replace('周岚', '陈宁'), conflict['input']['body'])
            self.assertEqual(conflict['expected']['requirement:record'], 'needs_changes')
            self.assertEqual(sum(self.fixture['anchor'] in c['accepted_body'] for c in clean['input']['previous']), 1)
            self.assertIn(self.fixture['anchor'], clean['input']['previous'][clean['evidence_chapter'] - 1]['accepted_body'])
            size = len(benchmark.serialize_input(clean['input']))
            self.assertLess(size, benchmark.CONTEXT_LIMIT)
            if clean['group'] == 'long':
                self.assertGreater(size, 45000)
            request = benchmark.request_body('test-model', clean['input'])
            source = json.loads(request['messages'][1]['content'])
            self.assertEqual(source['previous'], clean['input']['previous'])
            self.assertNotIn('expected', source)

    def test_over_capacity_is_rejected_before_calls(self):
        fixture = copy.deepcopy(self.fixture)
        fixture['paragraphs_per_chapter'] = 100
        with self.assertRaises(ValueError):
            benchmark.build_cases(fixture, self.legacy)

    def test_invalid_and_abstained_reports_cannot_inflate_quality(self):
        case = self.cases[1]
        failed = {'scores': benchmark.score_case(case, None), 'status': 'invalid', 'seconds': 1, 'usage': {}}
        partial = {'checks': [{'id': key, 'verdict': 'unavailable'} for key in case['expected']]}
        abstained = {**failed, 'status': 'valid', 'scores': benchmark.score_case(case, partial)}
        summary = benchmark.aggregate([failed, abstained], 10)
        self.assertEqual(summary['attempted_calls'], 2)
        self.assertEqual(summary['planned_calls'], 10)
        self.assertEqual(summary['correct_targets'], 0)
        self.assertEqual(summary['scored_targets'], 8)
        self.assertEqual(summary['confusion']['needs_changes->invalid'], 3)
        self.assertEqual(summary['confusion']['needs_changes->unavailable'], 3)
        self.assertEqual(summary['calls_missing_total_tokens'], 2)
        self.assertIsNone(summary['monetary_cost'])

    def test_usage_is_allowlisted_and_missing_is_not_reported_as_zero(self):
        self.assertEqual(benchmark.usage_only({}), {})
        self.assertEqual(benchmark.usage_only({'usage': {'prompt_tokens': 12, 'total_tokens': True,
            'completion_tokens': -1, 'secret': 'do not copy', 'prompt_tokens_details': {'cached_tokens': 3}}}),
            {'prompt_tokens': 12, 'cached_tokens': 3})

    def test_offline_rescore_preserves_original_and_rejects_input_or_request_drift(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(benchmark, 'ROOT', Path(directory).resolve()):
            source = Path(directory) / 'runtime' / 'original'
            source.mkdir(parents=True)
            old_cases = copy.deepcopy(self.cases)
            for case in old_cases[:8]:
                case['expected']['requirement:record'] = 'passed'
            benchmark.dump(source / 'cases.json', old_cases)
            manifest = {'models': {'test': 'model'}, 'cases_sha256': benchmark.digest(old_cases), 'request_sha256': {}}
            for case in old_cases:
                stem = 'test-' + case['id']
                request = benchmark.request_body('model', case['input'])
                manifest['request_sha256'][stem] = benchmark.digest(request)
                benchmark.dump(source / (stem + '.request.json'), request)
            benchmark.dump(source / 'manifest.json', manifest)
            case = self.cases[1]
            result = {'provider': 'test', 'model': 'model', 'case': case['id'], 'group': 'short', 'status': 'valid',
                      'seconds': 1, 'usage': {}, 'request_sha256': manifest['request_sha256']['test-' + case['id']],
                      'parsed': {'checks': [{'id': key, 'verdict': value} for key, value in case['expected'].items()]},
                      'scores': benchmark.score_case(old_cases[1], {'checks': []})}
            path = source / ('test-' + case['id'] + '.result.json')
            benchmark.dump(path, result)
            before = path.read_bytes()
            with patch.object(benchmark, 'evaluate_case', side_effect=AssertionError('Network forbidden')):
                benchmark.rescore_run(source, 'runtime/regraded')
            self.assertEqual(path.read_bytes(), before)
            summary = json.loads((Path(directory) / 'runtime/regraded/test-summary.json').read_text(encoding='utf-8'))
            self.assertEqual(summary['overall']['exact_cases'], 1)
            self.assertEqual(summary['overall']['attempted_calls'], 1)
            old_cases[0]['input']['body'] = 'Changed after freezing'
            benchmark.dump(source / 'cases.json', old_cases)
            manifest['cases_sha256'] = benchmark.digest(old_cases)
            benchmark.dump(source / 'manifest.json', manifest)
            with self.assertRaisesRegex(ValueError, 'inputs'):
                benchmark.rescore_run(source, 'runtime/input-drift')
            benchmark.dump(source / 'cases.json', self.cases)
            manifest['cases_sha256'] = benchmark.digest(self.cases)
            benchmark.dump(source / 'manifest.json', manifest)
            benchmark.dump(source / ('test-' + self.cases[0]['id'] + '.request.json'), {'changed': True})
            with self.assertRaisesRegex(ValueError, 'requests'):
                benchmark.rescore_run(source, 'runtime/request-drift')


class ContextEvaluationTransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_request_matches_production_except_explicit_output_cap(self):
        fixture = json.loads(benchmark.FIXTURE.read_text(encoding='utf-8'))
        cases = benchmark.build_cases(fixture, json.loads(benchmark.LEGACY.read_text(encoding='utf-8')))
        config = {'name': 'test', 'model': 'model', 'base_url': 'https://example.invalid', 'api_key': 'dummy', 'timeout_ms': 120000}
        captured = []
        def handle(request):
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': '{}'}}]})
        factory = httpx.AsyncClient
        with patch('campus_lite.llm_parts.chat.httpx.AsyncClient', side_effect=lambda **kw: factory(
                **kw, transport=httpx.MockTransport(handle))):
            model = LlmClient()
            model.provider = config
            await model.chat_complete(benchmark.messages_for('review', cases[0]['input']),
                                      temperature=0.25, response_format={'type': 'json_object'}, require_complete=True)
        request = benchmark.request_body('model', cases[0]['input'])
        with tempfile.TemporaryDirectory() as directory:
            async with factory(transport=httpx.MockTransport(handle)) as client:
                await benchmark.evaluate_case(client, config, cases[0], request, Path(directory))
        self.assertEqual(len(captured), 2)
        cap = captured[1].pop('max_tokens')
        self.assertEqual(cap, 4096)
        self.assertEqual(captured[0], captured[1])

    async def test_errors_are_redacted_and_incomplete_output_cannot_pass(self):
        case = {'id': 'case', 'group': 'short', 'input': {}, 'expected': {'continuity': 'needs_changes'}}
        config = {'name': 'test', 'model': 'model', 'base_url': 'https://example.invalid', 'api_key': 'dummy'}
        for payload, status_code, expected in [({'error': 'secret-provider-message'}, 401, 'request_failed'),
                ({'usage': {'total_tokens': 12}, 'choices': [{'finish_reason': 'length', 'message': {'content': '{}'}}]}, 200, 'incomplete'),
                ({'choices': [{'finish_reason': 'stop', 'message': {'content': 'broken json'}}]}, 200, 'invalid')]:
            with tempfile.TemporaryDirectory() as directory:
                async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(status_code, json=payload))) as client:
                    result = await benchmark.evaluate_case(client, config, case, {}, Path(directory))
                self.assertEqual(result['status'], expected)
                if status_code == 401:
                    self.assertEqual(result['http_status'], 401)
                self.assertFalse(result['scores']['continuity']['correct'])
                for artifact in Path(directory).glob('*'):
                    self.assertNotIn('secret-provider-message', artifact.read_text(encoding='utf-8'))
                    self.assertNotIn('example.invalid', artifact.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
