from __future__ import annotations

import json
import math
import re
from typing import Any
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ...schemas import MemoryItem
from ...storage import Storage
from .memory_policy import MEMORY_TYPES, PROFILE_TYPES, MemoryConflict, effective_status, expiration, extraction_scope


PROFILE_MEMORY_TYPES = PROFILE_TYPES
SEMANTIC_RECALL_THRESHOLD = 0.28
KEYWORD_RECALL_THRESHOLD = 0.25


@dataclass
class MemoryApplyResult:
    records: list[tuple[str, str]] = field(default_factory=list)
    changed_count: int = 0
    rejected: list[str] = field(default_factory=list)


class MemoryService:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    def row_to_memory(self, row: Any) -> MemoryItem:
        keys = set(row.keys()) if hasattr(row, "keys") else set()
        return MemoryItem(
            id=row["id"],
            memory_type=row["memory_type"],
            memory_scope=row["memory_scope"] or "session",
            content=row["content"],
            confidence=float(row["confidence"] or 0),
            importance=float(0.5 if row["importance"] is None else row["importance"]),
            source_message_id=row["source_message_id"],
            source_created_at=row["source_created_at"] if "source_created_at" in keys else row["created_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            status=effective_status(row['status'], row['expires_at']),
            subject=row['subject'], expires_at=row['expires_at'], revision=row['revision'],
            evidence_text=row['evidence_text'],
        )

    def list_memories(self, session_id: str) -> list[MemoryItem]:
        session = self.storage.get_session(session_id)
        if not session:
            return []
        return [
            self.row_to_memory(row)
            for row in self.storage.list_memories(session["visitor_id"], session["character_id"], session_id)
        ]

    def profile(self, session_id: str, limit: int = 10) -> list[MemoryItem]:
        session = self.storage.get_session(session_id)
        if not session:
            return []
        return [
            self.row_to_memory(row)
            for row in self.storage.profile_memories(
                session["visitor_id"],
                session["character_id"],
                session_id,
                limit,
            )
        ]

    def recall(
        self,
        session_id: str,
        user_message: str,
        limit: int = 8,
        query_vector: list[float] | None = None,
        embedding_provider: str | None = None,
    ) -> list[MemoryItem]:
        session = self.storage.get_session(session_id)
        if not session:
            return []
        recall_rows = self.storage.search_memories(
            session["visitor_id"],
            session["character_id"],
            session_id,
            user_message,
            limit,
        )
        semantic_rows = []
        semantic_scores: dict[str, float] = {}
        if query_vector and embedding_provider:
            semantic_rows = self.storage.vector_memory_candidates(
                session["visitor_id"],
                session["character_id"],
                session_id,
                embedding_provider,
            )
            semantic_scores = self._semantic_scores(semantic_rows, query_vector)
            semantic_rows = [row for row in semantic_rows if semantic_scores.get(row["id"], 0) >= 0.18]
        memories = self._dedupe([self.row_to_memory(row) for row in [*recall_rows, *semantic_rows]])
        return self._rank_hybrid(memories, user_message, semantic_scores)[:limit]

    def extraction_context(self, session_id: str, user_text: str, character) -> dict:
        # Prioritize relevant candidates, then recent records so short corrections can resolve a target.
        candidates = self.recall(session_id, user_text, limit=12)
        recent = sorted(self.list_memories(session_id), key=lambda item: item.updated_at, reverse=True)
        relevant = self._rank_hybrid(recent, user_text)[:16]
        candidates = self._dedupe([*candidates, *relevant, *recent])
        return dict(character_id=character.id, character_name=character.name, memories=[
            dict(id=item.id, revision=item.revision, content=item.content, memory_type=item.memory_type,
                 memory_scope=item.memory_scope, subject=item.subject, status=item.status, expires_at=item.expires_at)
            for item in candidates
        ][:40])

    def add_extracted(
        self,
        visitor_id: str,
        session_id: str,
        character_id: str,
        source_message_id: str,
        extracted: list[dict[str, Any]],
        memory_context: dict | None = None,
    ) -> list[tuple[str, str]]:
        return self.apply_extracted(visitor_id, session_id, character_id, source_message_id, extracted, memory_context).records

    def apply_extracted(self, visitor_id: str, session_id: str, character_id: str,
                        source_message_id: str, extracted: list[dict[str, Any]], memory_context: dict | None = None) -> MemoryApplyResult:
        with self.storage.transaction():
            session = self.storage.get_session(session_id)
            if not session or session['visitor_id'] != visitor_id or session['character_id'] != character_id or session["frozen"]:
                return MemoryApplyResult(rejected=['session_unavailable'])
            return self._add_extracted(visitor_id, session_id, character_id, source_message_id, extracted, memory_context)

    def _add_extracted(
        self, visitor_id: str, session_id: str, character_id: str,
        source_message_id: str, extracted: list[dict[str, Any]], memory_context: dict | None,
    ) -> MemoryApplyResult:
        result = MemoryApplyResult()
        source = self.storage.user_message_source(source_message_id, visitor_id, character_id, session_id) if source_message_id else None
        source_text = source["content"] if source else ""
        source_time = source['created_at'] if source else datetime.now(timezone.utc).isoformat()
        snapshots = {item['id']: item for item in (memory_context or {}).get('memories', [])}
        for item in extracted:
            if not isinstance(item, dict):
                result.rejected.append('invalid_item')
                continue
            content = str(item.get("content") or "").strip()[:420]
            memory_type = str(item.get("memory_type") or "").strip()
            operation = item.get('operation', 'add')
            if memory_type not in MEMORY_TYPES or operation not in {'add', 'replace', 'retract', 'complete', 'restore'} or (operation in {'add', 'replace'} and not content):
                result.rejected.append('invalid_item')
                continue
            try:
                confidence = float(0.6 if item.get("confidence") is None else item["confidence"])
                importance = float(0.5 if item.get("importance") is None else item["importance"])
            except (TypeError, ValueError):
                result.rejected.append('invalid_scores')
                continue
            if not math.isfinite(confidence) or not math.isfinite(importance):
                result.rejected.append('invalid_scores')
                continue
            if not 0.4 <= confidence <= 1.0 or not 0.35 <= importance <= 1.0:
                result.rejected.append('low_scores')
                continue
            evidence = str(item.get("evidence_text") or "").strip()
            if memory_type in PROFILE_MEMORY_TYPES or operation != 'add':
                if confidence < 0.8 or not evidence or evidence not in source_text:
                    result.rejected.append('ungrounded_change')
                    continue
            ttl = item.get('ttl_hours') if type(item.get('ttl_hours')) is int else None
            if operation != 'add':
                snapshot = snapshots.get(item.get('target_memory_id'))
                target = self.storage.memory_visible_in_session(snapshot['id'], visitor_id, character_id, session_id) if snapshot else None
                if not target or target['revision'] != snapshot['revision']:
                    result.rejected.append('stale_or_unknown_target')
                    continue
                if operation == 'restore':
                    if effective_status(target['status'], target['expires_at']) == 'active' or confidence < .9:
                        result.rejected.append('invalid_restore')
                        continue
                elif target['status'] != 'active':
                    result.rejected.append('inactive_target')
                    continue
                if target['memory_type'] != memory_type or (operation == 'complete' and memory_type != 'open_thread'):
                    result.rejected.append('incompatible_target')
                    continue
                proposed_subject = item.get('subject', 'unknown')
                if (proposed_subject == 'roleplay' and target['subject'] != 'roleplay') or (target['subject'] == 'roleplay' and proposed_subject == 'user'):
                    result.rejected.append('incompatible_subject')
                    continue
                # The model cannot widen scope or promote a roleplay identity by correcting it.
                values = dict(status={'replace': 'active', 'restore': 'active', 'retract': 'retracted', 'complete': 'completed'}[operation],
                              source_message_id=source_message_id, evidence_text=evidence)
                if operation in {'replace', 'restore'}:
                    content = content or target['content']
                    values.update(content=content, confidence=confidence, importance=importance,
                                  expires_at=expiration(memory_type, source_time, ttl))
                try:
                    self.storage.change_memory(target['id'], visitor_id, character_id, session_id,
                                               snapshot['revision'], values, operation, source_message_id)
                except MemoryConflict:
                    result.rejected.append('conflicting_change')
                    continue
                result.changed_count += 1
                if operation in {'replace', 'restore'}:
                    result.records.append((target['id'], content))
                continue
            subject = item.get('subject') if item.get('subject') in {'user', 'roleplay'} else 'unknown'
            scope = extraction_scope(memory_type, subject, item.get('memory_scope'))
            if any(old['memory_scope'] == scope and old['memory_type'] == memory_type
                   and self.storage._normalize_memory_key(old['content']) == self.storage._normalize_memory_key(content)
                   for old in snapshots.values()):
                result.rejected.append('duplicate_snapshot_add')
                continue
            # An add is not permission to overwrite or resurrect a previously edited record.
            if self.storage.memory_add_conflicts(visitor_id, character_id, session_id, scope, memory_type, content):
                result.rejected.append('duplicate_add')
                continue
            memory_id = self.storage.add_memory(
                visitor_id,
                session_id,
                character_id,
                memory_type,
                content,
                confidence,
                source_message_id,
                importance,
                memory_scope=scope, subject=subject, expires_at=expiration(memory_type, source_time, ttl), evidence_text=evidence,
            )
            if memory_id:
                result.records.append((memory_id, content))
                result.changed_count += 1
        return result

    def store_embeddings(self, memory_records: list[tuple[str, str]], vectors: list[list[float]], provider: str | None) -> None:
        if not provider:
            return
        for (memory_id, content), vector in zip(memory_records, vectors):
            self.storage.upsert_embedding("memory", memory_id, provider, vector, expected_content=content)

    def merge_for_prompt(self, profile_memories: list[MemoryItem], recall_memories: list[MemoryItem]) -> list[MemoryItem]:
        return self._dedupe([*profile_memories, *recall_memories])

    def build_pane(self, session_id: str, last_recall: list[MemoryItem] | None = None) -> dict[str, Any]:
        session = self.storage.get_session(session_id)
        memories = self.list_memories(session_id)
        diagnostics = {}
        if session:
            try:
                diagnostics = json.loads(session["postprocess_diagnostics_json"] or "{}")
            except (IndexError, KeyError, TypeError, json.JSONDecodeError):
                diagnostics = {}
        return {
            "session_id": session_id,
            "frozen": bool(session["frozen"]) if session else False,
            "manual_note": session["manual_note"] if session else "",
            "summary": session["recent_summary"] if session else "",
            "memories": [item.model_dump() for item in memories],
            "last_recall": [item.model_dump() for item in (last_recall or [])],
            "prompt_slots": json.loads(session["last_prompt_slots"] or "[]") if session else [],
            "diagnostics": diagnostics,
        }

    def update_recent_summary(self, session_id: str) -> str:
        messages = self.storage.recent_messages(session_id, 10)
        if not messages:
            return ""
        lines = []
        for item in messages[-6:]:
            role = "用户" if item["role"] == "user" else "角色"
            lines.append(f"{role}: {item['content'][:80]}")
        summary = "最近对话摘要：" + " / ".join(lines)
        self.storage.set_summary(session_id, summary)
        return summary

    def _rank_hybrid(
        self,
        memories: list[MemoryItem],
        query: str,
        semantic_scores: dict[str, float] | None = None,
    ) -> list[MemoryItem]:
        query_terms = set(self._terms(query))
        query_compact = self._compact_text(query)
        semantic_scores = semantic_scores or {}
        has_semantic = bool(semantic_scores)

        def score(item: MemoryItem) -> tuple[float, float, float, str]:
            content_terms = set(self._terms(item.content))
            keyword_score = self._keyword_score(query_terms, query_compact, content_terms, item.content)
            semantic_score = max(0.0, min(1.0, semantic_scores.get(item.id, 0.0)))
            is_profile = item.memory_type in PROFILE_MEMORY_TYPES
            if not is_profile and semantic_score < SEMANTIC_RECALL_THRESHOLD and keyword_score < KEYWORD_RECALL_THRESHOLD:
                return (-1.0, item.importance, item.confidence, item.updated_at)
            type_score = {
                "stable_user_info": 1.0,
                "user_preference": 0.85,
                "relationship_progress": 0.7,
                "open_thread": 0.6,
                "recent_emotion": 0.4,
            }.get(item.memory_type, 0)
            scope_score = {"global": 1.0, "character": 0.75, "session": 0.5}.get(item.memory_scope, 0)
            if has_semantic:
                final_score = (
                    semantic_score * 0.42
                    + keyword_score * 0.32
                    + item.importance * 0.14
                    + item.confidence * 0.07
                    + type_score * 0.03
                    + scope_score * 0.02
                )
            else:
                final_score = (
                    keyword_score * 0.55
                    + item.importance * 0.22
                    + item.confidence * 0.10
                    + type_score * 0.08
                    + scope_score * 0.05
                )
            return (final_score, item.importance, item.confidence, item.updated_at)

        ranked = sorted(memories, key=score, reverse=True)
        return [item for item in ranked if score(item)[0] >= 0]

    def _semantic_scores(self, rows: list[Any], query_vector: list[float]) -> dict[str, float]:
        scores: dict[str, float] = {}
        for row in rows:
            try:
                vector = json.loads(row["vector_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            score = self._cosine(query_vector, vector)
            if score > 0:
                scores[row["id"]] = score
        return scores

    def _cosine(self, left: list[float], right: list[float]) -> float:
        if not left or not right or len(left) != len(right):
            return 0.0
        dot = sum(a * b for a, b in zip(left, right))
        left_norm = math.sqrt(sum(a * a for a in left))
        right_norm = math.sqrt(sum(b * b for b in right))
        if not left_norm or not right_norm:
            return 0.0
        return dot / (left_norm * right_norm)

    def _dedupe(self, memories: list[MemoryItem]) -> list[MemoryItem]:
        seen: set[str] = set()
        result: list[MemoryItem] = []
        for item in memories:
            key = f"{item.memory_scope}:{item.memory_type}:{item.content}"
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
        return result

    def _terms(self, text: str) -> list[str]:
        value = (text or "").lower()
        terms: list[str] = []
        for chunk in re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", value):
            if len(chunk) < 2:
                continue
            if re.fullmatch(r"[\u4e00-\u9fff]+", chunk):
                terms.append(chunk)
                terms.extend(chunk[index : index + 2] for index in range(len(chunk) - 1))
            else:
                terms.append(chunk)
        return [term for term in terms if len(term) >= 2]

    def _keyword_score(
        self,
        query_terms: set[str],
        query_compact: str,
        content_terms: set[str],
        content: str,
    ) -> float:
        if not query_terms or not content_terms:
            return 0.0
        overlap = len(query_terms & content_terms)
        overlap_score = min(overlap / 3.0, 1.0)
        content_compact = self._compact_text(content)
        phrase_score = 0.35 if query_compact and content_compact and (query_compact in content_compact or content_compact in query_compact) else 0.0
        return min(overlap_score + phrase_score, 1.0)

    def _compact_text(self, text: str) -> str:
        return re.sub(r"[^\w\u4e00-\u9fff]+", "", (text or "").lower())
