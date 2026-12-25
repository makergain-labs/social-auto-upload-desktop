"""Regression tests for cross-review round 1 findings."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from sadou.client import DaemonClient
from sadou.config import Settings
from sadou.db import Database
from sadou.events import EventBus
from sadou.policies import resolve_schedule_strategy, validate_publish_payload
from sadou.service import ControlPlaneService, find_missing_batch_media
from sadou.state_machine import JobStatus
from sadou.telemetry import TelemetryManager, sanitize_crash_summary
from sadou.updater import BuildInfo, UpdateManager
from sadou.upstream_bridge import VENDORED_SAU_DIR


def _ensure_vendor(monkeypatch: pytest.MonkeyPatch) -> None:
    if str(VENDORED_SAU_DIR) not in sys.path:
        monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))


def test_toutiao_and_youtube_schedule_strategy() -> None:
    assert resolve_schedule_strategy("youtube", content_type="video") == "platform"
    assert resolve_schedule_strategy("toutiao", content_type="video") == "platform"
    assert resolve_schedule_strategy("toutiao", content_type="article") == "local"
    assert resolve_schedule_strategy("toutiao", content_type="image_note") == "local"


def test_malformed_article_assets_isolated_and_rejected(tmp_path: Path) -> None:
    assert find_missing_batch_media({"content_type": "article"}, {"article_assets": 123}) == []
    assert find_missing_batch_media({"content_type": "image_note", "media_paths": "not_a_list"}, {}) == []

    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    try:
        db.init_schema()
        svc = ControlPlaneService(db, settings.profiles_dir)
        acc = svc.create_account("wechat", "WC")
        with pytest.raises(ValueError, match="article_assets"):
            svc.create_batch_with_jobs(
                title_hint="Bad",
                content_type="article",
                content_body="hello",
                jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Bad", "article_assets": 123}}],
                initial_status=JobStatus.QUEUED,
            )
    finally:
        db.close()


def test_sanitize_crash_summary_strips_paths_and_filenames() -> None:
    raw = (
        "File not found: /Users/alice/Projects/Private-Campaign.mp4 "
        "and C:\\Users\\Alice\\Videos\\SecretClip.mov "
        "and bare_secret_file.jpg"
    )
    sanitized = sanitize_crash_summary(raw)
    assert "Private-Campaign" not in sanitized
    assert "SecretClip" not in sanitized
    assert "bare_secret_file" not in sanitized
    assert "alice" not in sanitized.lower()


def test_x_rejects_more_than_four_images(tmp_path: Path) -> None:
    imgs = []
    for i in range(5):
        p = tmp_path / f"img_{i}.png"
        p.write_bytes(b"png")
        imgs.append(str(p))
    res = validate_publish_payload(
        "x",
        content_type="image_note",
        media_paths=imgs,
        title="Test",
        description="Body",
        dry_run=True,
        check_file_exists=False,
    )
    assert any("4 张" in err for err in res["errors"])


def test_x_refresh_mutates_creds_in_place_and_verifies_uid_before_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ensure_vendor(monkeypatch)
    from uploader.x_uploader import main as x_mod

    creds_path = tmp_path / "x_credentials.json"
    creds = {
        "oauth2_client_id": "cid",
        "oauth2_access_token": "valid_tok",
        "oauth2_refresh_token": "old_ref",
    }
    creds_path.write_text(json.dumps(creds), encoding="utf-8")

    monkeypatch.setenv("SAU_EXPECTED_PLATFORM_UID", "999")

    class _Resp:
        def __init__(self, code: int, data: dict[str, Any]) -> None:
            self.status_code = code
            self.ok = 200 <= code < 300
            self._data = data
            self.text = json.dumps(data)

        def json(self) -> dict[str, Any]:
            return self._data

    def fake_request(method: str, url: str, **_kwargs: Any) -> _Resp:
        if method == "GET" and url == x_mod.X_USERS_ME_URL:
            return _Resp(200, {"data": {"id": "111", "username": "wrong_user"}})
        raise AssertionError(f"Should never reach POST {url} on UID mismatch")

    monkeypatch.setattr(x_mod.requests, "request", fake_request)
    with pytest.raises(RuntimeError, match="不一致"):
        x_mod.create_tweet("hello", None, creds_path, creds)

    # Also test in-place refresh mutation on 401
    monkeypatch.delenv("SAU_EXPECTED_PLATFORM_UID", raising=False)
    monkeypatch.setattr(
        x_mod,
        "refresh_oauth2_token",
        lambda *_a, **_kw: {
            "oauth2_client_id": "cid",
            "oauth2_access_token": "new_tok",
            "oauth2_refresh_token": "new_ref",
        },
    )
    calls = {"n": 0}

    def fake_req_401(method: str, url: str, headers=None, **_kwargs: Any) -> _Resp:
        calls["n"] += 1
        if calls["n"] == 1:
            return _Resp(401, {"error": "expired"})
        assert headers["Authorization"] == "Bearer new_tok"
        return _Resp(200, {"ok": True})

    monkeypatch.setattr(x_mod.requests, "request", fake_req_401)
    resp, out = x_mod._request_with_refresh("GET", x_mod.X_USERS_ME_URL, creds_path, creds)
    assert resp.ok
    assert creds["oauth2_access_token"] == "new_tok"
    assert out["oauth2_refresh_token"] == "new_ref"


def test_daemon_client_request_forwards_timeout(tmp_path: Path) -> None:
    client = DaemonClient(home_dir=tmp_path)
    seen: dict[str, Any] = {}

    def fake_raw(method: str, path: str, *, body=None, query=None, timeout=None):
        seen["timeout"] = timeout
        return {"ok": True}

    client._request_raw = fake_raw  # type: ignore[method-assign]
    client.ensure_running = lambda **_kw: {"status": "ok"}  # type: ignore[method-assign]
    client.download_update(wait=True)
    assert seen["timeout"] == 300.0


def test_updater_recheck_restores_downloaded_status(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    try:
        db.init_schema()
        svc = ControlPlaneService(db, settings.profiles_dir)
        pkg = settings.updates_dir / "0.2.0" / "Sadou-mac-0.2.0.pkg"
        pkg.parent.mkdir(parents=True, exist_ok=True)
        pkg.write_bytes(b"pkg")

        updater = UpdateManager(
            service=svc,
            event_bus=EventBus(),
            updates_dir=settings.updates_dir,
            build_info=BuildInfo(
                version="0.1.0",
                build_number=1,
                built_at="",
                channel_hint="stable",
                platform="macos",
                arch="arm64",
                is_dev_build=False,
            ),
            manifest_url="https://example.invalid/manifest.json",
            fetch_json=lambda _url: {
                "version": "0.2.0",
                "platforms": {
                    "macos-universal": {
                        "filename": "Sadou-mac-0.2.0.pkg",
                        "url": "https://example.invalid/Sadou-mac-0.2.0.pkg",
                        "size_bytes": 3,
                    }
                },
            },
        )
        updater._available_update = {"version": "0.2.0"}
        updater._download_progress["file_path"] = str(pkg)
        state = asyncio.run(updater.check_for_updates(manual=True))
        assert state["status"] == "downloaded"
    finally:
        db.close()


def test_telemetry_worker_thread_dispatch_and_build_meta_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    meta = tmp_path / "build-meta.json"
    meta.write_text(json.dumps({"version": "2.4.6", "build_number": 42, "channel": "stable"}), encoding="utf-8")
    monkeypatch.setenv("SAU_BUILD_META_PATH", str(meta))

    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    try:
        db.init_schema()
        svc = ControlPlaneService(db, settings.profiles_dir)
        svc.update_telemetry_settings(share_anonymous_telemetry=True)
        posted: list[dict[str, Any]] = []
        tm = TelemetryManager(
            service=svc,
            event_bus=EventBus(),
            http_post=lambda _url, payload, _timeout: (posted.append(payload) is None),
        )

        async def _run() -> None:
            tm._loop = asyncio.get_running_loop()
            done = threading.Event()

            def _worker() -> None:
                tm.report_crash(source="frontend", summary="Error at /Users/bob/secret_clip.mp4")
                done.set()

            await asyncio.to_thread(_worker)
            assert done.is_set()
            await asyncio.sleep(0.05)
            await tm.stop()

        asyncio.run(_run())
        assert len(posted) == 1
        assert posted[0]["app_version"] == "2.4.6"
        assert "secret_clip" not in posted[0]["summary"]
    finally:
        db.close()


def test_wechat_command_exits_nonzero_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _ensure_vendor(monkeypatch)
    from sau_commands import wechat as wx_cmd

    class _FakeArgs:
        action = "upload-article"
        account = "acc_1"
        title = "T"
        content_file = "/tmp/a.md"
        digest = ""
        author = ""
        cover = None
        originality = False
        no_broadcast = True
        prepare_only = False
        headless = True
        debug = False
        qr_timeout = 5

    class _FakeWechat:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def main(self) -> dict[str, Any]:
            return {"success": False, "status": "submission_unknown", "message": "timeout"}

    monkeypatch.setattr(wx_cmd, "resolve_account_file", lambda *_a: Path("/tmp/state.json"))
    monkeypatch.setattr(wx_cmd, "WechatArticle", _FakeWechat)
    rc = asyncio.run(wx_cmd.run(_FakeArgs()))
    assert rc == 2


def test_bilibili_schedule_preserves_beijing_tz(monkeypatch: pytest.MonkeyPatch) -> None:
    _ensure_vendor(monkeypatch)
    from sau_commands import bilibili as bili_cmd
    from uploader.bilibili_uploader import native_client

    captured: dict[str, object] = {}

    def _fake_publish(cookie_file, **kwargs):
        captured["cookie_file"] = cookie_file
        captured.update(kwargs)
        return {"platform": "bilibili", "status": "submitted", "bvid": "BV1xx"}

    monkeypatch.setattr(bili_cmd, "resolve_account_file", lambda *_a: Path("/tmp/bili.json"))
    monkeypatch.setattr(Path, "exists", lambda _self: True)
    monkeypatch.setattr(native_client, "bilibili_publish_video", _fake_publish)

    # 2026-12-25 18:00 Beijing == 2026-12-25 10:00 UTC
    naive_bj = datetime(2026, 12, 25, 18, 0)
    expected_ts = int(datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc).timestamp())
    req = bili_cmd.BilibiliVideoUploadRequest(
        account_name="acc",
        video_file=Path("/tmp/v.mp4"),
        title="T",
        description="D",
        tid=160,
        tags=[],
        thumbnail_file=None,
        publish_date=naive_bj,
    )
    asyncio.run(bili_cmd.upload_bilibili_video(req))
    assert captured["publish_date"] == naive_bj
    assert native_client.resolve_bilibili_dtime(naive_bj) == expected_ts
    payload = native_client.build_submit_payload(
        upos_filename="upos_1",
        title="T",
        description="D",
        tid=160,
        publish_date=naive_bj,
    )
    assert payload["dtime"] == expected_ts
