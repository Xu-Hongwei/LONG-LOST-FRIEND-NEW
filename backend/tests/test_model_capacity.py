"""Provider capacity errors must be precise and safe, without changing request bodies."""
import json
import unittest
from unittest.mock import patch

import httpx

from campus_lite.llm import LlmClient
from campus_lite.llm_parts.errors import ModelInputCapacityError, input_capacity_error


class ModelCapacityTest(unittest.IsolatedAsyncioTestCase):
    async def call(self, status, payload, messages):
        requests = []
        def handle(request):
            requests.append(json.loads(request.content))
            return httpx.Response(status, json=payload)
        model = LlmClient()
        model.provider = {'name': 'test', 'model': 'test', 'api_key': 'dummy',
                          'base_url': 'https://private.invalid', 'timeout_ms': 1000}
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with patch('campus_lite.llm_parts.chat.httpx.AsyncClient', return_value=client):
            try:
                result = await model.chat_complete(messages, require_complete=True)
            except Exception as error:
                result = error
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]['messages'], messages)
        return result

    async def test_capacity_is_typed_without_remote_text_or_hidden_retry(self):
        result = await self.call(400, {'error': {'code': 'InvalidParameter',
            'message': 'Range of input length should be [1, 32768] secret-token https://private.invalid'}},
            [{'role': 'user', 'content': '完整前文' * 15000}])
        self.assertIsInstance(result, ModelInputCapacityError)
        self.assertEqual(result.token_limit, 32768)
        self.assertNotIn('secret-token', str(result))
        self.assertNotIn('private.invalid', str(result))
        self.assertIsNone(result.__cause__)

    async def test_other_provider_errors_keep_their_original_error_type(self):
        for status, error in [(400, {'message': 'max_tokens invalid'}),
                              (401, {'message': 'Range of input length should be [1, 32768]'}),
                              (429, {'code': 'context_length_exceeded'}),
                              (500, {'message': 'Range of input length should be [1, 32768]'})]:
            result = await self.call(status, {'error': error}, [])
            self.assertIsInstance(result, httpx.HTTPStatusError)
            self.assertEqual(result.response.status_code, status)

    async def test_success_response_is_unchanged(self):
        result = await self.call(200, {'choices': [{'finish_reason': 'stop', 'message': {'content': ' 正文 '}}]}, [])
        self.assertEqual(result, '正文')

    def test_explicit_context_code_and_malformed_errors(self):
        result = input_capacity_error(httpx.Response(400, json={'error': {'code': 'context_length_exceeded'}}))
        self.assertIsInstance(result, ModelInputCapacityError)
        self.assertIsNone(result.token_limit)
        for payload in ([], {'error': 'secret'}, {'error': {'message': 32768}},
                        {'error': {'message': 'Range of output length should be [1, 4096]'}},
                        {'error': {'message': 'Range of input length should be [1, 0]'}}):
            self.assertIsNone(input_capacity_error(httpx.Response(400, json=payload)))
        self.assertIsNone(input_capacity_error(httpx.Response(400, text='not json')))
