"""Offline safeguards for the opt-in synthetic chat benchmark."""
import asyncio
import json
from pathlib import Path
import sys

import httpx

from test_support import OfflineTestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import evaluate_chat_quality as benchmark


class ChatQualityEvaluationTest(OfflineTestCase):
    def test_fixture_is_fixed_and_bounded(self):
        fixture = json.loads(benchmark.FIXTURE.read_text(encoding='utf-8'))
        self.assertEqual(len(fixture['cases']), 4)
        self.assertEqual(sum(len(c['turns']) for c in fixture['cases']), 16)
        self.assertEqual(len({c['id'] for c in fixture['cases']}), 4)
        self.assertTrue(all(c['criteria'] for c in fixture['cases']))

    def test_transport_caps_output_records_usage_and_never_records_credentials(self):
        async def scenario():
            recorder = benchmark.RequestRecorder(self.test_root, max_calls=1)
            def handler(request):
                self.assertEqual(json.loads(request.content)['max_tokens'], 2048)
                self.assertEqual(request.headers['authorization'], 'Bearer secret-token')
                self.assertEqual(int(request.headers['content-length']), len(request.content))
                return httpx.Response(200, json={'choices': [{'message': {'content': 'reply'}, 'finish_reason': 'stop'}],
                                                'usage': {'total_tokens': 42, 'secret': 'do-not-save'}})
            transport = benchmark.RecordingTransport(recorder, httpx.MockTransport(handler))
            async with httpx.AsyncClient(transport=transport) as client:
                await client.post('https://synthetic.invalid/chat/completions', headers={'Authorization': 'Bearer secret-token'},
                                  json={'model': 'stub', 'messages': [{'role': 'user', 'content': 'synthetic'}]})
                with self.assertRaises(benchmark.EvaluationStopped):
                    await client.post('https://synthetic.invalid/chat/completions', json={'messages': []})
            self.assertEqual(len(recorder.calls), 1)
            self.assertEqual(recorder.calls[0]['usage'], {'total_tokens': 42})
            saved = '\n'.join(p.read_text(encoding='utf-8') for p in self.test_root.glob('*.json'))
            for forbidden in ('secret-token', 'do-not-save', 'synthetic.invalid', 'authorization'):
                self.assertNotIn(forbidden, saved)
        asyncio.run(scenario())

    def test_truncated_reply_does_not_pass_integrity(self):
        response, diagnostics = {'diagnostics': {'reply_source': 'remote'}}, {'status': 'succeeded'}
        self.assertTrue(benchmark.turn_integrity(response, diagnostics, [{'status': 'complete'}]))
        self.assertFalse(benchmark.turn_integrity(response, diagnostics, [{'status': 'incomplete'}]))
        self.assertFalse(benchmark.turn_integrity({'diagnostics': {'reply_source': 'mock'}}, diagnostics, [{'status': 'complete'}]))
        self.assertFalse(benchmark.turn_integrity(response, {'status': 'partial'}, [{'status': 'complete'}]))
        self.assertFalse(benchmark.turn_integrity(response, diagnostics, []))

    def test_access_failure_stops_further_requests_without_saving_error_body(self):
        async def scenario():
            recorder = benchmark.RequestRecorder(self.test_root)
            transport = benchmark.RecordingTransport(recorder, httpx.MockTransport(
                lambda request: httpx.Response(401, json={'error': 'private endpoint detail'})))
            async with httpx.AsyncClient(transport=transport) as client:
                await client.post('https://synthetic.invalid/embeddings', json={'model': 'stub', 'input': ['test']})
                with self.assertRaises(benchmark.EvaluationStopped):
                    await client.post('https://synthetic.invalid/embeddings', json={'input': ['test']})
            self.assertTrue(recorder.stop)
            self.assertNotIn('private endpoint detail', json.dumps(recorder.calls))
        asyncio.run(scenario())

    def test_embedding_vectors_are_not_duplicated_into_report(self):
        async def scenario():
            recorder = benchmark.RequestRecorder(self.test_root)
            transport = benchmark.RecordingTransport(recorder, httpx.MockTransport(
                lambda request: httpx.Response(200, json={'data': [{'embedding': [1., 0.]}], 'usage': {'total_tokens': 4}})))
            async with httpx.AsyncClient(transport=transport) as client:
                response = await client.post('https://synthetic.invalid/embeddings', json={'input': ['synthetic']})
                self.assertEqual(response.json()['data'][0]['embedding'], [1., 0.])
            self.assertEqual(recorder.calls[0]['vectors'], 1)
            self.assertNotIn('data', recorder.calls[0])
        asyncio.run(scenario())
