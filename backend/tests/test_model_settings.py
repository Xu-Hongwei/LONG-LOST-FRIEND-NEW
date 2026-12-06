"""Requested model defaults and DeepSeek non-thinking mode must reach the wire."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

from campus_lite.llm import LlmClient
from campus_lite.llm_parts.providers import chat_request_options

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from evaluate_workspace_review import provider
from evaluate_workspace_context import request_body


class ModelSettingsTest(unittest.IsolatedAsyncioTestCase):
    def test_qwen_default_and_explicit_override_match_evaluation(self):
        for override, expected in [({}, 'qwen4-35b-a3b'), ({'DASHSCOPE_MODEL': 'explicit-model'}, 'explicit-model')]:
            with patch.dict(os.environ, {'DASHSCOPE_API_KEY': 'dummy', **override}, clear=True):
                self.assertEqual(LlmClient().provider['model'], expected)
                self.assertEqual(provider('dashscope')['model'], expected)

    async def test_deepseek_disabled_option_reaches_direct_and_router_requests(self):
        for name, model_name in [('deepseek', 'custom-alias'), ('router', 'deepseek-flash'), ('dashscope', 'qwen4-35b-a3b')]:
            requests = []
            def handle(request):
                requests.append(json.loads(request.content))
                return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': 'ok'}}]})
            model = LlmClient()
            model.provider = {'name': name, 'model': model_name, 'api_key': 'dummy', 'base_url': 'https://example.invalid', 'timeout_ms': 1000}
            client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            with patch('campus_lite.llm_parts.chat.httpx.AsyncClient', return_value=client):
                self.assertEqual(await model.chat_complete([{'role': 'user', 'content': 'test'}]), 'ok')
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0]['model'], model_name)
            if name == 'dashscope':
                self.assertNotIn('thinking', requests[0])
            else:
                self.assertEqual(requests[0]['thinking'], {'type': 'disabled'})

    def test_direct_evaluation_uses_same_options_without_changing_other_providers(self):
        data = {'settings': {}, 'previous': [], 'body': '正文', 'plan': {'goal': '目标', 'end_state': '结束', 'requirements': [], 'boundaries': []}}
        for name, model in [('deepseek', 'custom-alias'), ('router', 'deepseek-flash'), ('ark', 'ep-test')]:
            request = request_body(model, data, name)
            self.assertEqual(request.get('thinking'), chat_request_options({'name': name, 'model': model}).get('thinking'))

    async def test_qwen4_structured_analysis_disables_thinking_on_wire_only(self):
        for name, model_name, structured, expected in [('dashscope', 'qwen4-35b-a3b', True, False),
                ('dashscope', 'qwen4-35b-a3b', False, None), ('dashscope', 'qwen3-test', True, None),
                ('ark', 'qwen4-35b-a3b', True, None)]:
            requests = []
            def handle(request):
                requests.append(json.loads(request.content))
                return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': '{}'}}]})
            model = LlmClient()
            model.provider = {'name': name, 'model': model_name, 'api_key': 'dummy', 'base_url': 'https://example.invalid', 'timeout_ms': 1000}
            client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            with patch('campus_lite.llm_parts.chat.httpx.AsyncClient', return_value=client):
                await model.chat_complete([{'role': 'user', 'content': 'test'}], response_format={'type': 'json_object'} if structured else None)
            self.assertEqual(requests[0].get('enable_thinking'), expected)
