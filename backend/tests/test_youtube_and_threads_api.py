"""Unit & integration tests for YouTube Data API v3 and Threads official API dual-mode support."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.protocol import RunnerRequest
from sadou.sau_runner import _run_check_account, _validate_official_api_credential
from sadou.service import _extract_identity_from_profile, _inspect_account_auth_modes
from sadou.upstream_bridge import VENDORED_SAU_DIR, build_upstream_command

os.environ.setdefault("SAU_UPSTREAM_DATA_DIR", tempfile.mkdtemp(prefix="sadou_test_engine_"))
if str(VENDORED_SAU_DIR) not in sys.path:
    sys.path.insert(0, str(VENDORED_SAU_DIR))

from sau_commands import threads as threads_cmd  # noqa: E402
from sau_commands import youtube as youtube_cmd  # noqa: E402
from uploader.meta_uploader.threads_uploader import api as threads_api  # noqa: E402
from uploader.youtube_uploader import api as yt_api  # noqa: E402


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.headers = headers or {}
        if json_data is not None:
            raw = json.dumps(json_data)
            self.text = raw
            self.content = raw.encode("utf-8")
        else:
            self.text = text
            self.content = text.encode("utf-8")

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> dict[str, Any]:
        if self._json_data is None:
            raise ValueError("no json")
        return self._json_data


# ---------------------------------------------------------------------------
# YouTube Data API v3 unit tests
# ---------------------------------------------------------------------------


def test_parse_google_client_secret_json_variants() -> None:
    installed = yt_api.parse_google_client_secret_json(
        json.dumps({"installed": {"client_id": "cid-inst", "client_secret": "sec-inst"}})
    )
    assert installed == {"client_id": "cid-inst", "client_secret": "sec-inst"}

    web = yt_api.parse_google_client_secret_json(
        {"web": {"client_id": "cid-web", "client_secret": "sec-web"}}
    )
    assert web == {"client_id": "cid-web", "client_secret": "sec-web"}

    flat = yt_api.parse_google_client_secret_json(
        {"client_id": "cid-flat", "client_secret": "sec-flat"}
    )
    assert flat == {"client_id": "cid-flat", "client_secret": "sec-flat"}

    with pytest.raises(ValueError):
        yt_api.parse_google_client_secret_json("")
    with pytest.raises(ValueError):
        yt_api.parse_google_client_secret_json("{invalid")
    with pytest.raises(ValueError):
        yt_api.parse_google_client_secret_json({"web": {"client_secret": "missing-id"}})


def test_build_youtube_oauth2_authorize_url() -> None:
    verifier, challenge = yt_api.generate_pkce_pair()
    assert len(verifier) > 20
    url = yt_api.build_youtube_oauth2_authorize_url(
        client_id="yt-client-123",
        redirect_uri="http://127.0.0.1:8788/callback",
        state="state-xyz",
        code_challenge=challenge,
    )
    parsed = urlsplit(url)
    qs = parse_qs(parsed.query)
    assert parsed.netloc == "accounts.google.com"
    assert qs["client_id"] == ["yt-client-123"]
    assert qs["access_type"] == ["offline"]
    assert qs["prompt"] == ["consent"]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["code_challenge"] == [challenge]
    assert qs["state"] == ["state-xyz"]


def test_youtube_api_check_auth_auto_refreshes_on_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    creds_path = tmp_path / "youtube_api_credentials.json"
    yt_api.save_youtube_credentials(
        creds_path,
        {
            "client_id": "cid",
            "client_secret": "csec",
            "access_token": "expired-token",
            "refresh_token": "valid-refresh",
        },
    )

    calls: list[tuple[str, str]] = []

    def fake_request(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        calls.append((method, url))
        auth = kwargs.get("headers", {}).get("Authorization")
        if auth == "Bearer expired-token":
            return _FakeResponse(401, {"error": {"message": "Invalid Credentials"}})
        assert auth == "Bearer fresh-token"
        return _FakeResponse(
            200,
            {
                "items": [
                    {
                        "id": "UC1234567890",
                        "snippet": {
                            "title": "Test Channel",
                            "customUrl": "@testchan",
                            "thumbnails": {"high": {"url": "https://img.example.com/a.jpg"}},
                        },
                    }
                ]
            },
        )

    def fake_post(url: str, **kwargs: Any) -> _FakeResponse:
        assert url == yt_api.YOUTUBE_OAUTH2_TOKEN_URL
        return _FakeResponse(200, {"access_token": "fresh-token", "expires_in": 3600})

    monkeypatch.setattr(yt_api.requests, "request", fake_request)
    monkeypatch.setattr(yt_api.requests, "post", fake_post)

    info = yt_api.youtube_api_check_auth(creds_path)
    assert info["ok"] is True
    assert info["channel_id"] == "UC1234567890"
    assert info["channel_title"] == "Test Channel"
    assert info["avatar_url"] == "https://img.example.com/a.jpg"
    assert len(calls) == 2

    saved = yt_api.load_youtube_credentials(creds_path)
    assert saved["access_token"] == "fresh-token"
    assert saved["channel_id"] == "UC1234567890"


def test_youtube_api_upload_resumable_schedule_and_nonfatal_thumb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    creds_path = tmp_path / "youtube_api_credentials.json"
    yt_api.save_youtube_credentials(creds_path, {"access_token": "tok-1"})
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"0" * (300 * 1024))  # > 256 KiB chunk minimum
    thumb = tmp_path / "cover.jpg"
    thumb.write_bytes(b"\xff\xd8\xff\xe0fakejpg")
    result_file = tmp_path / "result.json"

    captured_init_body: dict[str, Any] = {}
    put_ranges: list[str] = []

    def fake_request(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if url == yt_api.YOUTUBE_CHANNELS_URL:
            return _FakeResponse(
                200,
                {"items": [{"id": "UC_TEST", "snippet": {"title": "My YT"}}]},
            )
        if url == yt_api.YOUTUBE_VIDEO_UPLOAD_URL:
            captured_init_body.update(kwargs["json"])
            return _FakeResponse(
                200,
                {},
                headers={"Location": "https://upload.example.com/session-1"},
            )
        if url == yt_api.YOUTUBE_THUMBNAIL_SET_URL:
            return _FakeResponse(403, {"error": {"message": "Phone verification required"}})
        raise AssertionError(f"Unexpected request: {method} {url}")

    def fake_put(url: str, **kwargs: Any) -> _FakeResponse:
        assert url == "https://upload.example.com/session-1"
        cr = kwargs["headers"]["Content-Range"]
        put_ranges.append(cr)
        if len(put_ranges) == 1:
            return _FakeResponse(308, {})
        return _FakeResponse(200, {"id": "vid_abc123"})

    monkeypatch.setattr(yt_api.requests, "request", fake_request)
    monkeypatch.setattr(yt_api.requests, "put", fake_put)

    res = yt_api.youtube_api_upload_video(
        creds_path,
        video_file=video,
        title="Hello YouTube",
        description="Desc here",
        tags=["#tag1", "tag2"],
        thumbnail_file=thumb,
        visibility="public",
        schedule=datetime(2026, 12, 30, 18, 0),  # naive Beijing time -> 10:00Z
        result_file=result_file,
        chunk_bytes=256 * 1024,
    )

    assert len(put_ranges) == 2
    assert captured_init_body["status"]["privacyStatus"] == "private"
    assert captured_init_body["status"]["publishAt"] == "2026-12-30T10:00:00Z"
    assert captured_init_body["snippet"]["tags"] == ["tag1", "tag2"]
    assert res["work_id"] == "vid_abc123"
    assert res["work_url"] == "https://www.youtube.com/watch?v=vid_abc123"
    assert "thumbnail_warning" in res
    assert json.loads(result_file.read_text(encoding="utf-8"))["work_id"] == "vid_abc123"


def test_youtube_api_stop_before_commit_never_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    creds_path = tmp_path / "youtube_api_credentials.json"
    yt_api.save_youtube_credentials(creds_path, {"access_token": "tok-1"})
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"video")
    preflight_dir = tmp_path / "preflight"

    def fake_request(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        if url == yt_api.YOUTUBE_CHANNELS_URL:
            return _FakeResponse(200, {"items": [{"id": "UC_TEST", "snippet": {"title": "My YT"}}]})
        raise AssertionError(f"Should NOT call upload endpoint in stop-before-commit: {url}")

    monkeypatch.setattr(yt_api.requests, "request", fake_request)

    res = yt_api.youtube_api_upload_video(
        creds_path,
        video_file=video,
        title="Dry Check",
        stop_before_commit=True,
        preflight_dir=preflight_dir,
    )
    assert res["status"] == "preflight_ready"
    assert res["clicked_publish"] is False
    assert (preflight_dir / "youtube_api_preflight.json").is_file()


def test_youtube_cli_dual_mode_routing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_file = tmp_path / "storage_state.json"
    state_file.write_text('{"cookies": [{"name": "SID", "value": "1"}]}', encoding="utf-8")
    api_creds = tmp_path / "youtube_api_credentials.json"
    video = tmp_path / "v.mp4"
    video.write_bytes(b"abc")

    monkeypatch.setenv("SAU_STORAGE_STATE", str(state_file))
    monkeypatch.delenv("SAU_YOUTUBE_API_CREDENTIALS", raising=False)

    called: list[str] = []
    browser_publish_dates: list[Any] = []

    def fake_api_upload(*args: Any, **kwargs: Any) -> dict[str, Any]:
        called.append("api")
        return {"platform": "youtube", "mode": "api", "status": "success"}

    class _FakeBrowserUploader:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            browser_publish_dates.append(kwargs.get("publish_date", 0))

        async def main(self) -> None:
            called.append("browser")

    async def fake_setup(*args: Any, **kwargs: Any) -> bool:
        return True

    monkeypatch.setattr(youtube_cmd, "youtube_api_upload_video", fake_api_upload)
    monkeypatch.setattr(youtube_cmd, "YouTubeVideo", _FakeBrowserUploader)
    monkeypatch.setattr(youtube_cmd, "youtube_setup", fake_setup)

    # 1. No API creds -> auto uses browser
    req = youtube_cmd.YouTubeVideoUploadRequest(
        account_name="acc", video_file=video, title="T", description="", tags=[], mode="auto"
    )
    asyncio.run(youtube_cmd.upload_youtube_video(req))
    assert called == ["browser"]

    # 2. With API creds -> auto prefers API
    yt_api.save_youtube_credentials(api_creds, {"access_token": "tok"})
    called.clear()
    asyncio.run(youtube_cmd.upload_youtube_video(req))
    assert called == ["api"]

    # 3. With API creds -> --mode browser forces browser and forwards schedule
    called.clear()
    browser_publish_dates.clear()
    sched_dt = datetime(2030, 5, 1, 14, 30)
    req.mode = "browser"
    req.schedule = sched_dt
    asyncio.run(youtube_cmd.upload_youtube_video(req))
    assert called == ["browser"]
    assert browser_publish_dates == [sched_dt]


def test_native_api_youtube_schedule_guard_and_forwarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace
    from sadou.adapters.native_api import NativeApiAdapter
    from sadou.protocol import RunnerEvent

    prof = tmp_path / "ytprof"
    prof.mkdir()
    video = tmp_path / "yt.mp4"
    video.write_bytes(b"mp4")
    (prof / "youtube_api_credentials.json").write_text(
        json.dumps({"refresh_token": "rt_123"}), encoding="utf-8"
    )

    seen_schedules: list[Any] = []

    def _fake_upload(*_a: Any, **kwargs: Any) -> dict[str, Any]:
        seen_schedules.append(kwargs.get("schedule"))
        return {"video_id": "vid_99", "url": "https://www.youtube.com/watch?v=vid_99"}

    monkeypatch.setattr(
        "sadou.adapters.native_api.load_engine_module",
        lambda _name: SimpleNamespace(youtube_api_upload_video=_fake_upload),
    )

    adapter = NativeApiAdapter()

    # 1) platform scheduled without scheduled_at fails BEFORE commit_point
    events_err: list[RunnerEvent] = []

    async def _run_missing() -> Any:
        return await adapter.run(
            RunnerRequest(
                action="publish_video",
                platform="youtube",
                profile_dir=str(prof),
                video_path=str(video),
                title="Missing Sched",
                publish_mode="scheduled",
                schedule_strategy="platform",
                scheduled_at=None,
            ),
            lambda e: _append_async(events_err, e),
        )

    async def _append_async(lst: list[RunnerEvent], evt: RunnerEvent) -> None:
        lst.append(evt)

    res_err = asyncio.run(_run_missing())
    assert res_err.exit_code == 1
    assert res_err.saw_commit_point is False
    assert seen_schedules == []
    assert any(e.event == "error" and "scheduled_at" in (e.message or "") for e in events_err)

    # 2) platform scheduled WITH scheduled_at forwards schedule and emits scheduled receipt
    events_ok: list[RunnerEvent] = []
    res_ok = asyncio.run(
        adapter.run(
            RunnerRequest(
                action="publish_video",
                platform="youtube",
                profile_dir=str(prof),
                video_path=str(video),
                title="Scheduled YT",
                publish_mode="scheduled",
                schedule_strategy="platform",
                scheduled_at="2030-05-01T10:00:00+00:00",
            ),
            lambda e: _append_async(events_ok, e),
        )
    )
    assert res_ok.exit_code == 0
    assert res_ok.saw_commit_point is True
    assert res_ok.saw_receipt is True
    assert seen_schedules == ["2030-05-01T10:00:00+00:00"]
    assert any(e.event == "receipt" and "定时" in (e.message or "") for e in events_ok)

    # 3) automatic mode sends schedule=None
    seen_schedules.clear()
    events_auto: list[RunnerEvent] = []
    res_auto = asyncio.run(
        adapter.run(
            RunnerRequest(
                action="publish_video",
                platform="youtube",
                profile_dir=str(prof),
                video_path=str(video),
                title="Auto YT",
                publish_mode="automatic",
                schedule_strategy="platform",
                scheduled_at="2030-05-01T10:00:00+00:00",
            ),
            lambda e: _append_async(events_auto, e),
        )
    )
    assert res_auto.exit_code == 0
    assert seen_schedules == [None]


# ---------------------------------------------------------------------------
# Threads official API unit tests
# ---------------------------------------------------------------------------


def test_threads_oauth_and_refresh_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    auth_url = threads_api.build_threads_oauth_authorize_url(
        app_id="12345",
        redirect_uri="https://example.com/callback",
        state="st1",
    )
    qs = parse_qs(urlsplit(auth_url).query)
    assert qs["client_id"] == ["12345"]
    assert "threads_content_publish" in qs["scope"][0]

    def fake_post(url: str, **kwargs: Any) -> _FakeResponse:
        assert url == threads_api.THREADS_OAUTH_TOKEN_URL
        return _FakeResponse(200, {"access_token": "short-tok"})

    def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
        if url == threads_api.THREADS_LONG_LIVED_TOKEN_URL:
            return _FakeResponse(200, {"access_token": "long-tok", "expires_in": 5184000})
        if url == threads_api.THREADS_REFRESH_TOKEN_URL:
            return _FakeResponse(200, {"access_token": "refreshed-tok", "expires_in": 5184000})
        if url == f"{threads_api.THREADS_API_BASE}/me":
            return _FakeResponse(
                200,
                {
                    "id": "th_999",
                    "username": "ming_threads",
                    "name": "Ming",
                    "threads_profile_picture_url": "https://img.example.com/th.png",
                },
            )
        raise AssertionError(f"Unexpected GET: {url}")

    monkeypatch.setattr(threads_api.requests, "post", fake_post)
    monkeypatch.setattr(threads_api.requests, "get", fake_get)

    short = threads_api.exchange_threads_oauth_code(
        app_id="123", app_secret="sec", code="abc#_", redirect_uri="https://example.com/cb"
    )
    assert short["access_token"] == "short-tok"

    long_res = threads_api.exchange_threads_long_lived_token(
        app_secret="sec", short_lived_token="short-tok"
    )
    assert long_res["access_token"] == "long-tok"

    creds_path = tmp_path / "threads_api_credentials.json"
    threads_api.save_threads_credentials(creds_path, {"access_token": "long-tok"})
    refreshed = threads_api.refresh_threads_long_lived_token(creds_path, {"access_token": "long-tok"})
    assert refreshed["access_token"] == "refreshed-tok"

    me = threads_api.threads_api_check_auth(creds_path)
    assert me["username"] == "ming_threads"
    assert me["user_id"] == "th_999"


def test_threads_resolve_public_media_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SAU_THREADS_MEDIA_URL", raising=False)
    assert threads_api.resolve_public_media_url("/tmp/my video.mp4", {}) is None
    assert (
        threads_api.resolve_public_media_url(
            "/tmp/my video.mp4", {"media_base_url": "https://cdn.example.com/uploads/"}
        )
        == "https://cdn.example.com/uploads/my%20video.mp4"
    )
    assert (
        threads_api.resolve_public_media_url("https://direct.example.com/a.jpg", {})
        == "https://direct.example.com/a.jpg"
    )
    monkeypatch.setenv("SAU_THREADS_MEDIA_URL", "https://override.example.com/v.mp4")
    assert (
        threads_api.resolve_public_media_url("/tmp/local.mp4", {})
        == "https://override.example.com/v.mp4"
    )


@pytest.mark.parametrize(
    "kwargs,expected_type",
    [
        ({}, "TEXT"),
        ({"image_urls": ["https://cdn.example.com/1.jpg"]}, "IMAGE"),
        ({"video_url": "https://cdn.example.com/1.mp4"}, "VIDEO"),
        (
            {"image_urls": ["https://cdn.example.com/1.jpg", "https://cdn.example.com/2.jpg"]},
            "CAROUSEL",
        ),
    ],
)
def test_threads_api_publish_all_media_types(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, Any],
    expected_type: str,
) -> None:
    creds_path = tmp_path / "threads_api_credentials.json"
    threads_api.save_threads_credentials(creds_path, {"access_token": "th-tok"})
    result_file = tmp_path / f"res_{expected_type}.json"
    container_seq = iter(["c1", "c2", "c3", "c4"])
    poll_count = 0

    def fake_get(url: str, **req_kwargs: Any) -> _FakeResponse:
        nonlocal poll_count
        if url.endswith("/me"):
            return _FakeResponse(200, {"id": "u1", "username": "demo"})
        if url.endswith("/post_123"):
            return _FakeResponse(200, {"id": "post_123", "permalink": "https://www.threads.com/@demo/post/post_123"})
        poll_count += 1
        status = "IN_PROGRESS" if (expected_type == "VIDEO" and poll_count == 1) else "FINISHED"
        return _FakeResponse(200, {"status": status})

    def fake_post(url: str, **req_kwargs: Any) -> _FakeResponse:
        if url.endswith("/threads"):
            return _FakeResponse(200, {"id": next(container_seq)})
        if url.endswith("/threads_publish"):
            return _FakeResponse(200, {"id": "post_123"})
        raise AssertionError(f"Unexpected POST: {url}")

    monkeypatch.setattr(threads_api.requests, "get", fake_get)
    monkeypatch.setattr(threads_api.requests, "post", fake_post)

    res = threads_api.threads_api_publish(
        creds_path,
        title="Title",
        description="Body",
        tags=["ai"],
        poll_interval=0.0,
        result_file=result_file,
        **kwargs,
    )
    assert res["media_type"] == expected_type
    assert res["work_id"] == "post_123"
    assert res["work_url"] == "https://www.threads.com/@demo/post/post_123"
    assert json.loads(result_file.read_text(encoding="utf-8"))["work_id"] == "post_123"


def test_threads_api_stop_before_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    creds_path = tmp_path / "threads_api_credentials.json"
    threads_api.save_threads_credentials(creds_path, {"access_token": "th-tok"})
    preflight_dir = tmp_path / "pf"

    def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
        assert url.endswith("/me")
        return _FakeResponse(200, {"id": "u1", "username": "demo"})

    def fake_post(url: str, **kwargs: Any) -> _FakeResponse:
        raise AssertionError(f"Should NOT POST in stop-before-commit: {url}")

    monkeypatch.setattr(threads_api.requests, "get", fake_get)
    monkeypatch.setattr(threads_api.requests, "post", fake_post)

    res = threads_api.threads_api_publish(
        creds_path,
        title="PF",
        video_url="https://cdn.example.com/v.mp4",
        stop_before_commit=True,
        preflight_dir=preflight_dir,
    )
    assert res["status"] == "preflight_ready"
    assert res["clicked_publish"] is False
    assert (preflight_dir / "threads_api_preflight.json").is_file()


def test_threads_cli_local_media_fallback_and_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_file = tmp_path / "storage_state.json"
    api_creds = tmp_path / "threads_api_credentials.json"
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"mp4")
    threads_api.save_threads_credentials(api_creds, {"access_token": "th-tok"})

    monkeypatch.setenv("SAU_STORAGE_STATE", str(state_file))
    monkeypatch.delenv("SAU_THREADS_API_CREDENTIALS", raising=False)
    monkeypatch.delenv("SAU_THREADS_MEDIA_URL", raising=False)

    called: list[str] = []

    class _FakeBrowserThreads:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def upload(self) -> dict[str, Any]:
            called.append("browser")
            return {"status": "success", "mode": "browser"}

    monkeypatch.setattr(threads_cmd, "ThreadsUploader", _FakeBrowserThreads)

    args = Namespace(
        action="upload-video",
        account="acc",
        file=video,
        title="T",
        desc="D",
        tags="",
        proxy=None,
        headless=True,
        mode="auto",
        result=None,
        stop_before_commit=False,
        preflight_dir=None,
    )

    # No browser session -> clear error explaining media_base_url or backup browser login
    with pytest.raises(RuntimeError, match="media_base_url"):
        asyncio.run(threads_cmd.run(args))

    # With browser session -> auto falls back to browser
    state_file.write_text('{"cookies": [{"name": "sessionid", "value": "1"}]}', encoding="utf-8")
    rc = asyncio.run(threads_cmd.run(args))
    assert rc == 0
    assert called == ["browser"]


# ---------------------------------------------------------------------------
# Backend bridge, identity, sau_runner & FastAPI integration tests
# ---------------------------------------------------------------------------


def test_upstream_bridge_env_and_youtube_flags(tmp_path: Path) -> None:
    yt_profile = tmp_path / "yt_profile"
    yt_profile.mkdir()
    yt_creds = yt_profile / "youtube_api_credentials.json"
    yt_creds.write_text(json.dumps({"access_token": "tok"}), encoding="utf-8")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"v")

    req = RunnerRequest(
        action="publish_video",
        job_id="job_1",
        account_id="acc_yt",
        platform="youtube",
        profile_dir=str(yt_profile),
        chrome_executable=None,
        video_path=str(video),
        title="Hello",
        proxy_url="http://127.0.0.1:7890",
    )
    cmd, env = build_upstream_command(req, work_dir=tmp_path / "work", sau_bin=["python", "sau_cli.py"])
    assert env["SAU_YOUTUBE_API_CREDENTIALS"] == str(yt_creds.resolve())
    assert "--proxy" in cmd
    assert "--result" in cmd

    th_profile = tmp_path / "th_profile"
    th_profile.mkdir()
    th_creds = th_profile / "threads_api_credentials.json"
    th_creds.write_text(json.dumps({"access_token": "tok"}), encoding="utf-8")
    req_th = RunnerRequest(
        action="check_account",
        job_id="chk_th",
        account_id="acc_th",
        platform="threads",
        profile_dir=str(th_profile),
        chrome_executable=None,
    )
    _cmd_th, env_th = build_upstream_command(req_th, work_dir=tmp_path / "work2", sau_bin=["python", "sau_cli.py"])
    assert env_th["SAU_THREADS_API_CREDENTIALS"] == str(th_creds.resolve())


def test_identity_auth_modes_and_runner_api_only_check(tmp_path: Path) -> None:
    yt_profile = tmp_path / "yt"
    yt_profile.mkdir()
    yt_api.save_youtube_credentials(
        yt_profile / "youtube_api_credentials.json",
        {
            "access_token": "tok",
            "channel_id": "UC_MODE",
            "channel_title": "Chan Mode",
            "avatar_url": "https://img.example.com/yt.png",
        },
    )
    assert _inspect_account_auth_modes("youtube", str(yt_profile)) == (True, False, "api")
    assert _extract_identity_from_profile("youtube", yt_profile) == {
        "platform_uid": "yt_channel:UC_MODE",
        "platform_nickname": "Chan Mode",
        "platform_avatar_url": "https://img.example.com/yt.png",
    }

    (yt_profile / "storage_state.json").write_text('{"cookies": []}', encoding="utf-8")
    assert _inspect_account_auth_modes("youtube", str(yt_profile)) == (True, True, "both")

    th_profile = tmp_path / "th"
    th_profile.mkdir()
    threads_api.save_threads_credentials(
        th_profile / "threads_api_credentials.json",
        {"access_token": "tok", "user_id": "555", "username": "th_user"},
    )
    ok, api_path = _validate_official_api_credential("threads", th_profile)
    assert ok is True
    assert api_path == th_profile / "threads_api_credentials.json"

    # Local-only check_account succeeds without storage_state.json when API creds exist
    req = RunnerRequest(
        action="check_account",
        job_id="chk_1",
        account_id="acc_th",
        platform="threads",
        profile_dir=str(th_profile),
        chrome_executable=None,
        verify_online=False,
    )
    assert _run_check_account(req) == 0


def test_fastapi_youtube_and_threads_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(home_dir=tmp_path / "home")
    token = "test-secret-token"
    app = create_app(settings=settings, token=token, bound_port=17865, enable_scheduler=False)
    headers = {"Authorization": f"Bearer {token}"}

    monkeypatch.setattr(
        yt_api,
        "youtube_api_check_auth",
        lambda creds_path, proxy=None, timeout=20: (
            yt_api.save_youtube_credentials(
                creds_path,
                {
                    **yt_api.load_youtube_credentials(creds_path),
                    "channel_id": "UC_API_1",
                    "channel_title": "API Channel",
                    "avatar_url": "https://img.example.com/c.png",
                },
            ),
            {
                "ok": True,
                "channel_id": "UC_API_1",
                "channel_title": "API Channel",
                "avatar_url": "https://img.example.com/c.png",
            },
        )[1],
    )
    monkeypatch.setattr(
        yt_api,
        "run_youtube_oauth2_pkce_login",
        lambda creds_path, **kwargs: (
            yt_api.save_youtube_credentials(
                creds_path,
                {
                    "client_id": kwargs["client_id"],
                    "client_secret": kwargs["client_secret"],
                    "access_token": "yt-o2-tok",
                    "refresh_token": "yt-o2-ref",
                    "channel_id": "UC_API_1",
                    "channel_title": "API Channel",
                },
            ),
            {"ok": True, "channel_id": "UC_API_1", "channel_title": "API Channel"},
        )[1],
    )
    monkeypatch.setattr(
        threads_api,
        "exchange_threads_oauth_code",
        lambda **kwargs: {"access_token": "short-tok"},
    )
    monkeypatch.setattr(
        threads_api,
        "exchange_threads_long_lived_token",
        lambda **kwargs: {"access_token": "long-60d-tok", "expires_in": 5184000},
    )
    monkeypatch.setattr(
        threads_api,
        "threads_api_check_auth",
        lambda creds_path, proxy=None, timeout=20: (
            threads_api.save_threads_credentials(
                creds_path,
                {
                    **threads_api.load_threads_credentials(creds_path),
                    "user_id": "th_u1",
                    "username": "ming_th",
                },
            ),
            {"ok": True, "user_id": "th_u1", "username": "ming_th"},
        )[1],
    )

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        # --- YouTube ---
        yt_acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "youtube", "display_name": "YT Main"},
        ).json()
        yt_id = yt_acc["id"]
        # Seed a backup browser storage_state.json to verify dual-mode delete preserves health_status="ok"
        (Path(yt_acc["profile_dir"]) / "storage_state.json").write_text('{"cookies": []}', encoding="utf-8")

        r = client.put(
            f"/api/v1/accounts/{yt_id}/youtube-credentials",
            headers=headers,
            json={
                "client_secret_json": json.dumps(
                    {"installed": {"client_id": "cid-1", "client_secret": "csec-1"}}
                ),
                "access_token": "tok-1",
                "verify_now": True,
            },
        )
        assert r.status_code == 200
        body = r.json()
        assert body["configured"] is True
        assert body["verified"] is True
        assert body["channel_id"] == "UC_API_1"
        assert body["browser_configured"] is True

        r_auth = client.post(
            f"/api/v1/accounts/{yt_id}/youtube-oauth2/authorize",
            headers=headers,
            json={"client_id": "cid-1", "client_secret": "csec-1"},
        )
        assert r_auth.status_code == 200
        assert r_auth.json()["verified"] is True
        assert r_auth.json()["has_refresh_token"] is True

        accs = client.get("/api/v1/accounts", headers=headers).json()
        acc_after = next(a for a in accs if a["id"] == yt_id)
        assert acc_after["auth_mode"] == "both"
        assert acc_after["api_configured"] is True
        assert acc_after["browser_configured"] is True

        r_del = client.delete(f"/api/v1/accounts/{yt_id}/youtube-credentials", headers=headers)
        assert r_del.status_code == 200
        assert r_del.json()["configured"] is False
        assert r_del.json()["browser_configured"] is True
        assert r_del.json()["health_status"] == "ok"

        # --- Threads ---
        th_acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "threads", "display_name": "Threads Main"},
        ).json()
        th_id = th_acc["id"]

        r_th = client.put(
            f"/api/v1/accounts/{th_id}/threads-credentials",
            headers=headers,
            json={
                "access_token": "th-long-tok",
                "media_base_url": "https://cdn.example.com/media/",
                "verify_now": True,
            },
        )
        assert r_th.status_code == 200
        th_body = r_th.json()
        assert th_body["configured"] is True
        assert th_body["verified"] is True
        assert th_body["username"] == "ming_th"
        assert th_body["media_base_url"] == "https://cdn.example.com/media"

        r_ex = client.post(
            f"/api/v1/accounts/{th_id}/threads-oauth/exchange",
            headers=headers,
            json={
                "app_id": "app1",
                "app_secret": "sec1",
                "code": "code123",
                "redirect_uri": "https://example.com/cb",
            },
        )
        assert r_ex.status_code == 200
        assert r_ex.json()["verified"] is True
        assert r_ex.json()["expires_at"] is not None

        r_th_del = client.delete(f"/api/v1/accounts/{th_id}/threads-credentials", headers=headers)
        assert r_th_del.status_code == 200
        assert r_th_del.json()["configured"] is False
        assert r_th_del.json()["health_status"] == "unknown"
