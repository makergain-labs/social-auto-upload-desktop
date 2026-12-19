"""SQLite WAL single-writer database layer for SAU Desktop."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sau_desktop.config import ensure_secure_dir

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS account_groups (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    default_tags_json TEXT NOT NULL DEFAULT '[]',
    default_ai_declaration INTEGER NOT NULL DEFAULT 0 CHECK (default_ai_declaration IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    display_name TEXT NOT NULL,
    group_id TEXT REFERENCES account_groups(id) ON DELETE SET NULL,
    profile_dir TEXT NOT NULL,
    health_status TEXT NOT NULL DEFAULT 'unknown',
    last_ok_at TEXT,
    last_checked_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS publish_batches (
    id TEXT PRIMARY KEY,
    title_hint TEXT NOT NULL DEFAULT '',
    video_path TEXT NOT NULL,
    video_sha256 TEXT NOT NULL,
    cover_map_json TEXT NOT NULL DEFAULT '{}',
    scheduled_at TEXT,
    ai_declaration INTEGER NOT NULL DEFAULT 0 CHECK (ai_declaration IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS publish_jobs (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES publish_batches(id) ON DELETE CASCADE,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE RESTRICT,
    platform TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK (
        status IN (
            'draft',
            'validating',
            'queued',
            'running',
            'waiting_human',
            'success',
            'failed',
            'unknown',
            'cancelled'
        )
    ),
    idempotency_key TEXT NOT NULL,
    work_id TEXT,
    work_url TEXT,
    error_code TEXT CHECK (
        error_code IS NULL OR error_code IN (
            'user_input',
            'auth_required',
            'platform_risk',
            'engine_bug',
            'network'
        )
    ),
    error_detail TEXT,
    clicked_publish INTEGER NOT NULL DEFAULT 0 CHECK (clicked_publish IN (0, 1)),
    lease_until TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES publish_jobs(id) ON DELETE CASCADE,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    base_url TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    keychain_ref TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))
);

CREATE TABLE IF NOT EXISTS notification_settings (
    id TEXT PRIMARY KEY,
    desktop_enabled INTEGER NOT NULL DEFAULT 1 CHECK (desktop_enabled IN (0, 1)),
    webhook_url TEXT NOT NULL DEFAULT '',
    webhook_kind TEXT NOT NULL DEFAULT 'generic',
    notify_on_complete INTEGER NOT NULL DEFAULT 1 CHECK (notify_on_complete IN (0, 1)),
    notify_on_waiting_human INTEGER NOT NULL DEFAULT 1 CHECK (notify_on_waiting_human IN (0, 1)),
    notify_on_unknown INTEGER NOT NULL DEFAULT 1 CHECK (notify_on_unknown IN (0, 1)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS account_group_members (
    group_id TEXT NOT NULL REFERENCES account_groups(id) ON DELETE CASCADE,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (group_id, account_id)
);

CREATE INDEX IF NOT EXISTS idx_group_members_account
    ON account_group_members(account_id);

CREATE INDEX IF NOT EXISTS idx_publish_jobs_batch_id
    ON publish_jobs(batch_id);

CREATE INDEX IF NOT EXISTS idx_publish_jobs_status
    ON publish_jobs(status);

CREATE INDEX IF NOT EXISTS idx_publish_jobs_idempotency_key
    ON publish_jobs(idempotency_key);

CREATE UNIQUE INDEX IF NOT EXISTS idx_publish_jobs_active_idempotency
    ON publish_jobs(idempotency_key)
    WHERE status NOT IN ('failed', 'cancelled');

CREATE INDEX IF NOT EXISTS idx_job_logs_job_id
    ON job_logs(job_id, id);
"""


class Database:
    """Single-writer SQLite connection wrapper serialized by an RLock."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        ensure_secure_dir(self.db_path.parent, mode=0o700)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()

    def _configure_pragmas(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.execute("PRAGMA synchronous = NORMAL;")
            self._conn.execute("PRAGMA busy_timeout = 5000;")

    def init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            # Lightweight idempotent column migrations for upgraded Stage 1 databases.
            self._ensure_column("account_groups", "excluded_platforms_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column("accounts", "proxy_url", "TEXT")
            self._ensure_column("accounts", "notes", "TEXT NOT NULL DEFAULT ''")
            # Multi-content-type and group analytics columns on publish_batches.
            self._ensure_column("publish_batches", "content_type", "TEXT NOT NULL DEFAULT 'video'")
            self._ensure_column("publish_batches", "media_paths_json", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column("publish_batches", "content_body", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column("publish_batches", "article_theme", "TEXT NOT NULL DEFAULT 'modern'")
            self._ensure_column("publish_batches", "group_ids_json", "TEXT NOT NULL DEFAULT '[]'")
            # Multi-URL webhook targets on notification_settings.
            self._ensure_column("notification_settings", "webhooks_json", "TEXT NOT NULL DEFAULT '[]'")
            # Idempotent backfill from legacy accounts.group_id into many-to-many table.
            self._conn.execute(
                """
                INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                SELECT group_id, id, created_at FROM accounts WHERE group_id IS NOT NULL;
                """
            )
            self._conn.execute("PRAGMA foreign_keys = ON;")

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        existing = {
            row["name"] for row in self._conn.execute(f"PRAGMA table_info({table});").fetchall()
        }
        if column not in existing:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition};")

    def journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire the writer lock and execute inside BEGIN IMMEDIATE."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK;")
                raise
            else:
                self._conn.execute("COMMIT;")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Acquire the lock for consistent reads on the shared connection."""
        with self._lock:
            yield self._conn

    def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
