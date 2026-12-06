"""Additive migration: preserve existing contents and explicit scopes."""
def init_memory_lifecycle(conn, ensure_column):
    for name, ddl in {
        'status': "TEXT NOT NULL DEFAULT 'active'",
        'subject': "TEXT NOT NULL DEFAULT 'unknown'",
        'expires_at': 'TEXT',
        'evidence_text': "TEXT NOT NULL DEFAULT ''",
        'revision': 'INTEGER NOT NULL DEFAULT 1',
    }.items():
        ensure_column(conn, 'memories', name, ddl)
    conn.execute('''CREATE TABLE IF NOT EXISTS memory_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
        action TEXT NOT NULL,
        snapshot_json TEXT NOT NULL,
        source_message_id TEXT,
        changed_at TEXT NOT NULL DEFAULT (datetime('now'))
    )''')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_memory_history ON memory_history(memory_id, id)')
    conn.execute('''CREATE TABLE IF NOT EXISTS memory_task_participants (
        memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
        character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
        PRIMARY KEY(memory_id, character_id)
    )''')
    # This backfill runs once. Do not reinterpret old global/character assignments.
    marker = 'memory_lifecycle_v1'
    if not conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (marker,)).fetchone():
        conn.execute('''UPDATE memories SET expires_at = datetime(COALESCE(
            (SELECT created_at FROM messages WHERE id = memories.source_message_id), created_at), '+24 hours')
            WHERE memory_type = 'recent_emotion' AND expires_at IS NULL''')
        conn.execute('INSERT INTO schema_migrations(version, name) SELECT COALESCE(MAX(version), 0) + 1, ? FROM schema_migrations', (marker,))
