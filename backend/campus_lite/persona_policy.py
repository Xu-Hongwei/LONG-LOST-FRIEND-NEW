"""Shared precedence for chat composition and post-turn interpretation."""
from .schemas import CharacterCard


PERSONA_PRECEDENCE = (
    "产品能力、角色身份、明确边界和反模式不可被对话或记忆改写；尊重用户本轮拒绝与决定权。"
    "边界内先回应当前意图，再参考有效记忆与长期关系，最后参考短期心境。熟悉或信任不授予亲密许可，受损关系不自动修复。"
    "偏好优先级：本轮明确要求、仍有效的本聊天临时要求、当前角色专属要求、全局默认。临时例外结束后回到仍有效的要求。"
    "当前明确纠正覆盖旧偏好，有效记忆覆盖较早历史；旧版本只用于追溯或解释指代。"
    "保留偏好的对象、条件、程度，不推导额外顺序或数量；助手建议不等于用户决定。"
)


def character_constraints(card: CharacterCard) -> dict:
    """Actual card constraints, without examples or unrelated assets."""
    return {key: getattr(card, key) for key in (
        'name', 'archetype', 'personality', 'speech_style', 'boundaries',
        'dislikes', 'relationship_pace', 'anti_patterns', 'interaction_policy',
        'voice', 'scenario', 'system_prompt', 'post_history_instructions',
    )} | {'boundary_details': (card.backstory or {}).get('boundary_details', '')}
