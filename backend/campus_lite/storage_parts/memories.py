from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone

from ..features.relationship.memory_policy import MemoryConflict, expiration, effective_status


class MemoryStorageMixin:
    def _memory_select_with_source_time(self, prefix: str = "memories.*") -> str:
        return f"{prefix}, COALESCE(source_messages.created_at, memories.created_at) AS source_created_at"

    def _normalize_memory_key(self, text: str) -> str:
        compact = re.sub(r"[^\w\u4e00-\u9fff]+", "", (text or "").lower())
        return compact[:160] or uuid.uuid4().hex

    def _memory_scope(self, memory_type: str) -> str:
        if memory_type in {"stable_user_info", "user_preference"}:
            return "global"
        if memory_type == "relationship_progress":
            return "character"
        return "session"

    def memory_visible_in_session(self, memory_id: str, visitor_id: str, character_id: str, session_id: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                f"""
                SELECT * FROM memories
                WHERE id = ?
                  AND {self._memory_scope_where()}
                LIMIT 1
                """,
                (memory_id, visitor_id, character_id, session_id, session_id),
            ).fetchone()

    def memory_add_conflicts(self, visitor_id: str, character_id: str, session_id: str,
                             scope: str, memory_type: str, content: str) -> bool:
        with self.connect() as conn:
            existing = self._find_existing_memory(conn, visitor_id, session_id, character_id,
                scope, memory_type, self._normalize_memory_key(content), content)
            collision = conn.execute('SELECT id FROM memories WHERE session_id = ? AND memory_type = ? AND content = ?',
                                     (session_id, memory_type, content)).fetchone()
        return existing is not None or collision is not None

    def add_memory(
        self,
        visitor_id: str,
        session_id: str,
        character_id: str,
        memory_type: str,
        content: str,
        confidence: float,
        source_message_id: str | None,
        importance: float = 0.5,
        *, memory_scope: str | None = None, subject: str = 'unknown',
        expires_at: str | None = None, evidence_text: str = '',
    ) -> str | None:
        memory_id = f"mem_{uuid.uuid4().hex[:12]}"
        memory_scope = memory_scope or self._memory_scope(memory_type)
        if memory_type == 'recent_emotion' and expires_at is None:
            expires_at = expiration(memory_type, datetime.now(timezone.utc).isoformat())
        normalized_key = self._normalize_memory_key(content)
        with self.transaction() as conn:
            existing = self._find_existing_memory(
                conn,
                visitor_id,
                session_id,
                character_id,
                memory_scope,
                memory_type,
                normalized_key,
                content,
            )
            if existing:
                self._archive_memory(conn, existing['id'], 'refresh', source_message_id)
                if existing["content"] != content:
                    conn.execute("DELETE FROM embeddings WHERE owner_type = 'memory' AND owner_id = ?", (existing["id"],))
                conn.execute(
                    """
                    UPDATE memories SET
                        content = ?,
                        confidence = max(confidence, ?),
                        importance = max(importance, ?),
                        source_message_id = coalesce(?, source_message_id),
                        revision = revision + 1,
                        updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (content, confidence, importance, source_message_id, existing["id"]),
                )
                row = conn.execute("SELECT id FROM memories WHERE id = ?", (existing["id"],)).fetchone()
            else:
                conn.execute(
                    """
                    INSERT INTO memories (
                        id, visitor_id, session_id, character_id, memory_type, memory_scope,
                        content, confidence, importance, normalized_key, source_message_id,
                        subject, expires_at, evidence_text
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        memory_id,
                        visitor_id,
                        session_id,
                        character_id,
                        memory_type,
                        memory_scope,
                        content,
                        confidence,
                        importance,
                        normalized_key,
                        source_message_id,
                        subject, expires_at, evidence_text,
                    ),
                )
                row = conn.execute("SELECT id FROM memories WHERE id = ?", (memory_id,)).fetchone()
            if row:
                conn.execute("DELETE FROM memory_fts WHERE memory_id = ?", (row["id"],))
                conn.execute(
                    "INSERT INTO memory_fts (content, memory_id, session_id, visitor_id) VALUES (?, ?, ?, ?)",
                    (content, row["id"], session_id, visitor_id),
                )
                return str(row["id"])
        return None

    def upsert_embedding(self, owner_type: str, owner_id: str, provider: str, vector: list[float], *, expected_content: str | None = None) -> None:
        if not vector:
            return
        with self.transaction() as conn:
            if owner_type == "memory" and expected_content is not None:
                row = conn.execute(f"SELECT content FROM memories WHERE id = ? AND {self._memory_active_where()}", (owner_id,)).fetchone()
                if row is None or row["content"] != expected_content:
                    return
            conn.execute(
                """
                INSERT INTO embeddings (id, owner_type, owner_id, provider, vector_json, created_at)
                VALUES (?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(owner_type, owner_id, provider) DO UPDATE SET
                    vector_json = excluded.vector_json,
                    created_at = datetime('now')
                """,
                (
                    f"emb_{uuid.uuid4().hex[:12]}",
                    owner_type,
                    owner_id,
                    provider,
                    json.dumps(vector),
                ),
            )

    def vector_memory_candidates(
        self,
        visitor_id: str,
        character_id: str,
        session_id: str,
        provider: str,
        limit: int = 200,
    ) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(
                f"""
                SELECT {self._memory_select_with_source_time("memories.*")}, embeddings.vector_json
                FROM memories
                JOIN embeddings
                  ON embeddings.owner_type = 'memory'
                 AND embeddings.owner_id = memories.id
                 AND embeddings.provider = ?
                LEFT JOIN messages AS source_messages
                  ON source_messages.id = memories.source_message_id
                WHERE {self._memory_scope_where("memories")}
                  AND {self._memory_active_where('memories')}
                ORDER BY memories.importance DESC, memories.confidence DESC, memories.updated_at DESC
                LIMIT ?
                """,
                (provider, visitor_id, character_id, session_id, session_id, limit),
            ).fetchall()

    def update_memory_item(
        self,
        memory_id: str,
        visitor_id: str,
        character_id: str,
        session_id: str,
        memory_type: str | None = None,
        memory_scope: str | None = None,
        content: str | None = None,
        confidence: float | None = None,
        importance: float | None = None,
        *, status: str | None = None, expected_revision: int | None = None,
    ) -> bool:
        with self.transaction():
            existing = self.memory_visible_in_session(memory_id, visitor_id, character_id, session_id)
            if not existing:
                return False
            if expected_revision is not None and existing['revision'] != expected_revision:
                raise MemoryConflict('记忆已发生变化，请刷新后重新编辑。')
            next_content = (content if content is not None else existing["content"]).strip()
            next_type = memory_type or existing["memory_type"]
            next_scope = memory_scope or existing["memory_scope"] or self._memory_scope(next_type)
            next_confidence = max(0.0, min(1.0, float(confidence if confidence is not None else existing["confidence"] or 0)))
            next_importance = max(0.0, min(1.0, float(importance if importance is not None else (0.5 if existing["importance"] is None else existing["importance"]))))
            if not next_content:
                return False
            next_expiry = existing['expires_at']
            if next_type != existing['memory_type'] or (status == 'active' and effective_status(existing['status'], next_expiry) != 'active'):
                next_expiry = expiration(next_type, datetime.now(timezone.utc).isoformat())
            values = dict(memory_type=next_type, memory_scope=next_scope, content=next_content[:280],
                          confidence=next_confidence, importance=next_importance,
                          status=status or existing['status'], expires_at=next_expiry)
            if next_scope != existing['memory_scope'] and next_scope in {'character', 'session'}:
                values.update(character_id=character_id, session_id=session_id)
            if next_content[:280] != existing['content']:
                values.update(source_message_id=None, evidence_text='')
            self.change_memory(memory_id, visitor_id, character_id, session_id, existing['revision'], values, 'manual_edit')
            return True

    def _archive_memory(self, conn, memory_id: str, action: str, source_message_id: str | None):
        row = conn.execute('SELECT * FROM memories WHERE id = ?', (memory_id,)).fetchone()
        snapshot = dict(row)
        snapshot['status'] = effective_status(row['status'], row['expires_at'])
        conn.execute('INSERT INTO memory_history(memory_id, action, snapshot_json, source_message_id) VALUES (?, ?, ?, ?)',
                     (memory_id, action, json.dumps(snapshot, ensure_ascii=False), source_message_id))

    def memory_history(self, memory_id: str) -> list[dict]:
        with self.connect() as conn:
            rows = conn.execute('SELECT * FROM memory_history WHERE memory_id = ? ORDER BY id DESC', (memory_id,)).fetchall()
        return [dict(action=row['action'], changed_at=row['changed_at'], source_message_id=row['source_message_id'],
                     snapshot=json.loads(row['snapshot_json'])) for row in rows]

    def change_memory(self, memory_id: str, visitor_id: str, character_id: str, session_id: str,
                      expected_revision: int, values: dict, action: str, source_message_id: str | None = None) -> bool:
        allowed = {'content', 'confidence', 'importance', 'memory_type', 'memory_scope', 'subject',
                   'status', 'expires_at', 'evidence_text', 'source_message_id', 'character_id', 'session_id'}
        if not values or set(values) - allowed:
            raise ValueError('Invalid memory change')
        with self.transaction() as conn:
            row = self.memory_visible_in_session(memory_id, visitor_id, character_id, session_id)
            if not row or row['revision'] != expected_revision:
                raise MemoryConflict('记忆已发生变化，请刷新后重新编辑。')
            content = values.get('content', row['content'])
            kind = values.get('memory_type', row['memory_type'])
            collision = conn.execute('SELECT id FROM memories WHERE session_id = ? AND memory_type = ? AND content = ? AND id != ?',
                                     (values.get('session_id', row['session_id']), kind, content, memory_id)).fetchone()
            if collision:
                raise MemoryConflict('相同内容的记忆已存在，请编辑或撤销对应条目。')
            self._archive_memory(conn, memory_id, action, source_message_id)
            assignments = ', '.join(f'{key} = ?' for key in values)
            conn.execute(f"UPDATE memories SET {assignments}, normalized_key = ?, revision = revision + 1, updated_at = datetime('now') WHERE id = ?",
                         (*values.values(), self._normalize_memory_key(content), memory_id))
            if content != row['content'] or values.get('status', row['status']) != 'active':
                conn.execute("DELETE FROM embeddings WHERE owner_type = 'memory' AND owner_id = ?", (memory_id,))
            conn.execute('DELETE FROM memory_fts WHERE memory_id = ?', (memory_id,))
            if values.get('status', row['status']) == 'active':
                conn.execute('INSERT INTO memory_fts(content, memory_id, session_id, visitor_id) VALUES (?, ?, ?, ?)',
                             (content, memory_id, values.get('session_id', row['session_id']), row['visitor_id']))
        return True

    def delete_memory_item(self, memory_id: str, visitor_id: str, character_id: str, session_id: str) -> bool:
        existing = self.memory_visible_in_session(memory_id, visitor_id, character_id, session_id)
        if not existing:
            return False
        with self.connect() as conn:
            conn.execute("DELETE FROM memory_fts WHERE memory_id = ?", (memory_id,))
            conn.execute("DELETE FROM embeddings WHERE owner_type = 'memory' AND owner_id = ?", (memory_id,))
            conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return True

    def _find_existing_memory(
        self,
        conn: sqlite3.Connection,
        visitor_id: str,
        session_id: str,
        character_id: str,
        memory_scope: str,
        memory_type: str,
        normalized_key: str,
        content: str,
    ) -> sqlite3.Row | None:
        if memory_scope == "global":
            return conn.execute(
                """
                SELECT id, content FROM memories
                WHERE visitor_id = ? AND memory_scope = 'global'
                  AND memory_type = ? AND normalized_key = ?
                LIMIT 1
                """,
                (visitor_id, memory_type, normalized_key),
            ).fetchone()
        if memory_scope == "character":
            return conn.execute(
                """
                SELECT id, content FROM memories
                WHERE visitor_id = ? AND character_id = ? AND memory_scope = 'character'
                  AND memory_type = ? AND normalized_key = ?
                LIMIT 1
                """,
                (visitor_id, character_id, memory_type, normalized_key),
            ).fetchone()
        return conn.execute(
            """
            SELECT id, content FROM memories
            WHERE session_id = ? AND memory_type = ?
              AND memory_scope = 'session'
              AND (normalized_key = ? OR content = ?)
            LIMIT 1
            """,
            (session_id, memory_type, normalized_key, content),
        ).fetchone()

    def _memory_active_where(self, table: str = '') -> str:
        prefix = f'{table}.' if table else ''
        return f"{prefix}status = 'active' AND ({prefix}expires_at IS NULL OR datetime({prefix}expires_at) > datetime('now'))"

    def _memory_scope_where(self, table: str = "") -> str:
        prefix = f"{table}." if table else ""
        return f"""
            {prefix}visitor_id = ? AND (
                {prefix}memory_scope = 'global'
                OR ({prefix}memory_scope = 'character' AND {prefix}character_id = ?)
                OR ({prefix}memory_scope = 'session' AND {prefix}session_id = ?)
                OR ({prefix}memory_scope = '' AND {prefix}session_id = ?)
            )
        """

    def list_memories(self, visitor_id: str, character_id: str, session_id: str) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(
                f"""
                SELECT {self._memory_select_with_source_time("memories.*")}
                FROM memories
                LEFT JOIN messages AS source_messages
                  ON source_messages.id = memories.source_message_id
                WHERE {self._memory_scope_where("memories")}
                ORDER BY
                    CASE memory_scope
                        WHEN 'global' THEN 0
                        WHEN 'character' THEN 1
                        WHEN 'session' THEN 2
                        ELSE 3
                    END,
                    CASE memory_type
                        WHEN 'stable_user_info' THEN 0
                        WHEN 'user_preference' THEN 1
                        WHEN 'relationship_progress' THEN 2
                        WHEN 'open_thread' THEN 3
                        WHEN 'recent_emotion' THEN 4
                        ELSE 5
                    END,
                    importance DESC,
                    updated_at DESC
                """,
                (visitor_id, character_id, session_id, session_id),
            ).fetchall()

    def profile_memories(self, visitor_id: str, character_id: str, session_id: str, limit: int = 12) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(
                f"""
                SELECT {self._memory_select_with_source_time("memories.*")}
                FROM memories
                LEFT JOIN messages AS source_messages
                  ON source_messages.id = memories.source_message_id
                WHERE {self._memory_scope_where("memories")}
                  AND memory_type IN ('stable_user_info', 'user_preference', 'relationship_progress')
                  AND {self._memory_active_where('memories')}
                  AND memories.subject != 'roleplay'
                ORDER BY
                    CASE memory_scope
                        WHEN 'global' THEN 0
                        WHEN 'character' THEN 1
                        ELSE 2
                    END,
                    importance DESC,
                    confidence DESC,
                    updated_at DESC
                LIMIT ?
                """,
                (visitor_id, character_id, session_id, session_id, limit),
            ).fetchall()

    def search_memories(self, visitor_id: str, character_id: str, session_id: str, query: str, limit: int = 8) -> list[sqlite3.Row]:
        cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", " ", query)
        terms = " ".join(part for part in cleaned.split() if len(part) >= 2)
        with self.connect() as conn:
            if terms:
                try:
                    rows = conn.execute(
                        f"""
                        SELECT {self._memory_select_with_source_time("memories.*")}
                        FROM memory_fts
                        JOIN memories ON memories.id = memory_fts.memory_id
                        LEFT JOIN messages AS source_messages
                          ON source_messages.id = memories.source_message_id
                        WHERE memory_fts MATCH ?
                          AND {self._memory_active_where('memories')}
                          AND memories.visitor_id = ? AND (
                            memories.memory_scope = 'global'
                            OR (memories.memory_scope = 'character' AND memories.character_id = ?)
                            OR (memories.memory_scope = 'session' AND memories.session_id = ?)
                            OR (memories.memory_scope = '' AND memories.session_id = ?)
                          )
                        ORDER BY memories.importance DESC, memories.confidence DESC, memories.updated_at DESC
                        LIMIT ?
                        """,
                        (terms, visitor_id, character_id, session_id, session_id, limit),
                    ).fetchall()
                    if rows:
                        return rows
                except sqlite3.Error:
                    pass
            candidates = conn.execute(
                f"""
                SELECT {self._memory_select_with_source_time("memories.*")}
                FROM memories
                LEFT JOIN messages AS source_messages
                  ON source_messages.id = memories.source_message_id
                WHERE {self._memory_scope_where("memories")}
                  AND {self._memory_active_where('memories')}
                ORDER BY importance DESC, confidence DESC, updated_at DESC
                """,
                (visitor_id, character_id, session_id, session_id),
            ).fetchall()
        return self._rank_text_memory_candidates(query, candidates, limit)

    def _rank_text_memory_candidates(self, query: str, rows: list[sqlite3.Row], limit: int) -> list[sqlite3.Row]:
        query_terms = set(self._memory_relevance_terms(query))
        if not query_terms:
            return []
        scored: list[tuple[float, sqlite3.Row]] = []
        query_compact = self._normalize_memory_key(query)
        for row in rows:
            content = str(row["content"] or "")
            content_terms = set(self._memory_relevance_terms(content))
            overlap = len(query_terms & content_terms)
            compact = self._normalize_memory_key(content)
            substring_boost = 2 if query_compact and (query_compact in compact or compact in query_compact) else 0
            score = overlap + substring_boost
            if score <= 0:
                continue
            score += float(row["importance"] or 0) * 0.4 + float(row["confidence"] or 0) * 0.2
            scored.append((score, row))
        scored.sort(key=lambda item: (item[0], float(item[1]["importance"] or 0), float(item[1]["confidence"] or 0), str(item[1]["updated_at"] or "")), reverse=True)
        return [row for _, row in scored[:limit]]

    def _memory_relevance_terms(self, text: str) -> list[str]:
        stop_terms = {"用户", "角色", "当前", "会话", "询问", "是否", "什么", "一个", "这个", "那个"}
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
        return [term for term in terms if len(term) >= 2 and term not in stop_terms]
