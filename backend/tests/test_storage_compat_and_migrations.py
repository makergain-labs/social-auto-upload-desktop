"""Tests for versioned SQLite migrations, portable profile keys, app_kv, WAL checkpoint, and disk hygiene."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings, default_home_dir
from sadou.db import APP_SCHEMA_VERSION, MAX_MIGRATION_BACKUPS, Database, SchemaVersionError
from sadou.events import EventBus
from sadou.logging_store import prune_old_logs
from sadou.service import (
    ControlPlaneService,
    JSON_SCHEMA_VERSION,
    _canonical_idempotency_payload,
    compute_idempotency_key,
)
from sadou.state_machine import JobStatus
from sadou.updater import BuildInfo, UpdateManager


def test_legacy_v0_migration_creates_backup_and_backfills_profile_key(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE account_groups (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            default_tags_json TEXT NOT NULL DEFAULT '[]',
            default_ai_declaration INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE accounts (
            id TEXT PRIMARY KEY,
            platform TEXT NOT NULL,
            display_name TEXT NOT NULL,
            group_id TEXT,
            profile_dir TEXT NOT NULL,
            health_status TEXT NOT NULL DEFAULT 'unknown',
            last_ok_at TEXT,
            last_checked_at TEXT,
            created_at TEXT NOT NULL
        );
        INSERT INTO accounts (id, platform, display_name, profile_dir, created_at)
        VALUES ('acc_win', 'douyin', 'WinAcc', 'C:\\Users\\Alice\\.sau-desktop\\profiles\\prof_abcdef123456', '2026-01-01T00:00:00+00:00');
        INSERT INTO accounts (id, platform, display_name, profile_dir, created_at)
        VALUES ('acc_mac', 'bilibili', 'MacAcc', '/Users/alice/.sau-desktop/profiles/prof_9876543210ab', '2026-01-01T00:00:00+00:00');
        PRAGMA user_version = 0;
        """
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    try:
        db.init_schema()
        assert db.schema_version() == APP_SCHEMA_VERSION
        backups_dir = tmp_path / "backups"
        baks = list(backups_dir.glob("state.db.v0.*.bak"))
        assert len(baks) == 1

        win_row = db.fetchone("SELECT profile_key FROM accounts WHERE id = 'acc_win'")
        mac_row = db.fetchone("SELECT profile_key FROM accounts WHERE id = 'acc_mac'")
        assert win_row is not None and win_row["profile_key"] == "prof_abcdef123456"
        assert mac_row is not None and mac_row["profile_key"] == "prof_9876543210ab"

        # Backup pruning caps snapshots at MAX_MIGRATION_BACKUPS
        for i in range(MAX_MIGRATION_BACKUPS + 3):
            res = db.backup_before_migration(i)
            assert res is not None and res.is_file()
        remaining = list(backups_dir.glob("state.db.v*.bak"))
        assert len(remaining) <= MAX_MIGRATION_BACKUPS
    finally:
        db.close()


def test_downgrade_guard_rejects_newer_schema_version(tmp_path: Path) -> None:
    db_path = tmp_path / "future.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA user_version = 999;")
    conn.commit()
    conn.close()

    db = Database(db_path)
    try:
        with pytest.raises(SchemaVersionError, match="999"):
            db.init_schema()
    finally:
        db.close()


def test_reconcile_moved_profiles_self_heals_after_home_move(tmp_path: Path) -> None:
    old_home = tmp_path / "old_home"
    new_home = tmp_path / "new_home"
    old_settings = Settings(home_dir=old_home)
    db1 = Database(old_settings.db_path)
    db1.init_schema()
    svc1 = ControlPlaneService(db1, old_settings.profiles_dir)
    acc = svc1.create_account("douyin", "Portable")
    old_profile = Path(acc["profile_dir"])
    (old_profile / "storage_state.json").write_text('{"cookies": []}', encoding="utf-8")
    db1.close()

    shutil.move(str(old_home), str(new_home))

    new_settings = Settings(home_dir=new_home)
    db2 = Database(new_settings.db_path)
    try:
        db2.init_schema()
        svc2 = ControlPlaneService(db2, new_settings.profiles_dir)
        updated_count = svc2.reconcile_moved_profiles()
        assert updated_count == 1
        healed = svc2.get_account(acc["id"])
        expected_dir = (new_settings.profiles_dir / acc["profile_key"]).resolve()
        assert Path(healed["profile_dir"]).resolve() == expected_dir
        assert (Path(healed["profile_dir"]) / "storage_state.json").is_file()
    finally:
        db2.close()


def test_json_version_stamp_does_not_alter_idempotency_key(tmp_path: Path) -> None:
    legacy_payload = {"title": "Hello", "description": "World", "tags": ["ai"], "publish_mode": "automatic"}
    versioned_payload = {**legacy_payload, "_v": JSON_SCHEMA_VERSION}
    canon_legacy = _canonical_idempotency_payload(legacy_payload, platform="douyin")
    canon_versioned = _canonical_idempotency_payload(versioned_payload, platform="douyin")
    assert canon_legacy == canon_versioned
    assert "_v" not in canon_versioned
    assert compute_idempotency_key("sha123", "acc_1", "douyin", canon_legacy) == compute_idempotency_key(
        "sha123", "acc_1", "douyin", canon_versioned
    )

    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    try:
        db.init_schema()
        svc = ControlPlaneService(db, settings.profiles_dir)
        acc = svc.create_account("douyin", "StampTest")
        batch = svc.create_batch_with_jobs(
            title_hint="Stamped",
            video_path="/tmp/v.mp4",
            video_sha256="sha_v1",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Stamped"}}],
            composer_snapshot={"title": "Stamped"},
            initial_status=JobStatus.QUEUED,
        )
        raw_job = db.fetchone("SELECT payload_json FROM publish_jobs WHERE id = ?", (batch["jobs"][0]["id"],))
        raw_batch = db.fetchone("SELECT composer_snapshot_json FROM publish_batches WHERE id = ?", (batch["id"],))
        assert json.loads(raw_job["payload_json"])["_v"] == JSON_SCHEMA_VERSION
        assert json.loads(raw_batch["composer_snapshot_json"])["_v"] == JSON_SCHEMA_VERSION

        draft = svc.save_draft(title="MyDraft", content_type="video", data={"title": "MyDraft"})
        raw_draft = db.fetchone("SELECT data_json FROM local_drafts WHERE id = ?", (draft["id"],))
        assert json.loads(raw_draft["data_json"])["_v"] == JSON_SCHEMA_VERSION
    finally:
        db.close()


def test_app_kv_crud_and_http_api(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "home")
    token = "tok_kv_test"
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1:17865"}
    app = create_app(settings, token=token, bound_port=17865, enable_scheduler=False)

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        assert client.get("/api/v1/kv/batch_publish_autosave", headers=headers).status_code == 404

        r_bad = client.put("/api/v1/kv/bad%20key!", headers=headers, json={"value": {}})
        assert r_bad.status_code == 400

        r_put = client.put(
            "/api/v1/kv/batch_publish_autosave",
            headers=headers,
            json={"value": {"rows": [{"title": "A"}]}, "schema_version": 2},
        )
        assert r_put.status_code == 200
        assert r_put.json()["schema_version"] == 2
        assert r_put.json()["value"]["rows"][0]["title"] == "A"

        r_get = client.get("/api/v1/kv/batch_publish_autosave", headers=headers)
        assert r_get.status_code == 200
        assert r_get.json()["value"]["rows"][0]["title"] == "A"

        r_del = client.delete("/api/v1/kv/batch_publish_autosave", headers=headers)
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True
        assert client.get("/api/v1/kv/batch_publish_autosave", headers=headers).status_code == 404


def test_wal_checkpoint_on_close_and_storage_summary_fields(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    db.init_schema()
    svc = ControlPlaneService(db, settings.profiles_dir)
    svc.set_kv("ui.disclaimer_ack", {"acknowledged": True})
    (settings.updates_dir / "0.1.0").mkdir(parents=True, exist_ok=True)
    (settings.updates_dir / "0.1.0" / "pkg.zip").write_bytes(b"123456")

    summary = svc.storage_summary(settings)
    assert summary["db_schema_version"] == APP_SCHEMA_VERSION
    assert summary["updates_size_bytes"] == 6
    assert "evidence_size_bytes" in summary
    assert "engine_runtime_size_bytes" in summary
    assert "backups_size_bytes" in summary

    db.close()
    wal_file = Path(f"{settings.db_path}-wal")
    assert (not wal_file.exists()) or wal_file.stat().st_size == 0


def test_updater_prune_installed_updates_and_legacy_log_cleanup(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    try:
        db.init_schema()
        svc = ControlPlaneService(db, settings.profiles_dir)
        updater = UpdateManager(
            service=svc,
            event_bus=EventBus(),
            updates_dir=settings.updates_dir,
            build_info=BuildInfo(
                version="0.2.0",
                build_number=10,
                built_at="",
                channel_hint="stable",
                platform="macos",
                arch="arm64",
                is_dev_build=False,
            ),
        )
        (settings.updates_dir / "0.1.0").mkdir(parents=True, exist_ok=True)
        (settings.updates_dir / "0.2.0").mkdir(parents=True, exist_ok=True)
        (settings.updates_dir / "0.3.0").mkdir(parents=True, exist_ok=True)
        (settings.updates_dir / ".extract-123").mkdir(parents=True, exist_ok=True)
        (settings.updates_dir / "apply-macos-update.sh").write_text("#!/bin/sh\n", encoding="utf-8")

        removed = updater.prune_installed_updates()
        assert removed == 4
        assert not (settings.updates_dir / "0.1.0").exists()
        assert not (settings.updates_dir / "0.2.0").exists()
        assert not (settings.updates_dir / ".extract-123").exists()
        assert not (settings.updates_dir / "apply-macos-update.sh").exists()
        assert (settings.updates_dir / "0.3.0").is_dir()

        # Expired daemon-cli log and legacy root daemon.log should both be pruned
        settings.logs_dir.mkdir(parents=True, exist_ok=True)
        old_day = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d")
        old_cli_log = settings.logs_dir / f"daemon-cli-{old_day}.log"
        old_cli_log.write_text("old", encoding="utf-8")
        legacy_root = settings.home_dir / "daemon.log"
        legacy_root.write_text("legacy", encoding="utf-8")
        old_ts = (datetime.now(timezone.utc) - timedelta(days=10)).timestamp()
        os.utime(legacy_root, (old_ts, old_ts))

        prune_res = prune_old_logs(settings.logs_dir, db, retention_days=7)
        assert prune_res["deleted_daemon_log_files"] == 2
        assert not old_cli_log.exists()
        assert not legacy_root.exists()
    finally:
        db.close()


def test_default_home_dir_ignores_blank_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SADOU_HOME", "   ")
    monkeypatch.setenv("SAU_DESKTOP_HOME", "   ")
    assert default_home_dir() == (tmp_path / ".sadou").resolve()

    legacy_env = tmp_path / "custom-legacy"
    monkeypatch.setenv("SAU_DESKTOP_HOME", str(legacy_env))
    assert default_home_dir() == legacy_env.resolve()

    primary_env = tmp_path / "custom-sadou"
    monkeypatch.setenv("SADOU_HOME", str(primary_env))
    assert default_home_dir() == primary_env.resolve()

    monkeypatch.delenv("SADOU_HOME", raising=False)
    monkeypatch.delenv("SAU_DESKTOP_HOME", raising=False)
    legacy_dir = tmp_path / ".sau-desktop"
    legacy_dir.mkdir()
    assert default_home_dir() == legacy_dir.resolve()

    primary_dir = tmp_path / ".sadou"
    primary_dir.mkdir()
    assert default_home_dir() == primary_dir.resolve()
