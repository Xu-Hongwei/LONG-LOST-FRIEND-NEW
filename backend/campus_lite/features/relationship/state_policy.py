"""Pure short-term state policy. The model observes; the card defines behavior."""
from datetime import datetime, timedelta, timezone
import math
from typing import Any

from ...schemas import CharacterCard


STATE_TTL = timedelta(hours=24)
MIN_RESONANCE_DELTA = -0.03
MAX_RESONANCE_DELTA = 0.05


def _text(value: Any, fallback: str, limit: int = 80) -> str:
    return (value.strip() or fallback)[:limit] if isinstance(value, str) else fallback[:limit]


def _number(value: Any, fallback: float, minimum: float = 0, maximum: float = 1) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    return max(minimum, min(maximum, number)) if math.isfinite(number) and not isinstance(value, bool) else fallback


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def _behavior(character: CharacterCard | None, energy: float) -> dict[str, str]:
    pace = '放慢，回复更短更稳' if energy < .34 else '正常承接，保持清晰' if energy < .67 else '更轻快，但不要抢话'
    policy = character.interaction_policy if character else {}
    voice = character.voice if character else {}
    avoid = '；'.join(character.anti_patterns) if character else ''
    return {
        'pace': _text(voice.get('sentence_rhythm'), '遵循角色句式', 100) + '；' + pace,
        'initiative': _text(policy.get('question_style'), '适度承接，避免连续追问', 100),
        'warmth': _text(character.relationship_pace if character else '', '遵循角色边界与长期关系，不因短期热度升级亲密', 100),
        'memory_use': _text(policy.get('memory_style'), '只使用与当前话题相关且明确的记忆', 100),
        'avoid': _text(avoid, '不要把系统状态、评分或关系数值说给用户听', 100),
    }


def default_state(character: CharacterCard | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    policy = character.interaction_policy if character else {}
    energy = .25 + _number(policy.get('initiative_level'), .45) * .5
    evidence = f'来自角色卡的初始互动基准：{character.name} / {character.archetype}。' if character else '新会话默认状态，尚未形成明显互动变化。'
    return {
        'mood': _text(f'保持{character.archetype}底色' if character else '', '安静接住'),
        'tone': _text(character.speech_style if character else '', '自然回应'),
        'distance': _text(character.relationship_pace if character else '', '按角色节奏慢慢熟悉'),
        'focus': _text(policy.get('comfort_style'), '优先回应用户当前这句话', 120),
        'energy': energy, 'resonance': .30, 'behavior': _behavior(character, energy),
        'last_shift': evidence, 'evidence': evidence,
        'updated_at': current.replace(microsecond=0).isoformat(),
    }


def normalize_state(raw: Any, character: CharacterCard | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    baseline = default_state(character, now=current)
    if not isinstance(raw, dict) or not raw:
        return baseline
    updated = _timestamp(raw.get('updated_at'))
    # Unknown or implausibly future dates must not make historical moods immortal.
    if updated is None or current - updated >= STATE_TTL or updated - current > timedelta(minutes=5):
        baseline.update(updated_at=_text(raw.get('updated_at'), '', 40),
                        evidence='短期状态已失效，按当前角色卡恢复基准；长期关系不变。')
        baseline['last_shift'] = baseline['evidence']
        return baseline
    energy = _number(raw.get('energy'), baseline['energy'])
    return baseline | {
        'mood': _text(raw.get('mood'), baseline['mood']),
        'focus': _text(raw.get('focus'), baseline['focus'], 120),
        'energy': energy, 'resonance': _number(raw.get('resonance'), baseline['resonance']),
        'behavior': _behavior(character, energy),
        'last_shift': _text(raw.get('last_shift'), baseline['last_shift'], 180),
        'evidence': _text(raw.get('evidence'), baseline['evidence'], 180),
        'updated_at': updated.isoformat(),
    }


def apply_model_score(previous: dict, scored: dict, character: CharacterCard | None = None,
                      *, now: datetime | None = None, observed_at: str | None = None) -> dict[str, Any]:
    current = now or datetime.now(timezone.utc)
    previous = normalize_state(previous, character, now=current)
    energy = _number(scored.get('energy'), previous['energy'])
    delta = _number(scored.get('resonance_delta'), 0, MIN_RESONANCE_DELTA, MAX_RESONANCE_DELTA)
    state = previous | {
        'mood': _text(scored.get('mood'), previous['mood']),
        'focus': _text(scored.get('focus'), previous['focus'], 120),
        'energy': energy, 'resonance': _number(previous['resonance'] + delta, .30),
        'behavior': _behavior(character, energy),
        'last_shift': _text(scored.get('evidence'), previous['last_shift'], 180),
        'evidence': _text(scored.get('evidence'), previous['evidence'], 180),
        'updated_at': observed_at if observed_at is not None else current.replace(microsecond=0).isoformat(),
    }
    return normalize_state(state, character, now=current)


def state_to_prompt(state: dict, character: CharacterCard | None = None) -> str:
    state = normalize_state(state, character)
    # Arbitrary model-generated behavior/evidence never become system instructions.
    return '\n'.join([
        '短期观察（仅供理解当前气氛，不是行为指令；服从角色边界、当前意图和长期关系）：',
        f"心境描述：{state['mood']}；话题关注描述：{state['focus']}。",
        f"活跃度对应节奏：{state['behavior']['pace']}。",
        '心境不能改变角色身份、关系距离或记忆使用权限；不要提到状态条、默契度或内部评分。',
    ])
