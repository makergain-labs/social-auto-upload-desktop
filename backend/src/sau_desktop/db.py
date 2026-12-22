"""SQLite WAL single-writer database layer for SAU Desktop."""

from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sau_desktop.config import ensure_secure_dir

APP_SCHEMA_VERSION = 2
MAX_MIGRATION_BACKUPS = 5
_SAFE_PROFILE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class SchemaVersionError(RuntimeError):
    """Raised when the on-disk SQLite schema is newer than this app supports."""


def _extract_safe_profile_key(raw_profile_dir: str | None) -> str | None:
    """Extract a safe single-segment leaf directory name from POSIX or Windows paths."""
    raw = str(raw_profile_dir or "").strip().rstrip("/\\")
    if not raw:
        return None
    parts = re.split(r"[/\\]+", raw)
    leaf = parts[-1].strip() if parts else ""
    if not leaf or leaf in {".", ".."}:
        return None
    if not _SAFE_PROFILE_KEY_RE.fullmatch(leaf):
        return None
    return leaf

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

CREATE TABLE IF NOT EXISTS system_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    category TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT '',
    platform TEXT,
    account_id TEXT,
    job_id TEXT,
    error_code TEXT,
    message TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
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

CREATE INDEX IF NOT EXISTS idx_system_logs_ts
    ON system_logs(ts DESC);

CREATE INDEX IF NOT EXISTS idx_system_logs_account
    ON system_logs(account_id, id DESC);

CREATE INDEX IF NOT EXISTS idx_system_logs_category
    ON system_logs(category, id DESC);

CREATE TABLE IF NOT EXISTS publish_templates (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    content_type TEXT NOT NULL DEFAULT 'video',
    group_ids_json TEXT NOT NULL DEFAULT '[]',
    account_ids_json TEXT NOT NULL DEFAULT '[]',
    category TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    description_suffix TEXT NOT NULL DEFAULT '',
    originality TEXT NOT NULL DEFAULT '',
    creation_statement TEXT NOT NULL DEFAULT '',
    default_publish_mode TEXT NOT NULL DEFAULT 'immediate',
    default_schedule_time TEXT NOT NULL DEFAULT '18:00',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS local_drafts (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    content_type TEXT NOT NULL DEFAULT 'video',
    data_json TEXT NOT NULL DEFAULT '{}',
    is_autosave INTEGER NOT NULL DEFAULT 0 CHECK (is_autosave IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS update_settings (
    id TEXT PRIMARY KEY,
    auto_check INTEGER NOT NULL DEFAULT 1 CHECK (auto_check IN (0, 1)),
    auto_download_install INTEGER NOT NULL DEFAULT 0 CHECK (auto_download_install IN (0, 1)),
    channel TEXT NOT NULL DEFAULT 'stable' CHECK (channel IN ('stable', 'beta')),
    skipped_version TEXT NOT NULL DEFAULT '',
    last_checked_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS telemetry_settings (
    id TEXT PRIMARY KEY,
    check_platform_status INTEGER NOT NULL DEFAULT 1 CHECK (check_platform_status IN (0, 1)),
    share_anonymous_telemetry INTEGER NOT NULL DEFAULT 0 CHECK (share_anonymous_telemetry IN (0, 1)),
    endpoint_url TEXT NOT NULL DEFAULT '',
    last_status_fetched_at TEXT,
    last_report_sent_at TEXT,
    sent_publish_count INTEGER NOT NULL DEFAULT 0,
    sent_crash_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS local_draft_versions (
    id TEXT PRIMARY KEY,
    draft_id TEXT NOT NULL REFERENCES local_drafts(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    content_type TEXT NOT NULL DEFAULT 'video',
    data_json TEXT NOT NULL DEFAULT '{}',
    reason TEXT NOT NULL DEFAULT 'save',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_local_draft_versions_draft
    ON local_draft_versions(draft_id, created_at DESC);

CREATE TABLE IF NOT EXISTS app_kv (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL DEFAULT '{}',
    schema_version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);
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

    def schema_version(self) -> int:
        with self._lock:
            row = self._conn.execute("PRAGMA user_version;").fetchone()
            return int(row[0]) if row else 0

    def backup_before_migration(self, from_version: int) -> Path | None:
        """Snapshot the live SQLite database into backups/ before applying schema migrations."""
        import os

        if str(self.db_path) == ":memory:":
            return None
        if not self.db_path.is_file() or self.db_path.stat().st_size == 0:
            return None
        backups_dir = ensure_secure_dir(self.db_path.parent / "backups", mode=0o700)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest = backups_dir / f"state.db.v{from_version}.{ts}.bak"
        suffix = 1
        while dest.exists():
            dest = backups_dir / f"state.db.v{from_version}.{ts}-{suffix}.bak"
            suffix += 1
        with self._lock:
            dst_conn = sqlite3.connect(str(dest))
            try:
                self._conn.backup(dst_conn)
            finally:
                dst_conn.close()
        if os.name != "nt":
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass
        existing = sorted(
            (p for p in backups_dir.iterdir() if p.is_file() and p.name.startswith("state.db.v") and p.name.endswith(".bak")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in existing[MAX_MIGRATION_BACKUPS:]:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
        return dest

    def init_schema(self) -> None:
        with self._lock:
            current_ver = self.schema_version()
            if current_ver > APP_SCHEMA_VERSION:
                raise SchemaVersionError(
                    f"数据库结构版本（v{current_ver}）高于当前应用支持的版本（v{APP_SCHEMA_VERSION}）。"
                    "可能是您此前使用过较新的 Beta 版本，请升级应用后再打开，以避免数据兼容性问题。"
                )

            has_tables = (
                self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' LIMIT 1;"
                ).fetchone()
                is not None
            )
            if has_tables and current_ver < APP_SCHEMA_VERSION:
                self.backup_before_migration(current_ver)

            self._conn.executescript(SCHEMA_SQL)

            if current_ver < 1:
                # Lightweight idempotent column migrations for upgraded Stage 1 databases.
                self._ensure_column("account_groups", "excluded_platforms_json", "TEXT NOT NULL DEFAULT '[]'")
                self._ensure_column("accounts", "proxy_url", "TEXT")
                self._ensure_column("accounts", "notes", "TEXT NOT NULL DEFAULT ''")
                # Account identity verification metadata (local session extraction / manual confirmation).
                self._ensure_column("accounts", "platform_uid", "TEXT")
                self._ensure_column("accounts", "platform_nickname", "TEXT")
                self._ensure_column("accounts", "platform_avatar_url", "TEXT")
                self._ensure_column("accounts", "identity_verified_at", "TEXT")
                self._ensure_column("accounts", "identity_source", "TEXT")
                # Multi-content-type and group analytics columns on publish_batches.
                self._ensure_column("publish_batches", "content_type", "TEXT NOT NULL DEFAULT 'video'")
                self._ensure_column("publish_batches", "media_paths_json", "TEXT NOT NULL DEFAULT '[]'")
                self._ensure_column("publish_batches", "content_body", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column("publish_batches", "article_theme", "TEXT NOT NULL DEFAULT 'modern'")
                self._ensure_column("publish_batches", "group_ids_json", "TEXT NOT NULL DEFAULT '[]'")
                # Multi-URL webhook targets on notification_settings.
                self._ensure_column("notification_settings", "webhooks_json", "TEXT NOT NULL DEFAULT '[]'")
                # V2 review reliability columns: composer snapshot for dry-run reuse & true pause flag.
                self._ensure_column("publish_batches", "composer_snapshot_json", "TEXT NOT NULL DEFAULT '{}'")
                self._ensure_column("publish_jobs", "paused", "INTEGER NOT NULL DEFAULT 0")
                # Idempotent backfill from legacy accounts.group_id into many-to-many table.
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO account_group_members (group_id, account_id, created_at)
                    SELECT group_id, id, created_at FROM accounts WHERE group_id IS NOT NULL;
                    """
                )
                self._conn.execute("PRAGMA user_version = 1;")

            if current_ver < 2:
                self._ensure_column("accounts", "profile_key", "TEXT")
                self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_accounts_profile_key ON accounts(profile_key);"
                )
                rows = self._conn.execute(
                    "SELECT id, profile_dir FROM accounts WHERE profile_key IS NULL OR profile_key = '';"
                ).fetchall()
                for row in rows:
                    key = _extract_safe_profile_key(row["profile_dir"])
                    if key:
                        self._conn.execute(
                            "UPDATE accounts SET profile_key = ? WHERE id = ?;",
                            (key, row["id"]),
                        )
                self._conn.execute("PRAGMA user_version = 2;")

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
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except sqlite3.Error:
                pass
            self._conn.close()
