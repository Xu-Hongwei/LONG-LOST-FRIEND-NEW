"""Durable chat receipts. Transactions never span model I/O."""
import json
import uuid


class ChatRequestConflict(ValueError):
    pass


def init_chat_request_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS chat_requests (
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        request_key TEXT NOT NULL, input_text TEXT NOT NULL,
        attempt_id TEXT NOT NULL, status TEXT NOT NULL,
        user_message_id TEXT NOT NULL REFERENCES messages(id),
        assistant_message_id TEXT REFERENCES messages(id),
        response_json TEXT, postprocess_status TEXT NOT NULL DEFAULT 'none',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY(session_id, request_key),
        CHECK(status IN ('processing','succeeded','failed','interrupted'))
    )""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_active ON chat_requests(session_id) WHERE status='processing'")
    conn.execute("INSERT OR IGNORE INTO schema_migrations(version,name) VALUES (5,'chat_request_receipts')")


class ChatRequestStorageMixin:
    def chat_request(self, owner, session_id, key):
        with self.connect() as conn:
            row = conn.execute('''SELECT r.* FROM chat_requests r JOIN sessions s ON s.id=r.session_id
                WHERE r.session_id=? AND r.request_key=? AND s.visitor_id=?''', (session_id, key, owner)).fetchone()
            return dict(row) if row else None

    def claim_chat_request(self, owner, session_id, key, text, retry_attempt=None, *, require_postprocess_complete=False):
        with self.transaction() as conn:
            session = conn.execute('SELECT * FROM sessions WHERE id=? AND visitor_id=?', (session_id, owner)).fetchone()
            if session is None:
                raise LookupError('Session not found')
            old = self.chat_request(owner, session_id, key)
            if old:
                if old['input_text'] != text:
                    raise ChatRequestConflict('同一请求标识不能发送不同内容')
                if old['status'] in ('processing', 'succeeded') or retry_attempt is None:
                    return old, False
                if retry_attempt != old['attempt_id']:
                    raise ChatRequestConflict('重试状态已变化，请重新查询')
                # Do not append an old reply after a newer turn has started.
                latest = conn.execute("SELECT id FROM messages WHERE session_id=? AND role='user' ORDER BY rowid DESC LIMIT 1", (session_id,)).fetchone()
                if latest is None or latest['id'] != old['user_message_id']:
                    raise ChatRequestConflict('已有后续消息，旧轮次不能重试')
            elif retry_attempt is not None:
                raise ChatRequestConflict('原请求不存在，不能重试')
            if conn.execute("SELECT 1 FROM chat_requests WHERE session_id=? AND status='processing'", (session_id,)).fetchone():
                raise ChatRequestConflict('本会话已有消息正在处理，请稍后查询')
            if require_postprocess_complete and conn.execute(
                "SELECT 1 FROM chat_requests WHERE session_id=? AND postprocess_status IN ('queued','running')",
                (session_id,),
            ).fetchone():
                raise ChatRequestConflict('上一轮记忆和关系仍在更新，请稍后发送')
            attempt = uuid.uuid4().hex
            if old:
                conn.execute("UPDATE chat_requests SET attempt_id=?,status='processing',updated_at=datetime('now') WHERE session_id=? AND request_key=?", (attempt, session_id, key))
            else:
                message = self.add_message(session_id, owner, session['character_id'], 'user', text)
                conn.execute("INSERT INTO chat_requests(session_id,request_key,input_text,attempt_id,status,user_message_id) VALUES (?,?,?,?,'processing',?)", (session_id, key, text, attempt, message))
            return self.chat_request(owner, session_id, key), True

    def check_chat_attempt(self, session_id, key, attempt):
        with self.connect() as conn:
            if not conn.execute("SELECT 1 FROM chat_requests WHERE session_id=? AND request_key=? AND attempt_id=? AND status='processing'", (session_id, key, attempt)).fetchone():
                raise ChatRequestConflict('请求已中断或被替代，旧结果未写入')

    def complete_chat_request(self, session_id, key, attempt, response):
        self.check_chat_attempt(session_id, key, attempt)
        with self.connect() as conn:
            conn.execute("UPDATE chat_requests SET status='succeeded',assistant_message_id=?,response_json=?,postprocess_status='queued',updated_at=datetime('now') WHERE session_id=? AND request_key=? AND attempt_id=?",
                         (response['message']['id'], json.dumps(response, ensure_ascii=False), session_id, key, attempt))

    def stop_chat_request(self, session_id, key, attempt, status):
        with self.connect() as conn:
            conn.execute("UPDATE chat_requests SET status=?,updated_at=datetime('now') WHERE session_id=? AND request_key=? AND attempt_id=? AND status='processing'", (status, session_id, key, attempt))

    def chat_postprocess_status(self, session_id, key, status):
        with self.connect() as conn:
            conn.execute('UPDATE chat_requests SET postprocess_status=? WHERE session_id=? AND request_key=?', (status, session_id, key))

    def interrupt_chat_requests(self):
        with self.transaction() as conn:
            conn.execute("UPDATE chat_requests SET status='interrupted',updated_at=datetime('now') WHERE status='processing'")
            rows = conn.execute("SELECT * FROM chat_requests WHERE postprocess_status IN ('queued','running')").fetchall()
            for row in rows:
                self.set_postprocess_diagnostics(row['session_id'], {'status': 'interrupted', 'user_message_id': row['user_message_id'], 'assistant_message_id': row['assistant_message_id']})
            conn.execute("UPDATE chat_requests SET postprocess_status='interrupted' WHERE postprocess_status IN ('queued','running')")
