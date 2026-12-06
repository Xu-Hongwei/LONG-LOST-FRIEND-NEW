"""Production prompt contracts: subject fidelity, phase and output envelopes."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

from campus_lite.characters import CharacterStore
from campus_lite.composer import ComposeInput, ContextComposer
from campus_lite.features.relationship.turn import PreparedTurn
from campus_lite.llm import LlmClient
from campus_lite.llm_parts.results import ModelResult
from campus_lite.schemas import MemoryItem
from campus_lite.features.characters.draft import CHARACTER_DRAFT_CORE_PROMPT, CHARACTER_DRAFT_PACK_PROMPT
from campus_lite.features.characters.draft_policy import fallback_character_draft
from campus_lite.response_policy import PRODUCT_CAPABILITIES, RESPONSE_POLICY
from test_support import OfflineTestCase


STATE = dict(mood='平静', focus='本轮问题', energy=.4, resonance_delta=0, evidence='用户提问')


class PromptContractTest(OfflineTestCase):
    def test_character_draft_and_chat_share_capabilities_without_false_memory_promises(self):
        for prompt in (RESPONSE_POLICY, LlmClient().memory_extraction_system_prompt(),
                       CHARACTER_DRAFT_CORE_PROMPT, CHARACTER_DRAFT_PACK_PROMPT):
            self.assertIn(PRODUCT_CAPABILITIES, prompt)
        draft = fallback_character_draft('合成的安静日常交流角色')
        self.assertNotIn('已经记住', draft['opening_line'])
        self.assertIn('不确定的地方会直说', draft['mes_example'])

    def memory(self, subject):
        return MemoryItem(id=subject, memory_type='stable_user_info', memory_scope='session',
            subject=subject, content='职业是星舰舰长', confidence=.9,
            created_at='2026-12-06 00:00:00', updated_at='2026-12-06 00:00:00')

    def test_reply_memory_slots_preserve_subject_and_distinct_record_identity(self):
        composer = ContextComposer()
        roleplay, real = self.memory('roleplay'), self.memory('user')
        slots = composer.compose(ComposeInput(character=CharacterStore().get('shen_yan'),
            recent_messages=[], user_message='现实中我的职业是什么？', memories=[],
            profile_memories=[real], recall_memories=[roleplay]))
        by_key = {slot.key: slot for slot in slots}
        self.assertIn('现实用户', by_key['memory.profile'].content)
        self.assertIn('职业是星舰舰长', by_key['memory.profile'].content)
        self.assertIn('扮演身份，不是现实用户资料', by_key['memory.recall'].content)
        self.assertIn('主体未确认', composer._memory_recall([self.memory('unknown')]))

    def test_prepared_interpretation_preserves_roleplay_and_unknown_subjects(self):
        items = [dict(memory_type='stable_user_info', operation='add', subject=subject,
                      evidence_text='职业是星舰舰长') for subject in ('roleplay', 'unknown')]
        prepared = PreparedTurn('s', 'm', '职业是星舰舰长', {}, ModelResult(items), ModelResult(STATE), ModelResult([]))
        payload = json.loads(prepared.response_context().splitlines()[1])
        self.assertEqual([item['subject'] for item in payload], ['roleplay', 'unknown'])

    def test_combined_prompt_has_only_combined_envelope_and_field_local_abstention(self):
        llm = LlmClient()
        prompt = llm.turn_analysis_system_prompt()
        self.assertIn('{"state": {...}, "bond": [...], "memories": [...]}', prompt)
        for conflicting in ('只输出 JSON 数组', '{"events":', '输出 []', '最近对话和摘要'):
            self.assertNotIn(conflicting, prompt)
        self.assertIn(llm.memory_extraction_rules(), prompt)
        self.assertIn(llm.character_state_rules(), prompt)
        self.assertIn('某节无有效信息不清空其他节', prompt)
        self.assertIn('只输出 JSON 数组', llm.memory_extraction_system_prompt())
        self.assertIn('{"events":', llm.relationship_event_system_prompt())

    def test_legacy_analysis_uses_post_reply_phase_and_preserves_memory_subject(self):
        async def scenario():
            llm = LlmClient()
            llm.provider = {'name': 'offline'}
            complete = AsyncMock(return_value=json.dumps(dict(state=STATE, bond=[], memories=[])))
            with patch.object(llm, 'chat_complete', complete):
                result = await llm.analyze_turn_result(CharacterStore().get('shen_yan'), {}, {}, [],
                    '现实职业是什么？', '还不确定。', [self.memory('roleplay')])
            self.assertIsNone(result.error)
            system, user = complete.call_args.args[0]
            self.assertNotIn('尚无本轮角色回复', system['content'])
            self.assertIn('角色回复生成后', system['content'])
            self.assertIn('subject=roleplay', user['content'])
        asyncio.run(scenario())
