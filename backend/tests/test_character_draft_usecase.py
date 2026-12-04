import asyncio
import copy
import json

from campus_lite.features.characters.draft import GenerateCharacterDraft, CHARACTER_DRAFT_TIMEOUT_MS
from test_support import OfflineTestCase


class CharacterDraftUsecaseTest(OfflineTestCase):
    def test_minimal_model_runs_parts_in_parallel_and_keeps_field_ownership(self):
        async def scenario():
            entered = asyncio.Event()
            calls = []
            class Model:
                provider = True
                def provider_name(self):
                    return 'test-model'
                async def chat_complete(self, messages, **options):
                    calls.append((messages, options))
                    if len(calls) == 2:
                        entered.set()
                    await asyncio.wait_for(entered.wait(), 2)
                    if 'CORE persona' in messages[0]['content']:
                        character = {'name': '星河', 'setting_type': 'campus', 'likes': ['wrong core field']}
                    else:
                        character = {'name': 'wrong pack field', 'likes': ['星图'],
                                     'story_seed_pool': {'places': ['空间站']}}
                    return json.dumps({'character': character})
            result = await GenerateCharacterDraft(Model()).execute('冷静的领航员', setting_type='sci_fi')
            self.assertEqual(result.value['name'], '星河')
            self.assertEqual(result.value['likes'], ['星图'])
            self.assertEqual(result.value['setting_type'], 'sci_fi')
            self.assertEqual(result.value['story_seed_pool']['places'], ['空间站'])
            self.assertEqual(result.diagnostics['source'], 'remote')
            self.assertEqual(result.diagnostics['provider'], 'test-model')
            self.assertIsNone(result.error)
            self.assertEqual(calls[0][0][1], calls[1][0][1])
            for _, options in calls:
                self.assertEqual(options, {'timeout_ms': CHARACTER_DRAFT_TIMEOUT_MS,
                    'response_format': {'type': 'json_object'}, 'temperature': 0.55})
        asyncio.run(scenario())

    def test_unconfigured_fallback_preserves_complete_and_rewrite_rules_without_model_calls(self):
        async def scenario():
            class Offline:
                provider = None
                def provider_name(self):
                    raise AssertionError('No provider lookup expected')
                async def chat_complete(self, *args, **kwargs):
                    raise AssertionError('No transport call expected')
            template = {'name': '林舟', 'setting_type': 'sci_fi', 'setting_notes': '空间站',
                        'bio': '这是旧角色的特定经历。', 'likes': ['旧喜好']}
            original = copy.deepcopy(template)
            generator = GenerateCharacterDraft(Offline())
            complete = await generator.execute('新的领航员设定', template, 'sci_fi')
            rewrite = await generator.execute('新的领航员设定', template, 'sci_fi', draft_mode='rewrite')
            self.assertEqual(complete.value['bio'], template['bio'])
            self.assertNotEqual(rewrite.value['bio'], template['bio'])
            self.assertEqual(rewrite.value['name'], template['name'])
            self.assertEqual(rewrite.value['setting_notes'], template['setting_notes'])
            self.assertEqual(template, original)
            for result in (complete, rewrite):
                self.assertEqual(result.error, 'llm_not_configured')
                self.assertEqual(result.diagnostics['source'], 'fallback')
        asyncio.run(scenario())

    def test_core_failure_keeps_remote_pack_and_both_invalid_return_fallback(self):
        async def scenario():
            class Model:
                provider = True
                invalid = False
                def provider_name(self):
                    return 'test-model'
                async def chat_complete(self, messages, **options):
                    if self.invalid:
                        return 'not JSON'
                    if 'CORE persona' in messages[0]['content']:
                        raise TimeoutError('private transport detail')
                    return '{"character":{"likes":["雨夜星图"]}}'
            model = Model()
            generator = GenerateCharacterDraft(model)
            with self.assertLogs('campus_lite.features.characters.draft', level='WARNING'):
                partial = await generator.execute('领航员', setting_type='sci_fi')
            self.assertEqual(partial.value['likes'], ['雨夜星图'])
            self.assertEqual(partial.diagnostics['source'], 'partial')
            self.assertEqual(partial.diagnostics['core_error'], 'TimeoutError')
            self.assertIsNone(partial.error)
            self.assertNotIn('private transport detail', json.dumps(partial.diagnostics))
            model.invalid = True
            fallback = await generator.execute('领航员', setting_type='sci_fi')
            self.assertEqual(fallback.diagnostics['source'], 'fallback')
            self.assertEqual(fallback.error, 'InvalidCharacterDraftJson')
            self.assertTrue(fallback.value['voice']['sample_lines'])
            self.assertEqual(partial.diagnostics['source'], 'partial')
        asyncio.run(scenario())

    def test_rewrite_request_only_sends_anchors_without_mutating_input(self):
        async def scenario():
            requests = []
            class Model:
                provider = True
                def provider_name(self):
                    return 'test-model'
                async def chat_complete(self, messages, **options):
                    requests.append(messages[1]['content'])
                    return '{"character":{"name":"林舟"}}'
            template = {'name': '林舟', 'setting_type': 'sci_fi', 'setting_notes': '空间站',
                        'bio': 'DO_NOT_SEND_OLD_BIO', 'voice': {'sample_lines': ['OLD_VOICE']}}
            original = copy.deepcopy(template)
            await GenerateCharacterDraft(Model()).execute('新的设定', template, 'sci_fi', draft_mode='rewrite')
            self.assertEqual(len(requests), 2)
            for request in requests:
                self.assertIn('林舟', request)
                self.assertIn('空间站', request)
                self.assertNotIn('DO_NOT_SEND_OLD_BIO', request)
                self.assertNotIn('OLD_VOICE', request)
            self.assertEqual(template, original)
        asyncio.run(scenario())

    def test_cancelling_usecase_cancels_both_requests_instead_of_returning_fallback(self):
        async def scenario():
            entered = asyncio.Event()
            active, cancelled = [], []
            class Model:
                provider = True
                def provider_name(self):
                    return 'test-model'
                async def chat_complete(self, messages, **options):
                    active.append(messages[0]['content'])
                    if len(active) == 2:
                        entered.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        cancelled.append(messages[0]['content'])
                        raise
            task = asyncio.create_task(GenerateCharacterDraft(Model()).execute('领航员'))
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertCountEqual(cancelled, active)
        asyncio.run(scenario())
