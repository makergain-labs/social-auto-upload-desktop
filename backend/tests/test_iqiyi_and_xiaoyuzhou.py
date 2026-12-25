"""Tests for iQIYI (video) and Xiaoyuzhou (audio) platform support."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.policies import (
    get_platform_policy,
    resolve_cover_bundle_for_platform,
    validate_publish_payload,
)
from sadou.protocol import RunnerRequest
from sadou.sau_runner import _run_dry_publish
from sadou.security import generate_token
from sadou.upstream_bridge import build_upstream_command


def _make_png(width: int, height: int) -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


def test_iqiyi_and_xiaoyuzhou_policies_and_cover_resolution(tmp_path: Path) -> None:
    iqiyi = get_platform_policy("iqiyi")
    assert iqiyi.label == "爱奇艺"
    assert iqiyi.supported_content_types == ("video",)
    assert iqiyi.description_max_chars == 500
    assert iqiyi.engine_supported is True

    xyz = get_platform_policy("xiaoyuzhou")
    assert xyz.label == "小宇宙"
    assert xyz.supported_content_types == ("audio",)
    assert xyz.required_covers == ("square_1_1",)
    assert xyz.schedule_min_lead_seconds == 4 * 3600
    assert xyz.engine_supported is True

    sq = tmp_path / "cover_square.png"
    sq.write_bytes(b"png")
    bundle = resolve_cover_bundle_for_platform("xiaoyuzhou", {"1:1": str(sq)})
    assert bundle["ready"] is True
    assert bundle["slot"] == "square_1_1"
    assert bundle["path"] == str(sq)

    res = validate_publish_payload(
        "xiaoyuzhou",
        content_type="audio",
        video_path="",
        title="测试播客单集",
        dry_run=True,
    )
    assert any("音频文件" in e for e in res["errors"])


def test_upstream_commands_for_iqiyi_and_xiaoyuzhou(tmp_path: Path) -> None:
    profile = tmp_path / "prof"
    profile.mkdir()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")
    audio = tmp_path / "ep01.mp3"
    audio.write_bytes(b"id3")
    cover = tmp_path / "cover.png"
    cover.write_bytes(b"png")

    cmd_iq, _ = build_upstream_command(
        RunnerRequest(
            action="publish_video",
            platform="iqiyi",
            account_id="acc_iq",
            profile_dir=str(profile),
            video_path=str(video),
            cover_path=str(cover),
            title="爱奇艺测试视频",
            description="简介内容",
            tags=["AI", "教程"],
            ai_declaration=True,
            save_draft=True,
        ),
        work_dir=tmp_path / "w1",
        sau_bin=["sau"],
    )
    assert cmd_iq[:4] == ["sau", "iqiyi", "upload-video", "--account"]
    assert "--ai-declaration" in cmd_iq
    assert "--prepare-only" in cmd_iq
    assert "--thumbnail" in cmd_iq

    cmd_xyz, _ = build_upstream_command(
        RunnerRequest(
            action="publish_audio",
            content_type="audio",
            platform="xiaoyuzhou",
            account_id="acc_xyz",
            profile_dir=str(profile),
            audio_path=str(audio),
            cover_path=str(cover),
            title="小宇宙测试单集",
            description="Shownotes",
            channel_name="我的播客",
            save_draft=True,
        ),
        work_dir=tmp_path / "w2",
        sau_bin=["sau"],
    )
    assert cmd_xyz[:4] == ["sau", "xiaoyuzhou", "upload-audio", "--account"]
    assert "--channel" in cmd_xyz and "我的播客" in cmd_xyz
    assert "--prepare-only" in cmd_xyz
    assert "--thumbnail" in cmd_xyz


def test_media_inspect_audio_and_square_cover_and_batch_creation(tmp_path: Path) -> None:
    audio = tmp_path / "podcast.mp3"
    audio.write_bytes(b"fake mp3 bytes")
    sq_img = tmp_path / "square.png"
    sq_img.write_bytes(_make_png(100, 100))

    settings = Settings(home_dir=tmp_path / "sadou", port=17923)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17923)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17923") as client:
        r_aud = client.post("/api/v1/media/inspect", headers=headers, json={"path": str(audio)})
        assert r_aud.status_code == 200
        assert r_aud.json()["kind"] == "audio"

        r_img = client.post("/api/v1/media/inspect", headers=headers, json={"path": str(sq_img)})
        assert r_img.status_code == 200
        assert r_img.json()["cover_ratio"] == "1:1"

        acc_res = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "xiaoyuzhou", "display_name": "测试播客号"},
        )
        assert acc_res.status_code == 201
        acc_id = acc_res.json()["id"]

        bat_res = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "EP01 测试",
                "content_type": "audio",
                "video_path": str(audio),
                "video_sha256": r_aud.json()["sha256"],
                "cover_map": {"1:1": str(sq_img), "square_1_1": str(sq_img)},
                "dry_run": True,
                "jobs": [{"account_id": acc_id, "payload": {"title": "EP01 测试", "description": "Shownotes"}}],
            },
        )
        assert bat_res.status_code == 201
        assert bat_res.json()["content_type"] == "audio"


def test_dry_run_audio_succeeds(tmp_path: Path) -> None:
    profile = tmp_path / "prof"
    profile.mkdir()
    audio = tmp_path / "ep.mp3"
    audio.write_bytes(b"mp3")
    req = RunnerRequest(
        action="publish_audio",
        content_type="audio",
        platform="xiaoyuzhou",
        account_id="acc_xyz",
        profile_dir=str(profile),
        audio_path=str(audio),
        title="DryRun 播客",
        dry_run=True,
    )
    assert _run_dry_publish(req) == 0
