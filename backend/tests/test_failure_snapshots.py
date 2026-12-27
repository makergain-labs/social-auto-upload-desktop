from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.db import Database
from sadou.failure_snapshots import (
    list_job_failure_snapshots,
    resolve_job_failure_screenshot,
)
from sadou.logging_store import prune_old_logs

_MIN_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"


def _write_snapshot(
    failures_dir: Path,
    stem: str,
    *,
    job_id: str,
    ts: str,
    version: int | None = 2,
    png_name: str | None = None,
    png_bytes: bytes = _MIN_PNG,
    error_message: str = "boom",
    redacted_reason: str | None = None,
) -> Path:
    failures_dir.mkdir(parents=True, exist_ok=True)
    if png_name:
        (failures_dir / png_name).write_bytes(png_bytes)
    meta: dict[str, object] = {
        "ts": ts,
        "platform": "douyin",
        "action": "publish_video",
        "job_id": job_id,
        "error_type": "TimeoutError",
        "error_message": error_message,
        "safe_screenshots": [png_name] if (png_name and not redacted_reason) else [],
        "pages": [
            {
                "index": 0,
                "url": "https://creator.douyin.com/upload?token=secret&foo=1#frag",
                "title": "上传视频",
                "text_snippet": "上传失败提示",
                "dom_clues": {"errors": ["上传超时"], "dialogs": [{"tag": "DIV", "cls": "modal", "text": "重试"}]},
                "screenshot": None if redacted_reason else png_name,
                "redacted_reason": redacted_reason,
            }
        ],
    }
    if version is not None:
        meta["capture_safety_version"] = version
    path = failures_dir / f"{stem}.json"
    path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return path


def test_list_and_legacy_redaction(tmp_path: Path) -> None:
    failures_dir = tmp_path / "failures"
    _write_snapshot(
        failures_dir,
        "2026-12-25_010000_douyin_publish_video_job_1",
        job_id="job_1",
        ts="2026-12-25T01:00:00+00:00",
        version=1,
        png_name="2026-12-25_010000_douyin_publish_video_job_1_p0.png",
    )
    _write_snapshot(
        failures_dir,
        "2026-12-25_020000_douyin_publish_video_job_1",
        job_id="job_1",
        ts="2026-12-25T02:00:00+00:00",
        version=2,
        png_name="2026-12-25_020000_douyin_publish_video_job_1_p0.png",
    )
    _write_snapshot(
        failures_dir,
        "2026-12-25_030000_douyin_publish_video_job_2",
        job_id="job_2",
        ts="2026-12-25T03:00:00+00:00",
        version=2,
        png_name="2026-12-25_030000_douyin_publish_video_job_2_p0.png",
    )

    snaps = list_job_failure_snapshots(failures_dir, "job_1")
    assert len(snaps) == 2
    # Newest first, chronological attempt_index
    assert snaps[0]["attempt_index"] == 2
    assert snaps[0]["legacy_redacted"] is False
    assert snaps[0]["safe_screenshots"] == ["2026-12-25_020000_douyin_publish_video_job_1_p0.png"]
    assert snaps[0]["pages"][0]["dom_clues"]["errors"] == ["上传超时"]
    assert "?" not in snaps[0]["pages"][0]["url"]
    assert "#" not in snaps[0]["pages"][0]["url"]

    assert snaps[1]["attempt_index"] == 1
    assert snaps[1]["legacy_redacted"] is True
    assert snaps[1]["safe_screenshots"] == []
    assert snaps[1]["pages"] == []
    assert snaps[1]["error_message"] == ""


def test_resolve_screenshot_blocks_traversal_symlink_bad_magic_and_foreign_job(tmp_path: Path) -> None:
    failures_dir = tmp_path / "failures"
    good_png = "2026-12-25_020000_douyin_publish_video_job_1_p0.png"
    bad_png = "2026-12-25_020001_douyin_publish_video_job_1_p0.png"
    foreign_png = "2026-12-25_030000_douyin_publish_video_job_2_p0.png"
    _write_snapshot(failures_dir, "2026-12-25_020000_douyin_publish_video_job_1", job_id="job_1", ts="2026-12-25T02:00:00+00:00", png_name=good_png)
    _write_snapshot(failures_dir, "2026-12-25_020001_douyin_publish_video_job_1", job_id="job_1", ts="2026-12-25T02:00:01+00:00", png_name=bad_png, png_bytes=b"NOT_A_PNG")
    _write_snapshot(failures_dir, "2026-12-25_030000_douyin_publish_video_job_2", job_id="job_2", ts="2026-12-25T03:00:00+00:00", png_name=foreign_png)

    secret = tmp_path / "secret.png"
    secret.write_bytes(_MIN_PNG)
    sym_png = "2026-12-25_020002_douyin_publish_video_job_1_p0.png"
    try:
        (failures_dir / sym_png).symlink_to(secret)
    except OSError:
        # Windows without Developer Mode cannot create symlinks; the other checks still run.
        assert sys.platform == "win32"
    _write_snapshot(failures_dir, "2026-12-25_020002_douyin_publish_video_job_1", job_id="job_1", ts="2026-12-25T02:00:02+00:00", png_name=None)

    assert resolve_job_failure_screenshot(failures_dir, "job_1", good_png) == (failures_dir / good_png).resolve()
    assert resolve_job_failure_screenshot(failures_dir, "job_1", "../secret.png") is None
    assert resolve_job_failure_screenshot(failures_dir, "job_1", sym_png) is None
    assert resolve_job_failure_screenshot(failures_dir, "job_1", bad_png) is None
    assert resolve_job_failure_screenshot(failures_dir, "job_1", foreign_png) is None


def test_api_endpoints_and_headers(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sadou-home", port=17865)
    app = create_app(settings, token="test-token", bound_port=17865)
    headers = {"Authorization": "Bearer test-token"}

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        assert client.get("/api/v1/jobs/nonexistent/failure-snapshots", headers=headers).status_code == 404

        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "测试号"},
        ).json()
        batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "snap test",
                "video_path": "/tmp/demo.mp4",
                "video_sha256": "a" * 64,
                "dry_run": True,
                "jobs": [{"account_id": acc["id"], "payload": {"title": "demo"}}],
            },
        ).json()
        job_id = batch["jobs"][0]["id"]
        png_name = f"2026-12-25_040000_douyin_publish_video_{job_id}_p0.png"
        _write_snapshot(
            settings.failures_dir,
            f"2026-12-25_040000_douyin_publish_video_{job_id}",
            job_id=job_id,
            ts="2026-12-25T04:00:00+00:00",
            version=2,
            png_name=png_name,
        )

        list_res = client.get(f"/api/v1/jobs/{job_id}/failure-snapshots", headers=headers)
        assert list_res.status_code == 200
        assert len(list_res.json()["snapshots"]) == 1

        img_res = client.get(f"/api/v1/jobs/{job_id}/failure-snapshots/{png_name}", headers=headers)
        assert img_res.status_code == 200
        assert img_res.headers["content-type"] == "image/png"
        assert img_res.headers["cache-control"] == "no-store"
        assert img_res.headers["x-content-type-options"] == "nosniff"
        assert img_res.content == _MIN_PNG

        assert client.get(f"/api/v1/jobs/{job_id}/failure-snapshots/missing.png", headers=headers).status_code == 404


def test_prune_old_logs_enforces_max_failure_bytes(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    failures_dir = logs_dir / "failures"
    failures_dir.mkdir(parents=True)
    db = Database(tmp_path / "test.db")
    db.init_schema()
    try:
        now = datetime.now(timezone.utc)
        old_file = failures_dir / "old.png"
        mid_file = failures_dir / "mid.png"
        new_file = failures_dir / "new.png"
        for i, fp in enumerate((old_file, mid_file, new_file)):
            fp.write_bytes(b"x" * 100)
            ts = (now - timedelta(hours=3 - i)).timestamp()
            os.utime(fp, (ts, ts))

        summary = prune_old_logs(logs_dir, db, retention_days=7, now=now, max_failure_bytes=200)
        assert summary["deleted_failure_files"] == 1
        assert not old_file.exists()
        assert mid_file.exists()
        assert new_file.exists()
    finally:
        db.close()
