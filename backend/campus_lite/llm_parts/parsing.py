from __future__ import annotations

import json
import math
import re
from typing import Any

from ..schemas import MemoryType


class AnalysisFormatError(ValueError):
    """An invalid analysis is not a successful analysis with no events."""


def analysis_json(text: str, expected_type):
    # Accept a complete JSON code fence, never salvage an inner [] from a
    # truncated object or surrounding prose.
    value = text.strip()
    fenced = re.fullmatch(r'```(?:json)?\s*([\s\S]*?)\s*```', value, re.IGNORECASE)
    if fenced:
        value = fenced.group(1)
    try:
        raw = json.loads(value)
    except (ValueError, TypeError) as exc:
        raise AnalysisFormatError('Invalid analysis JSON') from exc
    if not isinstance(raw, expected_type):
        raise AnalysisFormatError('Invalid analysis envelope')
    return raw


class LlmParsingMixin:
    def _parse_memory_json(self, text: str, memory_context: dict | None = None) -> list[dict[str, Any]]:
        raw = analysis_json(text, list)
        snapshots = {item['id']: item for item in (memory_context or {}).get('memories', [])}
        for index, item in enumerate(raw):
            # Status/access operations do not create a new type. Recover an omitted
            # redundant field only from the exact supplied target; writer still checks
            # live visibility, revision, evidence, subject and operation eligibility.
            if (isinstance(item, dict) and item.get('memory_type') is None
                    and item.get('operation') in {'retract', 'complete', 'restore', 'share', 'unshare'}
                    and isinstance(item.get('target_memory_id'), str)
                    and not item.get('target_memory_ids')
                    and item['target_memory_id'] in snapshots):
                raw[index] = dict(item, memory_type=snapshots[item['target_memory_id']]['memory_type'])
        cleaned = self._clean_memory_items(raw)
        if raw and not cleaned:
            raise AnalysisFormatError('No valid memory items')
        return cleaned

    def _clean_memory_items(self, raw: Any) -> list[dict[str, Any]]:
        allowed: set[MemoryType] = {
            "stable_user_info",
            "user_preference",
            "open_thread",
            "recent_emotion",
            "relationship_progress",
            "manual_note",
        }
        cleaned: list[dict[str, Any]] = []
        if not isinstance(raw, list):
            return []
        for item in raw:
            if not isinstance(item, dict):
                continue
            memory_type = item.get("memory_type")
            operation = item.get('operation', 'add')
            content = str(item.get("content") or "").strip()
            if memory_type not in allowed or operation not in {'add', 'replace', 'retract', 'complete', 'restore', 'share', 'unshare'}:
                continue
            if operation in {'add', 'replace'} and not content:
                continue
            try:
                confidence = float(0.6 if item.get("confidence") is None else item["confidence"])
                importance = float(0.5 if item.get("importance") is None else item["importance"])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(confidence) or not math.isfinite(importance):
                continue
            cleaned.append({
                "memory_type": memory_type,
                "content": content[:420],
                "confidence": max(0.0, min(1.0, confidence)),
                "importance": max(0.0, min(1.0, importance)),
                "evidence_text": (str(item.get("evidence_text") or "").strip() if memory_type == 'user_preference'
                                  else str(item.get("evidence_text") or "").strip()[:420]),
                'operation': operation,
                'target_memory_id': str(item.get('target_memory_id') or ''),
                # Preserve malformed groups for fail-closed validation, never silently truncate IDs.
                'target_memory_ids': item.get('target_memory_ids'),
                'share_with_character_ids': item.get('share_with_character_ids'),
                'sharing_evidence_text': item.get('sharing_evidence_text'),
                'memory_scope': item.get('memory_scope') if item.get('memory_scope') in {'global', 'character', 'session'} else None,
                'subject': item.get('subject') if item.get('subject') in {'user', 'roleplay'} else 'unknown',
                'ttl_hours': item.get('ttl_hours') if type(item.get('ttl_hours')) is int else None,
                'task_expiry': item.get('task_expiry'),
                'expiry_evidence_text': item.get('expiry_evidence_text'),
                'preference_horizon': item.get('preference_horizon'),
                'preference_target': item.get('preference_target'),
            })
        return cleaned[:5]

    def _parse_state_json(self, text: str) -> dict[str, Any] | None:
        raw = analysis_json(text, dict)
        required = {"mood", "focus", "energy", "resonance_delta", "evidence"}
        if not required.issubset(raw.keys()):
            return None
        if any(not isinstance(raw[key], str) or not raw[key].strip() for key in ('mood', 'focus', 'evidence')):
            return None
        try:
            if any(isinstance(raw[key], bool) or not math.isfinite(float(raw[key]))
                   for key in ('energy', 'resonance_delta')):
                return None
        except (TypeError, ValueError, OverflowError):
            return None
        # Legacy extra instruction fields are ignored, never promoted into state policy.
        return {key: raw[key] for key in required}

    def _parse_relationship_events_json(self, text: str) -> list[dict[str, Any]]:
        raw = analysis_json(text, (list, dict))
        if isinstance(raw, dict):
            raw = raw.get("events")
        if not isinstance(raw, list):
            raise AnalysisFormatError('Missing events array')
        allowed_types = {
            "shared_context",
            "preference_confirmed",
            "trust_signal",
            "emotional_disclosure",
            "boundary_respected",
            "negative_feedback",
            "boundary_violation",
            "repair",
        }
        allowed_grades = {"explicit", "strong", "contextual", "weak"}
        forbidden = {"score", "delta", "confidence", "stage", "familiarity_stage", "resonance"}
        cleaned: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict) or forbidden.intersection(item):
                continue
            event_type = str(item.get("event_type") or "").strip()
            evidence_grade = str(item.get("evidence_grade") or "").strip()
            evidence_text = str(item.get("evidence_text") or "").strip()
            if event_type not in allowed_types or evidence_grade not in allowed_grades or not evidence_text:
                continue
            cleaned.append({
                "event_type": event_type,
                "evidence_grade": evidence_grade,
                "evidence_text": evidence_text[:420],
                **{key: item.get(key, '') for key in ('stance', 'target', 'boundary_fit')},
            })
        if raw and not cleaned:
            raise AnalysisFormatError('No valid relationship events')
        return cleaned[:8]


    def _parse_turn_analysis_json(self, text: str) -> dict[str, Any]:
        raw = analysis_json(text, dict)
        if not {'state', 'bond', 'memories'}.issubset(raw):
            raise AnalysisFormatError('Missing turn analysis fields')
        state = raw.get("state")
        bond = raw.get("bond")
        memories = self._parse_memory_json(json.dumps(raw['memories'], ensure_ascii=False))
        return {
            "state": self._parse_state_json(json.dumps(state, ensure_ascii=False)) if isinstance(state, dict) else None,
            "bond": self._parse_relationship_events_json(json.dumps(bond, ensure_ascii=False)),
            "memories": memories,
        }

    def _clean_relationship_events(self, value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, (list, dict)):
            return []
        return self._parse_relationship_events_json(json.dumps(value, ensure_ascii=False))
