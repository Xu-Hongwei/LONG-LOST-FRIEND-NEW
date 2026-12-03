"""Additive schema, separate from the live legacy novel workflow."""
from __future__ import annotations

import sqlite3


def init_novel_workspace_schema(conn: sqlite3.Connection) -> None:
    # DDL must be atomic too (not just the subsequent INSERTs), including an old outbox rebuild.
    conn.execute('SAVEPOINT novel_workspace_schema')
    try:
        _init_schema(conn)
    except Exception:
        conn.execute('ROLLBACK TO novel_workspace_schema')
        conn.execute('RELEASE novel_workspace_schema')
        raise
    conn.execute('RELEASE novel_workspace_schema')


def _init_schema(conn: sqlite3.Connection) -> None:
    # execute (not executescript) preserves the caller's transaction.
    statements = [
        """CREATE TABLE IF NOT EXISTS novel_v2_projects (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL REFERENCES visitors(id),
            title TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""",
        """CREATE TABLE IF NOT EXISTS novel_v2_chapters (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL REFERENCES novel_v2_projects(id),
            chapter_order INTEGER NOT NULL CHECK(chapter_order > 0),
            title TEXT NOT NULL,
            candidate_plan_id TEXT,
            selected_plan_id TEXT,
            working_version_id TEXT,
            accepted_version_id TEXT,
            acceptance_id TEXT,
            dependency_status TEXT NOT NULL DEFAULT 'current' CHECK(dependency_status IN ('current', 'stale')),
            UNIQUE(project_id, chapter_order),
            FOREIGN KEY(candidate_plan_id, id) REFERENCES novel_v2_plans(id, chapter_id),
            FOREIGN KEY(selected_plan_id, id) REFERENCES novel_v2_plans(id, chapter_id),
            FOREIGN KEY(working_version_id, id) REFERENCES novel_v2_versions(id, chapter_id),
            FOREIGN KEY(accepted_version_id, id) REFERENCES novel_v2_versions(id, chapter_id),
            FOREIGN KEY(acceptance_id, id) REFERENCES novel_v2_acceptances(id, chapter_id)
        )""",
        """CREATE TABLE IF NOT EXISTS novel_v2_plans (
            id TEXT PRIMARY KEY,
            chapter_id TEXT NOT NULL REFERENCES novel_v2_chapters(id),
            revision INTEGER NOT NULL,
            content_json TEXT NOT NULL,
            basis_json TEXT NOT NULL,
            source TEXT NOT NULL,
            origin_id TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(chapter_id, revision), UNIQUE(id, chapter_id),
            FOREIGN KEY(origin_id, chapter_id) REFERENCES novel_v2_plans(id, chapter_id)
        )""",
        """CREATE TABLE IF NOT EXISTS novel_v2_versions (
            id TEXT PRIMARY KEY,
            chapter_id TEXT NOT NULL REFERENCES novel_v2_chapters(id),
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            plan_id TEXT,
            basis_json TEXT NOT NULL,
            source TEXT NOT NULL,
            origin_id TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(id, chapter_id),
            FOREIGN KEY(plan_id, chapter_id) REFERENCES novel_v2_plans(id, chapter_id),
            FOREIGN KEY(origin_id, chapter_id) REFERENCES novel_v2_versions(id, chapter_id)
        )""",
        """CREATE TABLE IF NOT EXISTS novel_v2_acceptances (
            id TEXT PRIMARY KEY,
            chapter_id TEXT NOT NULL REFERENCES novel_v2_chapters(id),
            version_id TEXT NOT NULL,
            plan_id TEXT,
            basis_json TEXT NOT NULL,
            request_key TEXT NOT NULL,
            request_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(chapter_id, request_key), UNIQUE(id, chapter_id),
            FOREIGN KEY(version_id, chapter_id) REFERENCES novel_v2_versions(id, chapter_id),
            FOREIGN KEY(plan_id, chapter_id) REFERENCES novel_v2_plans(id, chapter_id)
        )""",
        """CREATE TABLE IF NOT EXISTS novel_v2_tasks (
            id TEXT PRIMARY KEY,
            chapter_id TEXT NOT NULL REFERENCES novel_v2_chapters(id),
            acceptance_id TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL CHECK(kind = 'extract_facts'),
            status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued', 'superseded')),
            input_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(acceptance_id, chapter_id) REFERENCES novel_v2_acceptances(id, chapter_id)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_novel_v2_owner ON novel_v2_projects(owner_id)",
        "CREATE INDEX IF NOT EXISTS idx_novel_v2_versions ON novel_v2_versions(chapter_id)",
        "CREATE INDEX IF NOT EXISTS idx_novel_v2_tasks ON novel_v2_tasks(chapter_id, status)",
    ]
    for statement in statements:
        conn.execute(statement)
    # Rebuild the M1 outbox without losing its IDs or pending adoption records.
    task_columns = {row['name'] for row in conn.execute('PRAGMA table_info(novel_v2_tasks)')}
    if 'request_key' not in task_columns:
        conn.execute('ALTER TABLE novel_v2_tasks RENAME TO novel_v2_tasks_m1')
        conn.execute("""CREATE TABLE novel_v2_tasks (
            id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES novel_v2_chapters(id),
            acceptance_id TEXT UNIQUE, kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', input_json TEXT NOT NULL,
            request_key TEXT, request_json TEXT NOT NULL DEFAULT '{}',
            result_json TEXT NOT NULL DEFAULT '{}', error_json TEXT NOT NULL DEFAULT '{}',
            events_json TEXT NOT NULL DEFAULT '[]', attempts INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(chapter_id, request_key),
            FOREIGN KEY(acceptance_id, chapter_id) REFERENCES novel_v2_acceptances(id, chapter_id)
        )""")
        conn.execute('INSERT INTO novel_v2_tasks(id, chapter_id, acceptance_id, kind, status, input_json, created_at) SELECT id, chapter_id, acceptance_id, kind, status, input_json, created_at FROM novel_v2_tasks_m1')
        conn.execute('DROP TABLE novel_v2_tasks_m1')
        conn.execute('CREATE INDEX idx_novel_v2_tasks ON novel_v2_tasks(chapter_id, status)')
    for table in ('novel_v2_reviews', 'novel_v2_facts'):
        conn.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
            id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES novel_v2_chapters(id),
            task_id TEXT NOT NULL REFERENCES novel_v2_tasks(id), version_id TEXT NOT NULL,
            plan_id TEXT, acceptance_id TEXT, basis_json TEXT NOT NULL,
            content_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY(version_id, chapter_id) REFERENCES novel_v2_versions(id, chapter_id)
        )""")
        conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_chapter ON {table}(chapter_id)")
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_immutable BEFORE UPDATE ON {table}
            BEGIN SELECT RAISE(ABORT, 'Novel workspace history is immutable'); END""")
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(novel_v2_projects)")}
    for name, ddl in (("settings_json", "TEXT NOT NULL DEFAULT '{}'"), ("settings_revision", "INTEGER NOT NULL DEFAULT 0")):
        if name not in columns:
            conn.execute(f"ALTER TABLE novel_v2_projects ADD COLUMN {name} {ddl}")
    version_columns = {row["name"] for row in conn.execute("PRAGMA table_info(novel_v2_versions)")}
    if "legacy_version_id" not in version_columns:
        conn.execute("ALTER TABLE novel_v2_versions ADD COLUMN legacy_version_id TEXT")
    chapter_columns = {row['name'] for row in conn.execute('PRAGMA table_info(novel_v2_chapters)')}
    if 'fact_revision' not in chapter_columns:
        conn.execute('ALTER TABLE novel_v2_chapters ADD COLUMN fact_revision INTEGER NOT NULL DEFAULT 0')
    acceptance_columns = {row['name'] for row in conn.execute('PRAGMA table_info(novel_v2_acceptances)')}
    if 'review_id' not in acceptance_columns:
        conn.execute('ALTER TABLE novel_v2_acceptances ADD COLUMN review_id TEXT')
    conn.execute("""CREATE TABLE IF NOT EXISTS novel_v2_imports (
        source_project_id TEXT PRIMARY KEY,
        target_project_id TEXT NOT NULL UNIQUE REFERENCES novel_v2_projects(id),
        source_json TEXT NOT NULL,
        request_json TEXT NOT NULL,
        chapter_map_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )""")
    for table in ("novel_v2_plans", "novel_v2_versions", "novel_v2_acceptances"):
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_immutable
            BEFORE UPDATE ON {table}
            BEGIN SELECT RAISE(ABORT, 'Novel workspace history is immutable'); END""")
    conn.execute("INSERT OR IGNORE INTO schema_migrations(version, name) VALUES (2, 'novel_workspace_foundation')")
    conn.execute("INSERT OR IGNORE INTO schema_migrations(version, name) VALUES (3, 'novel_workspace_editor')")
    conn.execute("INSERT OR IGNORE INTO schema_migrations(version, name) VALUES (4, 'novel_workspace_tasks')")
