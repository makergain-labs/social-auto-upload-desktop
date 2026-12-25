"""Unit tests for NativeApiAdapter and CompositeAdapter routing."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sadou.adapters.native_api import NativeApiAdapter
from sadou.adapters.router import CompositeAdapter
from sadou.adapters.sau_adapter import SauAdapter
from sadou.protocol import RunnerEvent, RunnerRequest


def test_native_api_can_handle_routing(tmp_path: Path) -> None:
    adapter = NativeApiAdapter()
    prof = tmp_path / "prof"
    prof.mkdir()

    # X always routes to NativeApiAdapter (except dry_run or login_account)
    assert adapter.can_handle(RunnerRequest(action="check_account", platform="x", profile_dir=str(prof)))
    assert adapter.can_handle(RunnerRequest(action="publish_video", platform="x", profile_dir=str(prof)))
    assert not adapter.can_handle(RunnerRequest(action="publish_video", platform="x", profile_dir=str(prof), dry_run=True))
    assert not adapter.can_handle(RunnerRequest(action="login_account", platform="x", profile_dir=str(prof)))

    # Bilibili routes to NativeApiAdapter for check_account and publish_video (never login_account or dry_run)
    assert adapter.can_handle(RunnerRequest(action="check_account", platform="bilibili", profile_dir=str(prof)))
    assert adapter.can_handle(RunnerRequest(action="publish_video", platform="bilibili", profile_dir=str(prof)))
    assert not adapter.can_handle(RunnerRequest(action="publish_video", platform="bilibili", profile_dir=str(prof), dry_run=True))
    assert not adapter.can_handle(RunnerRequest(action="login_account", platform="bilibili", profile_dir=str(prof)))

    # Browser-only platforms never route to NativeApiAdapter
    assert not adapter.can_handle(RunnerRequest(action="publish_video", platform="douyin", profile_dir=str(prof)))

    # YouTube routes only when API credentials exist
    assert not adapter.can_handle(RunnerRequest(action="publish_video", platform="youtube", profile_dir=str(prof)))
    (prof / "youtube_api_credentials.json").write_text(json.dumps({"refresh_token": "rt_123"}), encoding="utf-8")
    assert adapter.can_handle(RunnerRequest(action="publish_video", platform="youtube", profile_dir=str(prof)))
    assert adapter.can_handle(RunnerRequest(action="check_account", platform="youtube", profile_dir=str(prof)))

    # Threads check routes with token; publish requires media_base_url (else falls back to browser)
    (prof / "threads_api_credentials.json").write_text(json.dumps({"access_token": "tok"}), encoding="utf-8")
    assert adapter.can_handle(RunnerRequest(action="check_account", platform="threads", profile_dir=str(prof)))
    assert not adapter.can_handle(RunnerRequest(action="publish_video", platform="threads", profile_dir=str(prof)))
    (prof / "threads_api_credentials.json").write_text(
        json.dumps({"access_token": "tok", "media_base_url": "https://cdn.example.com"}),
        encoding="utf-8",
    )
    assert adapter.can_handle(RunnerRequest(action="publish_video", platform="threads", profile_dir=str(prof)))

    composite = CompositeAdapter(native_adapter=adapter, browser_adapter=SauAdapter())
    assert composite.select_adapter(
        RunnerRequest(action="publish_video", platform="x", profile_dir=str(prof))
    ) is adapter
    assert isinstance(
        composite.select_adapter(
            RunnerRequest(action="publish_video", platform="douyin", profile_dir=str(prof))
        ),
        SauAdapter,
    )


def test_native_api_x_publish_emits_commit_point_and_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prof = tmp_path / "xprof"
    prof.mkdir()
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"mp4")
    (prof / "x_credentials.json").write_text(
        json.dumps({"oauth2_access_token": "tok_abc"}), encoding="utf-8"
    )
    fake_x = SimpleNamespace(
        load_x_credentials=lambda _p: {"oauth2_access_token": "tok_abc"},
        resolve_x_auth=lambda _c: {"write_mode": "oauth2"},
        upload_video=lambda *_a, **_kw: "media_999",
        compose_tweet_text=lambda t, d, tags: f"{t} {d} {' '.join(tags)}".strip(),
        create_tweet=lambda *_a, **_kw: {"tweet_id": "tw_42", "url": "https://x.com/u/status/42"},
        refresh_oauth2_token=lambda *_a, **_kw: {"oauth2_access_token": "tok_new"},
    )
    monkeypatch.setattr("sadou.adapters.native_api.load_engine_module", lambda _name: fake_x)

    events: list[RunnerEvent] = []

    async def _collect(evt: RunnerEvent) -> None:
        events.append(evt)

    adapter = NativeApiAdapter()
    req = RunnerRequest(
        action="publish_video",
        platform="x",
        profile_dir=str(prof),
        video_path=str(video),
        title="Hello X",
        result_json_path=str(tmp_path / "res.json"),
    )
    result = asyncio.run(adapter.run(req, _collect))
    assert result.exit_code == 0
    assert result.saw_commit_point is True
    assert result.saw_receipt is True
    assert result.saw_error is False
    names = [e.event for e in events]
    assert "commit_point" in names
    assert "receipt" in names
    assert names.index("commit_point") < names.index("receipt")
    receipt = [e for e in events if e.event == "receipt"][-1]
    assert receipt.work_id == "tw_42"
    assert receipt.work_url == "https://x.com/u/status/42"


def test_native_api_error_classification_after_commit_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prof = tmp_path / "ytprof"
    prof.mkdir()
    video = tmp_path / "yt.mp4"
    video.write_bytes(b"mp4")
    (prof / "youtube_api_credentials.json").write_text(
        json.dumps({"refresh_token": "rt_123"}), encoding="utf-8"
    )

    def _boom(*_a, **_kw):
        raise RuntimeError("Connection timed out while uploading")

    fake_yt = SimpleNamespace(youtube_api_upload_video=_boom)
    monkeypatch.setattr("sadou.adapters.native_api.load_engine_module", lambda _name: fake_yt)

    events: list[RunnerEvent] = []

    async def _collect(evt: RunnerEvent) -> None:
        events.append(evt)

    result = asyncio.run(
        NativeApiAdapter().run(
            RunnerRequest(
                action="publish_video",
                platform="youtube",
                profile_dir=str(prof),
                video_path=str(video),
                title="Timeout test",
            ),
            _collect,
        )
    )
    assert result.exit_code == 1
    assert result.saw_commit_point is True
    assert result.saw_error is True
    err_evt = [e for e in events if e.event == "error"][-1]
    assert err_evt.code == "network"
