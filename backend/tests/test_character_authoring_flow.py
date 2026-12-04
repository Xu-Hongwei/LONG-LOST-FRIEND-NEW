import json

from fastapi.testclient import TestClient

from campus_lite.api import create_app
from campus_lite.llm import LlmClient
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class CharacterAuthoringFlowTest(OfflineTestCase):
    def test_generated_draft_is_only_saved_explicitly_and_chat_uses_author_edits(self):
        storage = Storage(self.test_root / 'authoring.db')
        # OfflineTestCase clears model configuration and blocks real network I/O.
        app = create_app(storage=storage, llm=LlmClient())
        with TestClient(app) as client:
            resolved = client.post('/api/visitors/resolve', json={'visitor_id': 'author'})
            self.assertEqual(resolved.status_code, 200)
            owner = resolved.json()['visitor_id']
            before = client.get('/api/characters', params={'visitor_id': owner}).json()
            generated = client.post('/api/characters/draft', json={
                'visitor_id': owner, 'prompt': '冷静的空间站领航员', 'setting_type': 'sci_fi',
                'setting_notes': '远航空间站', 'draft_mode': 'complete', 'template': {'name': '林舟'},
            })
            self.assertEqual(generated.status_code, 200)
            self.assertEqual(generated.json()['diagnostics']['source'], 'fallback')
            self.assertEqual(client.get('/api/characters', params={'visitor_id': owner}).json(), before)
            draft = generated.json()['character']
            draft.update(bio='作者最终确认：负责曙光号的导航系统。', likes=['星图', '航行日志'])
            saved = client.post('/api/characters', json={**draft, 'visitor_id': owner})
            self.assertEqual(saved.status_code, 200)
            character = saved.json()
            self.assertEqual(character['bio'], draft['bio'])
            listed = client.get('/api/characters', params={'visitor_id': owner}).json()
            self.assertTrue(any(c['id'] == character['id'] and c['likes'] == draft['likes'] for c in listed))
            session = client.post('/api/sessions', json={'visitor_id': owner, 'character_id': character['id']})
            self.assertEqual(session.status_code, 200)
            self.assertEqual(session.json()['character']['bio'], draft['bio'])
            reply = client.post('/api/chat/send', json={
                'visitor_id': owner, 'session_id': session.json()['session_id'],
                'message': '今天的航线安排是什么？', 'request_key': 'authoring-flow',
            })
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(reply.json()['character_id'], character['id'])
            self.assertIn(draft['bio'], json.dumps(reply.json()['prompt_slots'], ensure_ascii=False))
            self.assertEqual(reply.json()['diagnostics']['reply_source'], 'mock')
