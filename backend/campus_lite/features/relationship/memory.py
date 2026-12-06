from __future__ import annotations

import json
import math
from contextlib import closing
from typing import Any
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ...schemas import MemoryItem
from ...storage import Storage
from ...persona_policy import character_constraints
from .memory_policy import COMPLETABLE_TYPES, MEMORY_TYPES, PROFILE_TYPES, MemoryConflict, effective_status, expiration, extraction_scope
from .memory_retrieval import MemoryRanker, select_memories
from .memory_tasks import MemoryTasks
from .memory_history import MemoryHistory


PROFILE_MEMORY_TYPES = PROFILE_TYPES


@dataclass
class MemoryApplyResult:
    records: list[tuple[str, str]] = field(default_factory=list)
    changed_count: int = 0
    rejected: list[str] = field(default_factory=list)


class MemoryService:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        self.tasks = MemoryTasks(storage)
        self.history = MemoryHistory(storage)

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
            task_participants=(json.loads(row['task_participants_json']) if 'task_participants_json' in keys else
                               self.tasks.participants(row['id'])) if row['memory_type'] == 'open_thread' else [],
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
        if limit <= 0:
            return []
        session = self.storage.get_session(session_id)
        if not session:
            return []
        with closing(self.storage.iter_recall_memories(
            session['visitor_id'], session['character_id'], session_id, embedding_provider,
        )) as rows:
            selected = select_memories(rows, user_message, limit, query_vector if embedding_provider else None)
        return [self.row_to_memory(row) for row in selected]

    def extraction_context(self, session_id: str, user_text: str, character) -> dict:
        # Prioritize relevant candidates, then recent records so short corrections can resolve a target.
        candidates = self.recall(session_id, user_text, limit=12)
        recent = sorted(self.list_memories(session_id), key=lambda item: item.updated_at, reverse=True)
        relevant = self._rank_hybrid(recent, user_text)[:16]
        candidates = self._dedupe([*candidates, *relevant, *recent])
        session = self.storage.get_session(session_id)
        return dict(character_id=character.id, character_name=character.name,
                    preference_references=self.history.preference_references(session_id, candidates[:40]),
                    character_constraints=character_constraints(character),
                    share_candidates=[item for item in self.tasks.candidates(session['visitor_id'])
                                      if item['id'] != character.id] if session else [], memories=[
            dict(id=item.id, revision=item.revision, content=item.content, memory_type=item.memory_type,
                 memory_scope=item.memory_scope, subject=item.subject, status=item.status, expires_at=item.expires_at,
                 task_participants=item.task_participants)
            for item in candidates
        ][:40])

    def temporary_preferences(self, session_id: str) -> list[MemoryItem]:
        return sorted((item for item in self.list_memories(session_id)
                       if item.memory_type == 'user_preference' and item.memory_scope == 'session'
                       and item.status == 'active' and item.expires_at),
                      key=lambda item: item.updated_at, reverse=True)[:8]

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
            if memory_type not in MEMORY_TYPES or operation not in {'add', 'replace', 'retract', 'complete', 'restore', 'share', 'unshare'} or (operation in {'add', 'replace'} and not content):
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
            if memory_type in PROFILE_MEMORY_TYPES | {'open_thread'} or operation != 'add':
                if confidence < 0.8 or not evidence or evidence not in source_text:
                    result.rejected.append('ungrounded_change')
                    continue
            ttl = item.get('ttl_hours') if type(item.get('ttl_hours')) is int else None
            if memory_type == 'open_thread':
                # A due date is not permission to forget an unfinished task.
                expiry_evidence = item.get('expiry_evidence_text')
                if (item.get('task_expiry') != 'explicit_discard'
                        or not isinstance(expiry_evidence, str) or not expiry_evidence.strip()
                        or expiry_evidence not in source_text):
                    ttl = None
            if operation in {'share', 'unshare'}:
                if memory_type != 'open_thread' or item.get('subject') != 'user':
                    result.rejected.append('invalid_shared_task')
                    continue
                reason = self.tasks.apply(item, snapshots, memory_context or {}, visitor_id, character_id,
                                          session_id, source_message_id, evidence, source_text)
                if reason:
                    result.rejected.append(reason)
                else:
                    result.changed_count += 1
                continue
            participants = None
            if item.get('share_with_character_ids') is not None:
                if operation != 'add' or memory_type != 'open_thread' or item.get('subject') != 'user':
                    result.rejected.append('invalid_shared_task')
                    continue
                participants, reason = self.tasks.validate(item, memory_context or {}, visitor_id, evidence, source_text)
                if reason:
                    result.rejected.append(reason)
                    continue
            temporary_preference = False
            preference_target = None
            if memory_type == 'user_preference' and operation in {'add', 'replace', 'restore'}:
                horizon = item.get('preference_horizon')
                if horizon not in ('durable', 'temporary'):
                    result.rejected.append('non_reusable_preference')
                    continue
                temporary_preference = horizon == 'temporary'
                ttl = (ttl if ttl is not None else 24) if temporary_preference else None
                preference_target = item.get('preference_target')
                if preference_target == 'other_character':
                    result.rejected.append('other_character_preference')
                    continue
                if preference_target not in ('general', 'current_character'):
                    result.rejected.append('unknown_preference_target')
                    continue
                if len(evidence) > 420:
                    result.rejected.append('preference_evidence_too_long')
                    continue
                if operation in ('add', 'replace'):
                    # An exact source quote is the preference, not the model's paraphrase.
                    # Scope/lifetime remain structured; unsupported constraints cannot enter
                    # the body through generated content, indexing or future recall.
                    content = evidence
            if operation == 'complete':
                completed, reason = self._complete_commitment(
                    item, snapshots, visitor_id, character_id, session_id, source_message_id, evidence)
                result.changed_count += completed
                if reason:
                    result.rejected.append(reason)
                continue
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
                if target['memory_type'] != memory_type:
                    result.rejected.append('incompatible_target')
                    continue
                if temporary_preference and (target['memory_scope'] != 'session' or not target['expires_at']):
                    result.rejected.append('temporary_overrides_durable')
                    continue
                proposed_subject = item.get('subject', 'unknown')
                if (proposed_subject == 'roleplay' and target['subject'] != 'roleplay') or (target['subject'] == 'roleplay' and proposed_subject == 'user'):
                    result.rejected.append('incompatible_subject')
                    continue
                # The model cannot widen scope or promote a roleplay identity by correcting it.
                values = dict(status={'replace': 'active', 'restore': 'active', 'retract': 'retracted'}[operation],
                              source_message_id=source_message_id, evidence_text=evidence)
                if operation in {'replace', 'restore'}:
                    content = target['content'] if memory_type == 'user_preference' and operation == 'restore' else (content or target['content'])
                    values.update(content=content, confidence=confidence, importance=importance,
                                  expires_at=expiration(memory_type, source_time, ttl))
                    # Narrow a misclassified global preference without granting cross-role writes.
                    # Bind ownership to this session, not the original global record's creator.
                    if preference_target == 'current_character' and target['memory_scope'] == 'global':
                        values.update(memory_scope='character', character_id=character_id, session_id=session_id)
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
            if preference_target == 'current_character' and scope == 'global':
                scope = 'character'
            if temporary_preference:
                scope = 'session'
            if any((old['memory_scope'] == scope or memory_type == 'open_thread' and old.get('task_participants'))
                   and old['memory_type'] == memory_type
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
                if participants:
                    target = self.storage.memory_visible_in_session(memory_id, visitor_id, character_id, session_id)
                    reason = self.tasks.change_participants(target, visitor_id, character_id, session_id,
                                                           source_message_id, evidence, participants)
                    if reason and reason != 'unchanged_task_participants':
                        raise ValueError(reason)  # Roll back the entire add, never a partially shared task.
                result.records.append((memory_id, content))
                result.changed_count += 1
        return result

    def _complete_commitment(self, item, snapshots, visitor_id, character_id, session_id, source_id, evidence):
        """Validate every explicitly identified copy before archiving any of them.

        Runs inside apply_extracted's write transaction. No fuzzy content matching or
        inferred siblings: the extractor must identify targets from its snapshot.
        """
        ids = item.get('target_memory_ids')
        single = item.get('target_memory_id')
        if ids is None:
            ids = [single] if single else []
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 40
                or any(not isinstance(mid, str) or not mid.strip() for mid in ids)
                or (single and single not in ids)):
            return 0, 'invalid_completion_targets'
        if item['memory_type'] not in COMPLETABLE_TYPES:
            return 0, 'incompatible_target'
        targets = []
        subject = item.get('subject', 'unknown')
        for mid in dict.fromkeys(ids):
            snapshot = snapshots.get(mid)
            target = self.storage.memory_visible_in_session(mid, visitor_id, character_id, session_id) if snapshot else None
            if not target or target['revision'] != snapshot['revision']:
                return 0, 'stale_or_unknown_target'
            if target['status'] != 'active':
                return 0, 'inactive_target'
            if target['memory_type'] not in COMPLETABLE_TYPES:
                return 0, 'incompatible_target'
            if ((subject == 'roleplay' and target['subject'] != 'roleplay')
                    or (target['subject'] == 'roleplay' and subject != 'roleplay')):
                return 0, 'incompatible_subject'
            targets.append(target)
        for target in targets:
            # Unexpected write failures propagate and roll back the outer transaction.
            self.storage.change_memory(target['id'], visitor_id, character_id, session_id, target['revision'],
                dict(status='completed', source_message_id=source_id, evidence_text=evidence), 'complete', source_id)
        return len(targets), None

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

    def _rank_hybrid(
        self, memories: list[MemoryItem], query: str,
        semantic_scores: dict[str, float] | None = None,
    ) -> list[MemoryItem]:
        ranker = MemoryRanker(query)
        semantic_scores = semantic_scores or {}
        scored = [(ranker.score(item.model_dump(), ranker.keyword_score(item.content),
                    max(0., min(1., semantic_scores.get(item.id, 0.))), has_semantic=bool(semantic_scores)), item)
                  for item in memories]
        return [item for score, item in sorted(scored, key=lambda pair: pair[0], reverse=True) if score[0] >= 0]

    def _dedupe(self, memories: list[MemoryItem]) -> list[MemoryItem]:
        seen: set[str] = set()
        result: list[MemoryItem] = []
        for item in memories:
            key = item.id
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
        return result
