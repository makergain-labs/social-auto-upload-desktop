"""Tests for zero-copy picker, 7-day thumbnail auto-prune, early missing-file detection, and history cleanup."""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from sadou.adapters.base import RunnerResult
from sadou.app import create_app
from sadou.config import Settings
from sadou.db import Database
from sadou.scheduler import JobScheduler
from sadou.service import ControlPlaneService
from sadou.state_machine import JobStatus


class _NoopAdapter:
    name = "noop"
    supported_platforms = frozenset({"douyin"})

    async def run(self, request: Any, on_event: Any, *, cancel_event: Any = None) -> RunnerResult:
        return RunnerResult(exit_code=0, saw_receipt=True)


class _RecordingNotifier:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def notify(self, kind: str, *, title: str, subtitle: str, message: str, extra: dict[str, Any] | None = None, tag: str = "") -> None:
        self.events.append({"kind": kind, "title": title, "subtitle": subtitle, "message": message, "extra": extra or {}})


def _thumb_key(path: Path, at: str = "0.50", width: int = 320) -> str:
    resolved = path.resolve()
    stat = resolved.stat()
    raw = f"{resolved}:{stat.st_size}:{stat.st_mtime_ns}:{at}:{width}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def test_prune_expired_cache_respects_active_jobs_and_7_day_window(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    db.init_schema()
    svc = ControlPlaneService(db, settings.profiles_dir)
    acc = svc.create_account("douyin", "DY", account_id="acc_dy")

    settings.media_dir.mkdir(parents=True, exist_ok=True)
    thumbs_dir = settings.media_dir / ".thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)

    active_video = tmp_path / "active.mp4"
    active_video.write_bytes(b"active-video")
    svc.create_batch_with_jobs(
        title_hint="Active Batch",
        video_path=str(active_video),
        video_sha256="sha_active",
        jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Active"}}],
        initial_status=JobStatus.QUEUED,
    )

    old_ts = (datetime.now(timezone.utc) - timedelta(days=10)).timestamp()
    recent_ts = (datetime.now(timezone.utc) - timedelta(days=2)).timestamp()

    active_thumb = thumbs_dir / f"{_thumb_key(active_video)}.jpg"
    active_thumb.write_bytes(b"active-thumb")
    os.utime(active_thumb, (old_ts, old_ts))

    old_done_thumb = thumbs_dir / "deadbeef00001111.jpg"
    old_done_thumb.write_bytes(b"old-thumb")
    os.utime(old_done_thumb, (old_ts, old_ts))

    recent_done_thumb = thumbs_dir / "cafebabe22223333.jpg"
    recent_done_thumb.write_bytes(b"recent-thumb")
    os.utime(recent_done_thumb, (recent_ts, recent_ts))

    orphan_copy = settings.media_dir / "legacy_orphan.mp4"
    orphan_copy.write_bytes(b"orphan-bytes")

    summary = svc.prune_expired_cache(settings, retention_days=7)
    assert summary["deleted_thumbs"] == 1
    assert summary["deleted_media_files"] == 1
    assert not old_done_thumb.exists()
    assert not orphan_copy.exists()
    assert active_thumb.exists()
    assert recent_done_thumb.exists()


def test_delete_and_cleanup_batches_api(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("SAU_DISABLE_NATIVE_PICKER", "1")
    settings = Settings(home_dir=tmp_path / "home")
    token = "tok_test_cleanup"
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1:17865"}
    app = create_app(settings, token=token, bound_port=17865, enable_scheduler=False)

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        acc = client.post("/api/v1/accounts", headers=headers, json={"platform": "douyin", "display_name": "DY"}).json()
        svc: ControlPlaneService = app.state.service

        # 1. Dry-run finished batch
        b_dry = svc.create_batch_with_jobs(
            title_hint="Dry Batch",
            video_path="/tmp/d.mp4",
            video_sha256="sha_d",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Dry", "dry_run": True}}],
            initial_status=JobStatus.QUEUED,
        )
        svc.transition_job(b_dry["jobs"][0]["id"], JobStatus.RUNNING)
        svc.transition_job(b_dry["jobs"][0]["id"], JobStatus.SUCCESS)

        # 2. Active queued batch (must never be deleted)
        b_active = svc.create_batch_with_jobs(
            title_hint="Active Batch",
            video_path="/tmp/a.mp4",
            video_sha256="sha_a",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Active"}}],
            initial_status=JobStatus.QUEUED,
        )

        # 3. Unknown batch (skipped unless include_unknown=True)
        b_unk = svc.create_batch_with_jobs(
            title_hint="Unknown Batch",
            video_path="/tmp/u.mp4",
            video_sha256="sha_u",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Unk"}}],
            initial_status=JobStatus.QUEUED,
        )
        svc.transition_job(b_unk["jobs"][0]["id"], JobStatus.RUNNING)
        svc.transition_job(b_unk["jobs"][0]["id"], JobStatus.UNKNOWN)

        # 4. Old finished batch (10 days old)
        b_old = svc.create_batch_with_jobs(
            title_hint="Old Batch",
            video_path="/tmp/o.mp4",
            video_sha256="sha_o",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Old"}}],
            initial_status=JobStatus.QUEUED,
        )
        old_jid = b_old["jobs"][0]["id"]
        svc.transition_job(old_jid, JobStatus.RUNNING)
        svc.transition_job(old_jid, JobStatus.SUCCESS)
        old_iso = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        with svc.db.transaction() as conn:
            conn.execute("UPDATE publish_batches SET created_at = ? WHERE id = ?", (old_iso, b_old["id"]))
            conn.execute("UPDATE publish_jobs SET created_at = ?, updated_at = ? WHERE id = ?", (old_iso, old_iso, old_jid))

        # Active batch delete rejected with 409
        r_active = client.delete(f"/api/v1/batches/{b_active['id']}", headers=headers)
        assert r_active.status_code == 409

        # Picker returns supported=False when disabled
        r_pick = client.post("/api/v1/system/pick-files", headers=headers, json={"multiple": True})
        assert r_pick.status_code == 200
        assert r_pick.json()["supported"] is False

        # Cleanup dry_run removes only b_dry
        r_dry = client.post("/api/v1/batches/cleanup", headers=headers, json={"scope": "dry_run"})
        assert r_dry.status_code == 200
        assert r_dry.json()["deleted_batches"] == 1
        assert r_dry.json()["skipped_active"] == 1
        assert r_dry.json()["skipped_unknown"] == 1

        # Cleanup older_than_days removes only b_old
        r_old = client.post(
            "/api/v1/batches/cleanup",
            headers=headers,
            json={"scope": "older_than_days", "older_than_days": 7},
        )
        assert r_old.status_code == 200
        assert r_old.json()["deleted_batches"] == 1

        # Remaining: b_active and b_unk
        remaining = {b["id"] for b in client.get("/api/v1/batches", headers=headers).json()}
        assert remaining == {b_active["id"], b_unk["id"]}

        # Single delete on b_unk succeeds
        r_del_unk = client.delete(f"/api/v1/batches/{b_unk['id']}", headers=headers)
        assert r_del_unk.status_code == 200
        assert r_del_unk.json()["deleted_batch_id"] == b_unk["id"]


def test_scheduler_detects_missing_queued_media_early(tmp_path: Path) -> None:
    from sadou.events import EventBus

    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    db.init_schema()
    svc = ControlPlaneService(db, settings.profiles_dir)
    acc = svc.create_account("douyin", "DY", account_id="acc_dy")

    video = tmp_path / "will_be_deleted.mp4"
    video.write_bytes(b"mp4-content")
    future_iso = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    batch = svc.create_batch_with_jobs(
        title_hint="Future Post",
        video_path=str(video),
        video_sha256="sha_fut",
        scheduled_at=future_iso,
        jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Future", "publish_mode": "scheduled", "scheduled_at": future_iso}}],
        initial_status=JobStatus.QUEUED,
    )
    job_id = batch["jobs"][0]["id"]

    # Delete original user file BEFORE scheduled publish time
    video.unlink()

    notifier = _RecordingNotifier()
    scheduler = JobScheduler(
        service=svc,
        adapter=_NoopAdapter(),
        event_bus=EventBus(),
        notifier=notifier,
        settings=settings,
        check_media_exists=True,
    )
    flagged = scheduler._maybe_check_queued_media(force=True)
    assert flagged == 1

    updated = svc.get_job(job_id)
    assert updated["status"] == "failed"
    assert "原素材文件已丢失或被移动" in (updated["error_detail"] or "")
    assert any("找不到" in e["title"] for e in notifier.events)


def test_expand_media_paths_expands_folder_and_skips_hidden(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "home")
    token = "tok_test_expand"
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1:17865"}
    app = create_app(settings, token=token, bound_port=17865, enable_scheduler=False)

    pkg_dir = tmp_path / "awesome_post"
    nested = pkg_dir / "covers"
    nested.mkdir(parents=True)
    video = pkg_dir / "我的视频 #AI #效率工具.mp4"
    video.write_bytes(b"mp4")
    cover16 = nested / "cover_16_9.jpg"
    cover16.write_bytes(b"jpg")
    cover34 = pkg_dir / "cover_3_4.png"
    cover34.write_bytes(b"png")
    (pkg_dir / ".DS_Store").write_bytes(b"hidden")
    (pkg_dir / "notes.bin").write_bytes(b"ignored")

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        res = client.post(
            "/api/v1/media/expand-paths",
            headers=headers,
            json={"paths": [str(pkg_dir)]},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["had_directory"] is True
        assert body["directory_names"] == ["awesome_post"]
        returned = body["files"]
        assert str(video.resolve()) in returned
        assert str(cover16.resolve()) in returned
        assert str(cover34.resolve()) in returned
        assert all(".DS_Store" not in p for p in returned)
        assert all("notes.bin" not in p for p in returned)



def test_open_storage_dir_endpoint(tmp_path: Path, monkeypatch: Any) -> None:
    settings = Settings(home_dir=tmp_path / "sau-open-dir")
    app = create_app(settings=settings, token="test-token-open-dir")
    launched: list[list[str]] = []
    monkeypatch.setattr("sadou.routers.system.subprocess.Popen", lambda args, **_: launched.append(list(args)))
    monkeypatch.setattr("sadou.routers.system.sys.platform", "darwin")

    headers = {"Authorization": "Bearer test-token-open-dir"}
    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        for key, expected in (
            ("home", settings.home_dir),
            ("logs", settings.logs_dir),
            ("profiles", settings.profiles_dir),
        ):
            resp = client.post("/api/v1/system/storage/open-dir", json={"target": key}, headers=headers)
            assert resp.status_code == 200
            data = resp.json()
            assert data["ok"] is True
            assert data["path"] == str(expected)
        bad = client.post("/api/v1/system/storage/open-dir", json={"target": "etc"}, headers=headers)
        assert bad.status_code == 422

    assert launched == [
        ["open", str(settings.home_dir)],
        ["open", str(settings.logs_dir)],
        ["open", str(settings.profiles_dir)],
    ]


def test_open_external_url_endpoint(tmp_path: Path, monkeypatch: Any) -> None:
    settings = Settings(home_dir=tmp_path / "sau-open-url")
    app = create_app(settings=settings, token="test-token-open-url")
    launched: list[list[str]] = []
    monkeypatch.setattr("sadou.routers.system.subprocess.Popen", lambda args, **_: launched.append(list(args)))
    monkeypatch.setattr("sadou.routers.system.sys.platform", "darwin")

    headers = {"Authorization": "Bearer test-token-open-url"}
    valid_url = "https://github.com/makergain-labs/social-auto-upload-desktop"
    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        resp = client.post("/api/v1/system/open-url", json={"url": valid_url}, headers=headers)
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "url": valid_url}

        for bad_url in (
            "file:///etc/passwd",
            "javascript:alert(1)",
            "https://example.com\nfoo",
        ):
            bad = client.post("/api/v1/system/open-url", json={"url": bad_url}, headers=headers)
            assert bad.status_code == 400

    assert launched == [["open", valid_url]]


def test_batch_notice_says_what_happened_in_words(tmp_path: Path) -> None:
    from types import SimpleNamespace

    def notice(*statuses: str) -> list[dict[str, Any]]:
        jobs = [{"status": s, "payload": {}, "work_id": None, "work_url": None} for s in statuses]
        notifier = _RecordingNotifier()
        fake = SimpleNamespace(
            notifier=notifier, service=SimpleNamespace(get_batch=lambda _id: {"title_hint": "第3集", "jobs": jobs})
        )
        JobScheduler._maybe_notify_batch_complete(fake, "batch_1")  # type: ignore[arg-type]
        return notifier.events

    assert [(e["title"], e["message"]) for e in notice("success", "success")] == [("发布成功", "2 个账号发布成功")]
    assert [(e["title"], e["message"]) for e in notice("success", "failed")] == [
        ("有投稿要你处理", "1 个账号发布成功，1 个没发出去")
    ]
    assert notice("cancelled") == []
    assert notice("success", "queued") == []
