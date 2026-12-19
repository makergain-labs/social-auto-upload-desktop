from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from sau_desktop.db import Database


def test_wal_mode_and_foreign_keys_enabled(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    try:
        db.init_schema()
        assert db.journal_mode() == "wal"
        fk_row = db.fetchone("PRAGMA foreign_keys;")
        assert fk_row is not None and fk_row[0] == 1
    finally:
        db.close()


def test_all_expected_tables_and_columns_exist(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    try:
        db.init_schema()
        tables = {
            row["name"]
            for row in db.fetchall(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        expected_tables = {
            "account_groups",
            "accounts",
            "publish_batches",
            "publish_jobs",
            "job_logs",
            "ai_providers",
        }
        assert expected_tables.issubset(tables)

        def columns_of(table: str) -> set[str]:
            return {row["name"] for row in db.fetchall(f"PRAGMA table_info({table});")}

        assert {
            "id",
            "name",
            "default_tags_json",
            "default_ai_declaration",
            "created_at",
        }.issubset(columns_of("account_groups"))
        assert {
            "id",
            "platform",
            "display_name",
            "group_id",
            "profile_dir",
            "health_status",
            "last_ok_at",
            "last_checked_at",
            "created_at",
        }.issubset(columns_of("accounts"))
        assert {
            "id",
            "title_hint",
            "video_path",
            "video_sha256",
            "cover_map_json",
            "scheduled_at",
            "ai_declaration",
            "created_at",
        }.issubset(columns_of("publish_batches"))
        assert {
            "id",
            "batch_id",
            "account_id",
            "platform",
            "payload_json",
            "status",
            "idempotency_key",
            "work_id",
            "work_url",
            "error_code",
            "error_detail",
            "clicked_publish",
            "lease_until",
            "created_at",
            "updated_at",
        }.issubset(columns_of("publish_jobs"))
        assert {"id", "job_id", "ts", "level", "message"}.issubset(columns_of("job_logs"))
        assert {
            "id",
            "name",
            "kind",
            "base_url",
            "model",
            "keychain_ref",
            "enabled",
        }.issubset(columns_of("ai_providers"))
    finally:
        db.close()


def test_db_check_constraints_and_partial_unique_idempotency_index(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    try:
        db.init_schema()
        now = "2026-12-19T12:00:00+00:00"
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO accounts (id, platform, display_name, profile_dir, created_at) "
                "VALUES ('acc_1', 'douyin', 'Main', '/tmp/p1', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO publish_batches (id, video_path, video_sha256, created_at) "
                "VALUES ('bat_1', '/tmp/v.mp4', 'abc123', ?)",
                (now,),
            )

        # Invalid status rejected
        with pytest.raises(sqlite3.IntegrityError):
            with db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO publish_jobs (
                        id, batch_id, account_id, platform, status, idempotency_key, created_at, updated_at
                    ) VALUES ('job_bad_status', 'bat_1', 'acc_1', 'douyin', 'bogus', 'k1', ?, ?)
                    """,
                    (now, now),
                )

        # Invalid error_code rejected
        with pytest.raises(sqlite3.IntegrityError):
            with db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO publish_jobs (
                        id, batch_id, account_id, platform, status, idempotency_key, error_code, created_at, updated_at
                    ) VALUES ('job_bad_err', 'bat_1', 'acc_1', 'douyin', 'failed', 'k2', 'not_a_code', ?, ?)
                    """,
                    (now, now),
                )

        # Partial unique index allows failed + new active with same key, blocks two active with same key
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO publish_jobs (
                    id, batch_id, account_id, platform, status, idempotency_key, created_at, updated_at
                ) VALUES ('job_failed', 'bat_1', 'acc_1', 'douyin', 'failed', 'dup_key', ?, ?)
                """,
                (now, now),
            )
            conn.execute(
                """
                INSERT INTO publish_jobs (
                    id, batch_id, account_id, platform, status, idempotency_key, created_at, updated_at
                ) VALUES ('job_active', 'bat_1', 'acc_1', 'douyin', 'queued', 'dup_key', ?, ?)
                """,
                (now, now),
            )

        with pytest.raises(sqlite3.IntegrityError):
            with db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO publish_jobs (
                        id, batch_id, account_id, platform, status, idempotency_key, created_at, updated_at
                    ) VALUES ('job_active_2', 'bat_1', 'acc_1', 'douyin', 'unknown', 'dup_key', ?, ?)
                    """,
                    (now, now),
                )
    finally:
        db.close()
