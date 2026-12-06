"""Truncation and malformed analyses must not masquerade as valid empty work."""
import asyncio
import json
from unittest.mock import patch

import httpx

from campus_lite.api import create_app
from campus_lite.llm import LlmClient
from campus_lite.llm_parts.parsing import AnalysisFormatError
from campus_lite.llm_parts.relationship_prompt import repair_context
from campus_lite.schemas import CreateSessionRequest
from campus_lite.storage import Storage
from test_support import OfflineTestCase


STATE = dict(mood='平静', focus='当前问题', energy=.4, resonance_delta=0, evidence='普通提问')


class AnalysisReliabilityTest(OfflineTestCase):
    def client(self):
        client = LlmClient()
        client.provider = dict(name='offline', model='test', api_key='fake', base_url='http://test', timeout_ms=1000)
        return client

    def test_bad_envelopes_never_become_valid_empty_results(self):
        client = self.client()
        for parser, good, bad in (
            (client._parse_memory_json, '[]', ['', '{}', 'null', '{"items": []}', '[', '[null]', 'prose []', '[] []']),
            (client._parse_relationship_events_json, '{"events": []}',
             ['', '{}', 'null', '{"events": []', '{"events": null}', '{"events": [null]}', 'prose {"events": []}']),
        ):
            self.assertEqual(parser(good), [])
            self.assertEqual(parser('```json\n' + good + '\n```'), [])
            for text in bad:
                with self.subTest(text=text), self.assertRaises(AnalysisFormatError):
                    parser(text)

    def test_real_http_boundary_marks_each_truncated_stage_failed_without_advancing_bond(self):
        async def scenario():
            for failed_stage in ('memory', 'state', 'bond'):
                for content in ('', '[]'):  # Even syntactically complete text with length is incomplete.
                    with self.subTest(stage=failed_stage, content=content):
                        client = self.client()
                        storage = Storage(self.test_root / f'{failed_stage}-{len(content)}.db')
                        service = create_app(storage=storage, llm=client).state.chat_service
                        session = service.create_session(CreateSessionRequest(visitor_id='synthetic', character_id='lin_wanzhi'))
                        previous = service.character_bond.default_bond()
                        previous.update(condition_code='repairing', condition_settle_turns=0)
                        storage.upsert_character_bond(session.visitor_id, session.character_id, previous)
                        source = storage.add_message(session.session_id, session.visitor_id, session.character_id, 'user', '一分钟有多少秒？')
                        stages = iter(zip(('memory', 'state', 'bond'), ('[]', json.dumps(STATE), '{"events": []}')))
                        async def handler(request):
                            stage, normal = next(stages)
                            return httpx.Response(200, json={'choices': [{'message': {'content': content if stage == failed_stage else normal},
                                'finish_reason': 'length' if stage == failed_stage else 'stop'}]})
                        original = httpx.AsyncClient
                        with patch('httpx.AsyncClient', side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw)):
                            await service.postprocess.run(session.visitor_id, session.session_id, source, session.character_id,
                                                          '一分钟有多少秒？', '60秒', [], [])
                        diag = json.loads(storage.get_session(session.session_id)['postprocess_diagnostics_json'])
                        self.assertEqual(diag['status'], 'partial')
                        self.assertEqual(diag['stages'][failed_stage]['status'], 'failed')
                        self.assertEqual(diag['stages'][failed_stage]['error_type'], 'IncompleteCompletionError')
                        for stage in {'memory', 'state', 'bond'} - {failed_stage}:
                            self.assertEqual(diag['stages'][stage]['status'], 'succeeded')
                        if failed_stage == 'bond':
                            self.assertFalse(storage.relationship_turn_processed(source))
                            self.assertEqual(service.character_bond.get_bond(session.visitor_id, session.character_id)['condition_settle_turns'], 0)
        asyncio.run(scenario())

    def test_stop_with_invalid_json_or_state_fields_is_an_error(self):
        async def scenario():
            client = self.client()
            card = create_app(storage=Storage(self.test_root / 'card.db'), llm=client).state.chat_service.characters.get('lin_wanzhi')
            with patch.object(client, 'chat_complete', return_value='not JSON'):
                results = [await client.extract_memories_result('hello', 'reply'),
                           await client.score_character_state_result(card, {}, [], 'hello', 'reply', []),
                           await client.extract_relationship_events_result(card, {}, {}, [], 'hello', 'reply', []),
                           await client.analyze_turn_result(card, {}, {}, [], 'hello', 'reply', [])]
            self.assertTrue(all(r.error == 'AnalysisFormatError' for r in results))
            with patch.object(client, 'chat_complete', return_value='{"mood": "only mood"}'):
                result = await client.score_character_state_result(card, {}, [], 'hello', 'reply', [])
                self.assertEqual(result.error, 'AnalysisFormatError')
        asyncio.run(scenario())

    def test_repair_context_uses_actual_previous_exchange_not_an_assistant_promise(self):
        recent = [{'role': 'user', 'content': '只给两个选项'}, {'role': 'assistant', 'content': '散步或看展，由你选择。'}]
        context = repair_context({'condition_code': 'strained'}, recent)
        self.assertEqual(context, dict(requires_repair=True, previous_user_message='只给两个选项',
                                       previous_assistant_reply='散步或看展，由你选择。'))
        self.assertIsNone(repair_context({'condition_code': 'strained'}, [])['previous_assistant_reply'])
        self.assertFalse(repair_context({'condition_code': 'steady'}, recent)['requires_repair'])
