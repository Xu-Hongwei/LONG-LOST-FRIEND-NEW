"""Core response contracts preserve the exact existing service/storage payloads."""
import json
from unittest.mock import patch

from fastapi.exceptions import ResponseValidationError
from fastapi.testclient import TestClient

from campus_lite.api import create_app
from campus_lite.features.chat.service import ChatService
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class CoreResponseContractsTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.store = Storage(self.test_root / 'contracts.db')
        self.client = TestClient(create_app(storage=self.store))
        self.owner, _ = self.store.resolve_visitor('author')

    def test_health_has_explicit_nullable_provider_fields(self):
        response = self.client.get('/api/health')
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(set(value), {'ok', 'instance_id', 'llm_configured', 'llm_provider',
                                     'embedding_configured', 'embedding_provider'})
        self.assertTrue(value['ok'])
        self.assertFalse(value['llm_configured'])
        self.assertIsNone(value['llm_provider'])
        self.assertIsNone(value['embedding_provider'])

    def test_character_crud_and_ownership_keep_storage_shape(self):
        payload = {'visitor_id': self.owner, 'name': '测试角色',
                   'voice': {'sample_lines': ['原话'], 'extension': {'nullable': None, 'nested': [1, True]}},
                   'interaction_policy': {'custom_rule': '保留'}}
        created = self.client.post('/api/characters', json=payload)
        self.assertEqual(created.status_code, 200, created.text)
        card = created.json()
        self.assertEqual(card, self.store.get_character_card(card['id'], self.owner))
        path = '/api/characters/' + card['id']
        updated = self.client.put(path, json={**payload, 'name': '更新名字'})
        self.assertEqual(updated.json(), self.store.get_character_card(card['id'], self.owner))
        self.assertEqual(self.client.get('/api/characters', params={'visitor_id': self.owner}).json(),
                         self.store.list_character_cards(self.owner))
        self.assertNotIn(card['id'], [c['id'] for c in self.client.get('/api/characters').json()])
        self.assertEqual(self.client.put(path, json={**payload, 'visitor_id': 'other'}).status_code, 404)
        self.assertEqual(self.client.delete(path, params={'visitor_id': 'other'}).status_code, 404)
        self.assertEqual(self.client.delete(path, params={'visitor_id': self.owner}).json(), {'deleted': True})
        self.assertEqual(self.client.delete(path, params={'visitor_id': self.owner}).status_code, 404)

    def test_legacy_card_omissions_and_extensions_are_not_rewritten(self):
        card = self.store.create_custom_character(self.owner, {'name': '旧卡'})
        old = {'id': card['id'], 'name': '旧卡', 'setting_type': 'legacy-setting',
               'extension': {'null': None, 'items': [1, False, '文字']}}
        with self.store.connect() as conn:
            conn.execute('UPDATE characters SET card_json=? WHERE id=?', (json.dumps(old), card['id']))
        response = self.client.get('/api/characters', params={'visitor_id': self.owner})
        self.assertEqual(response.status_code, 200, response.text)
        actual = next(c for c in response.json() if c['id'] == card['id'])
        self.assertEqual(actual, {**old, 'origin': 'custom', 'owner_visitor_id': self.owner})
        self.assertNotIn('bio', actual)
        self.assertNotIn('likes', actual)

    def test_export_preserves_raw_session_json_messages_and_snapshot_extensions(self):
        sid = self.store.create_or_get_session(self.owner, 'lin_wanzhi')
        self.store.add_message(sid, self.owner, 'lin_wanzhi', 'user', '  原始消息\n尾部空白  ')
        slots = [{'key': 'historical', 'content': '原文', 'extension': {'nullable': None}}]
        raw_slots = json.dumps(slots, ensure_ascii=False, indent=2)
        with self.store.connect() as conn:
            conn.execute('UPDATE sessions SET frozen=1, last_prompt_slots=?, postprocess_diagnostics_json=? WHERE id=?',
                         (raw_slots, '{"custom": {"items": [null, 1]}}', sid))
        original = ChatService.export_session
        returned = []

        def capture(service, session_id):
            result = original(service, session_id)
            returned.append(result)
            return result

        with patch.object(ChatService, 'export_session', capture):
            response = self.client.get(f'/api/sessions/{sid}/export')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), returned[0])
        value = response.json()
        self.assertEqual(value['session']['frozen'], 1)
        self.assertIs(type(value['session']['frozen']), int)
        self.assertEqual(value['session']['last_prompt_slots'], raw_slots)
        self.assertEqual(value['prompt_slots'], slots)
        self.assertEqual(value['memory_pane']['prompt_slots'], slots)
        self.assertEqual(value['messages'], self.store.session_messages(sid))
        self.assertEqual(self.client.get('/api/sessions/missing/export').status_code, 404)

    def test_export_empty_history_keeps_empty_arrays_and_objects(self):
        sid = self.store.create_or_get_session(self.owner, 'lin_wanzhi')
        result = self.client.get(f'/api/sessions/{sid}/export')
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['messages'], [])
        self.assertEqual(result.json()['prompt_slots'], [])
        self.assertEqual(result.json()['memory_pane']['diagnostics'], {})

    def test_contracts_are_published_and_invalid_known_fields_are_not_coerced(self):
        schema = self.client.app.openapi()
        for path, method in [('/api/health', 'get'), ('/api/characters', 'get'), ('/api/characters', 'post'),
                             ('/api/characters/{character_id}', 'put'), ('/api/characters/{character_id}', 'delete'),
                             ('/api/sessions/{session_id}/export', 'get')]:
            response = schema['paths'][path][method]['responses']['200']['content']['application/json']['schema']
            self.assertTrue('$ref' in response or '$ref' in response.get('items', {}))
        with patch.object(self.store, 'list_character_cards', return_value=[{'id': 123, 'name': 'wrong'}]):
            with self.assertRaises(ResponseValidationError):
                self.client.get('/api/characters')
