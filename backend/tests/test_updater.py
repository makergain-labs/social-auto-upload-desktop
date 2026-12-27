"""Tests for CodexBar-inspired auto-update, channels, Ed25519 verify, and safety gate."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.db import Database
from sadou.events import EventBus
from sadou.service import ControlPlaneService
from sadou.state_machine import JobStatus
from sadou.updater import (
    DEFAULT_UPDATE_PUBLIC_KEY,
    BuildInfo,
    UpdateBusyError,
    UpdateManager,
    canonical_signature_payload,
    compare_versions,
    generate_ed25519_keypair,
    is_prerelease,
    select_release_for_channel,
    sign_ed25519,
    verify_ed25519_signature,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_manifest_tool():
    spec = importlib.util.spec_from_file_location(
        "generate_release_manifest",
        REPO_ROOT / "packaging" / "generate_release_manifest.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_service(tmp_path: Path) -> ControlPlaneService:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    return ControlPlaneService(db, tmp_path / "profiles")


def test_semver_ordering_and_prerelease() -> None:
    ordered = [
        "0.1.0",
        "0.2.0-alpha.1",
        "0.2.0-beta.1",
        "0.2.0-beta.2",
        "0.2.0-beta.10",
        "0.2.0-rc.1",
        "0.2.0",
        "v0.2.1-beta.1",
        "0.2.1",
        "2026.12.20.42",
    ]
    for i in range(len(ordered) - 1):
        assert compare_versions(ordered[i], ordered[i + 1]) == -1, (
            f"Expected {ordered[i]} < {ordered[i + 1]}"
        )
        assert compare_versions(ordered[i + 1], ordered[i]) == 1
    assert compare_versions("v0.2.0", "0.2.0") == 0
    assert is_prerelease("0.2.0-beta.1") is True
    assert is_prerelease("v0.2.0-rc.1") is True
    assert is_prerelease("0.2.0") is False
    assert is_prerelease("2026.12.20.42") is False


def test_ed25519_rfc8032_vector_1_and_roundtrip() -> None:
    # RFC 8032 Section 7.1 TEST 1 (empty message)
    pub_hex = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    sig_hex = (
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )
    pub_b64 = base64.b64encode(bytes.fromhex(pub_hex)).decode("ascii")
    sig_b64 = base64.b64encode(bytes.fromhex(sig_hex)).decode("ascii")
    assert verify_ed25519_signature(pub_b64, b"", sig_b64) is True
    assert verify_ed25519_signature(pub_b64, b"x", sig_b64) is False

    # Sign/verify roundtrip & tamper rejection
    priv_b64, generated_pub_b64 = generate_ed25519_keypair()
    payload = canonical_signature_payload("v0.2.0", "Sadou-mac-0.2.0.pkg", "a" * 64)
    sig = sign_ed25519(priv_b64, payload)
    assert verify_ed25519_signature(generated_pub_b64, payload, sig) is True
    assert verify_ed25519_signature(generated_pub_b64, payload + b"!", sig) is False
    tampered_sig = base64.b64encode(bytes([base64.b64decode(sig)[0] ^ 1]) + base64.b64decode(sig)[1:]).decode("ascii")
    assert verify_ed25519_signature(generated_pub_b64, payload, tampered_sig) is False

    # Embedded default public key is configured and valid 32-byte Ed25519 key
    assert DEFAULT_UPDATE_PUBLIC_KEY != ""
    assert len(base64.b64decode(DEFAULT_UPDATE_PUBLIC_KEY, validate=True)) == 32


def test_select_release_for_channel_stable_vs_beta() -> None:
    releases = [
        {"tag_name": "v0.1.0", "draft": False, "prerelease": False},
        {"tag_name": "v0.2.0-beta.2", "draft": False, "prerelease": True},
        {"tag_name": "v0.2.0-beta.10", "draft": False, "prerelease": True},
        {"tag_name": "v0.3.0-beta.1", "draft": True, "prerelease": True},
    ]
    stable = select_release_for_channel(releases, "stable")
    assert stable is not None and stable["tag_name"] == "v0.1.0"
    beta = select_release_for_channel(releases, "beta")
    assert beta is not None and beta["tag_name"] == "v0.2.0-beta.10"

    # Once v0.2.0 stable ships, beta users also upgrade to it
    releases_with_stable = releases + [{"tag_name": "v0.2.0", "draft": False, "prerelease": False}]
    assert select_release_for_channel(releases_with_stable, "stable")["tag_name"] == "v0.2.0"
    assert select_release_for_channel(releases_with_stable, "beta")["tag_name"] == "v0.2.0"


def test_update_manager_full_lifecycle_and_safety_gate(tmp_path: Path) -> None:
    service = _make_service(tmp_path)
    bus = EventBus()
    priv_b64, pub_b64 = generate_ed25519_keypair()

    payload_bytes = b"fake-signed-installer-binary-v0.2.0"
    payload_sha = hashlib.sha256(payload_bytes).hexdigest()
    filename = "Sadou-mac-0.2.0.pkg"
    signature = sign_ed25519(priv_b64, canonical_signature_payload("0.2.0", filename, payload_sha))

    manifest_json = {
        "schema_version": 1,
        "version": "0.2.0",
        "channel": "stable",
        "is_prerelease": False,
        "build_number": 42,
        "built_at": "2026-12-20T00:00:00Z",
        "notes": "### 更新内容\n- 新增自动更新",
        "platforms": {
            "macos-universal": {
                "filename": filename,
                "url": "https://example.invalid/Sadou-mac-0.2.0.pkg",
                "size_bytes": len(payload_bytes),
                "sha256": payload_sha,
                "ed25519_signature": signature,
            }
        },
    }
    releases_list = [
        {
            "tag_name": "v0.2.0",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-12-20T00:05:00Z",
            "html_url": "https://github.com/makergain-labs/social-auto-upload-desktop/releases/tag/v0.2.0",
            "body": "notes",
            "assets": [
                {
                    "name": "release-manifest.json",
                    "browser_download_url": "https://example.invalid/release-manifest.json",
                }
            ],
        },
        {
            "tag_name": "v0.3.0-beta.1",
            "draft": False,
            "prerelease": True,
            "published_at": "2026-12-20T01:00:00Z",
            "html_url": "https://github.com/makergain-labs/social-auto-upload-desktop/releases/tag/v0.3.0-beta.1",
            "body": "beta notes",
            "assets": [
                {
                    "name": filename.replace("0.2.0", "0.3.0-beta.1"),
                    "browser_download_url": "https://example.invalid/beta.pkg",
                    "size": 123,
                }
            ],
        },
    ]

    installed_calls: list[Path] = []
    tamper_mode = {"bad_bytes": False}

    def fake_fetch_json(url: str) -> Any:
        if "releases?per_page=20" in url:
            return releases_list
        if url.endswith("release-manifest.json"):
            return manifest_json
        raise AssertionError(f"Unexpected URL: {url}")

    def fake_download(_url: str, tmp_dest: Path, cb) -> tuple[int, str]:
        data = payload_bytes + (b"TAMPER" if tamper_mode["bad_bytes"] else b"")
        tmp_dest.write_bytes(data)
        cb(len(data), len(data))
        return len(data), hashlib.sha256(data).hexdigest()

    def fake_launch(path: Path, _candidate: dict[str, Any]) -> dict[str, Any]:
        installed_calls.append(path)
        return {"launched": True, "mode": "test", "should_quit_app": False}

    build_info = BuildInfo(
        version="0.1.0",
        build_number=10,
        built_at="2026-12-19T00:00:00Z",
        channel_hint="stable",
        platform="macos",
        arch="arm64",
        is_dev_build=False,
    )
    mgr = UpdateManager(
        service=service,
        event_bus=bus,
        updates_dir=tmp_path / "updates",
        build_info=build_info,
        public_key_b64=pub_b64,
        fetch_json=fake_fetch_json,
        download_file=fake_download,
        launch_installer=fake_launch,
        app_bundle_detector=lambda: None,
    )

    async def scenario() -> None:
        # 1. Stable check picks 0.2.0 (ignores 0.3.0-beta.1)
        state = await mgr.check_for_updates(manual=True)
        assert state["status"] == "available"
        assert state["available_update"]["version"] == "0.2.0"

        # 2. Tampered download is rejected
        tamper_mode["bad_bytes"] = True
        bad_state = await mgr.download_update()
        assert bad_state["status"] == "error"
        assert "SHA-256" in (bad_state["last_error"] or "")

        # 3. Clean download verifies SHA-256 + Ed25519
        tamper_mode["bad_bytes"] = False
        ok_state = await mgr.download_update()
        assert ok_state["status"] == "downloaded"
        assert ok_state["download_progress"]["verified_sha256"] is True
        assert ok_state["download_progress"]["verified_signature"] is True

        # 4. Active running job blocks install (anti-double-post safety gate)
        acc = service.create_account(platform="douyin", display_name="测试号")
        batch = service.create_batch_with_jobs(
            title_hint="测试投稿",
            video_path="/tmp/v.mp4",
            video_sha256="b" * 64,
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "测试"}}],
        )
        job_id = batch["jobs"][0]["id"]
        service.transition_job(job_id, JobStatus.RUNNING)

        with pytest.raises(UpdateBusyError) as exc_info:
            await mgr.install_update(defer_if_busy=False)
        assert exc_info.value.job_ids == [job_id]
        assert mgr.get_state()["status"] == "waiting_idle"
        assert mgr.get_state()["deferred_install"] is True
        assert installed_calls == []

        # 5. Also verify waiting_human blocks install
        service.transition_job(job_id, JobStatus.WAITING_HUMAN)
        deferred_res = await mgr.install_update(defer_if_busy=True)
        assert deferred_res["launched"] is False
        assert deferred_res["deferred"] is True
        assert installed_calls == []

        # 6. Once job finishes (waiting_human -> running -> success), install succeeds
        service.transition_job(job_id, JobStatus.RUNNING)
        service.transition_job(job_id, JobStatus.SUCCESS, work_id="w1")
        inst_res = await mgr.install_update(defer_if_busy=False)
        assert inst_res["launched"] is True
        assert len(installed_calls) == 1
        assert mgr.get_state()["status"] == "installing"

        # 7. Switching to beta channel finds 0.3.0-beta.1
        beta_state = await mgr.check_for_updates(manual=True, channel="beta")
        assert beta_state["status"] == "available"
        assert beta_state["available_update"]["version"] == "0.3.0-beta.1"

    asyncio.run(scenario())


def test_update_api_endpoints_and_409_busy_response(tmp_path: Path) -> None:
    token = "test-update-token"
    settings = Settings(home_dir=tmp_path, host="127.0.0.1", port=17865)
    app = create_app(settings, token=token, bound_port=17865, enable_scheduler=False)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1:17865"}

    with TestClient(app) as client:
        # Default state follows the running build's channel_hint (beta for 0.1.0-alpha.1)
        res = client.get("/api/v1/updates/state", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["settings"]["channel"] == body["build"]["channel_hint"]
        assert body["settings"]["channel"] == "beta"
        assert body["settings"]["auto_check"] is True
        assert body["settings"]["auto_download_install"] is False

        # /health reports the effective build_info version
        health_res = client.get("/health", headers=headers)
        assert health_res.status_code == 200
        assert health_res.json()["version"] == body["build"]["version"]

        # Switch to stable and back to beta channel
        res_stable = client.put(
            "/api/v1/updates/settings",
            headers=headers,
            json={"channel": "stable"},
        )
        assert res_stable.status_code == 200
        assert res_stable.json()["settings"]["channel"] == "stable"

        res = client.put(
            "/api/v1/updates/settings",
            headers=headers,
            json={"channel": "beta", "auto_download_install": True},
        )
        assert res.status_code == 200
        assert res.json()["settings"]["channel"] == "beta"
        assert res.json()["settings"]["auto_download_install"] is True

        # Invalid channel rejected
        bad = client.put("/api/v1/updates/settings", headers=headers, json={"channel": "nightly"})
        assert bad.status_code == 422

        # Mock updater check/download and verify 409 when active job exists
        mgr: UpdateManager = app.state.updater
        test_priv_b64, test_pub_b64 = generate_ed25519_keypair()
        mgr.public_key_b64 = test_pub_b64
        payload_bytes = b"pkg-bytes"
        sha = hashlib.sha256(payload_bytes).hexdigest()
        sig_mac = sign_ed25519(
            test_priv_b64,
            canonical_signature_payload("9.9.9-beta.1", "Sadou-mac-9.9.9-beta.1.pkg", sha),
        )
        sig_win = sign_ed25519(
            test_priv_b64,
            canonical_signature_payload("9.9.9-beta.1", "Sadou-Setup-9.9.9-beta.1.exe", sha),
        )
        sig_linux = sign_ed25519(
            test_priv_b64,
            canonical_signature_payload("9.9.9-beta.1", "Sadou-linux-9.9.9-beta.1.tar.gz", sha),
        )
        mgr._fetch_json = lambda url: (  # type: ignore[method-assign]
            [
                {
                    "tag_name": "v9.9.9-beta.1",
                    "draft": False,
                    "prerelease": True,
                    "body": "beta release",
                    "assets": [
                        {
                            "name": "release-manifest.json",
                            "browser_download_url": "https://example.invalid/release-manifest.json",
                        }
                    ],
                }
            ]
            if "releases?per_page=20" in url
            else {
                "version": "9.9.9-beta.1",
                "channel": "beta",
                "platforms": {
                    "macos-universal": {
                        "filename": "Sadou-mac-9.9.9-beta.1.pkg",
                        "url": "https://example.invalid/pkg",
                        "size_bytes": len(payload_bytes),
                        "sha256": sha,
                        "ed25519_signature": sig_mac,
                    },
                    "windows-x64": {
                        "filename": "Sadou-Setup-9.9.9-beta.1.exe",
                        "url": "https://example.invalid/exe",
                        "size_bytes": len(payload_bytes),
                        "sha256": sha,
                        "ed25519_signature": sig_win,
                    },
                    "linux-x86_64": {
                        "filename": "Sadou-linux-9.9.9-beta.1.tar.gz",
                        "url": "https://example.invalid/linux",
                        "size_bytes": len(payload_bytes),
                        "sha256": sha,
                        "ed25519_signature": sig_linux,
                    },
                },
            }
        )
        mgr._download_file = lambda _url, tmp, cb: (  # type: ignore[method-assign]
            tmp.write_bytes(payload_bytes),
            cb(len(payload_bytes), len(payload_bytes)),
            (len(payload_bytes), sha),
        )[-1]

        chk = client.post("/api/v1/updates/check", headers=headers, json={})
        assert chk.status_code == 200
        assert chk.json()["status"] == "available"

        dl = client.post("/api/v1/updates/download", headers=headers, json={"wait": True})
        assert dl.status_code == 200
        assert dl.json()["status"] == "downloaded"
        assert dl.json()["download_progress"]["verified_signature"] is True

        # Add a running job -> install returns HTTP 409
        svc: ControlPlaneService = app.state.service
        acc = svc.create_account(platform="bilibili", display_name="B站测试")
        batch = svc.create_batch_with_jobs(
            title_hint="t",
            video_path="/tmp/x.mp4",
            video_sha256="c" * 64,
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "t"}}],
        )
        jid = batch["jobs"][0]["id"]
        svc.transition_job(jid, JobStatus.RUNNING)

        inst = client.post("/api/v1/updates/install", headers=headers, json={"defer_if_busy": False})
        assert inst.status_code == 409
        assert jid in inst.json()["blocking_job_ids"]


def test_generate_release_manifest_signs_and_verifies(tmp_path: Path) -> None:
    tool = _load_manifest_tool()
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    pkg = artifacts / "Sadou-mac-0.2.0-beta.1.pkg"
    exe = artifacts / "Sadou-Setup-0.2.0-beta.1.exe"
    zip_arm = artifacts / "mac-app-arm64.zip"
    pkg.write_bytes(b"macos-pkg-content")
    exe.write_bytes(b"windows-exe-content")
    zip_arm.write_bytes(b"arm64-zip-content")

    priv_b64, pub_b64 = generate_ed25519_keypair()
    manifest, checksums = tool.build_release_manifest(
        version="0.2.0-beta.1",
        build_number=101,
        built_at="2026-12-20T05:00:00Z",
        repo="makergain-labs/social-auto-upload-desktop",
        tag="v0.2.0-beta.1",
        artifacts_dir=artifacts,
        notes="Beta notes",
        private_key_b64=priv_b64,
    )
    assert manifest["channel"] == "beta"
    assert manifest["is_prerelease"] is True
    assert manifest["build_number"] == 101
    assert set(manifest["platforms"].keys()) == {"macos-universal", "windows-x64", "macos-arm64"}
    assert len(checksums) == 3

    for info in manifest["platforms"].values():
        payload = canonical_signature_payload(manifest["version"], info["filename"], info["sha256"])
        assert verify_ed25519_signature(pub_b64, payload, info["ed25519_signature"]) is True


def test_cli_update_parser_and_dispatch(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from sadou import cli
    from sadou.client import DaemonClient

    calls: list[tuple[str, dict[str, Any]]] = []

    monkeypatch.setattr(
        DaemonClient,
        "get_update_state",
        lambda self: (calls.append(("status", {})), {"status": "idle"})[1],
    )
    monkeypatch.setattr(
        DaemonClient,
        "check_updates",
        lambda self, *, channel=None: (calls.append(("check", {"channel": channel})), {"status": "up_to_date"})[1],
    )
    monkeypatch.setattr(
        DaemonClient,
        "update_update_settings",
        lambda self, **kw: (calls.append(("config", kw)), {"ok": True})[1],
    )

    cli.main(["--json", "update", "status"])
    cli.main(["--json", "update", "check", "--channel", "beta"])
    cli.main(["--json", "update", "config", "--channel", "beta", "--auto-check", "off", "--auto-install", "on"])

    assert calls[0] == ("status", {})
    assert calls[1] == ("check", {"channel": "beta"})
    assert calls[2] == (
        "config",
        {
            "channel": "beta",
            "auto_check": False,
            "auto_download_install": True,
        },
    )
    out = capsys.readouterr().out
    assert "up_to_date" in out


def test_background_check_never_auto_downloads_or_installs(tmp_path: Path) -> None:
    service = _make_service(tmp_path)
    service.update_update_settings(auto_download_install=True, channel="stable")

    priv_b64, pub_b64 = generate_ed25519_keypair()
    payload_bytes = b"pkg-bytes"
    sha = hashlib.sha256(payload_bytes).hexdigest()
    sig_mac = sign_ed25519(
        priv_b64,
        canonical_signature_payload("9.9.9", "Sadou-mac-9.9.9.pkg", sha),
    )
    sig_win = sign_ed25519(
        priv_b64,
        canonical_signature_payload("9.9.9", "Sadou-Setup-9.9.9.exe", sha),
    )
    build = BuildInfo(
        version="0.1.0",
        build_number=10,
        built_at="2026-12-19T00:00:00Z",
        channel_hint="stable",
        platform="macos",
        arch="arm64",
        is_dev_build=False,
    )
    mgr = UpdateManager(
        service=service,
        event_bus=EventBus(),
        updates_dir=tmp_path / "updates",
        build_info=build,
        public_key_b64=pub_b64,
        fetch_json=lambda url: (
            [
                {
                    "tag_name": "v9.9.9",
                    "draft": False,
                    "prerelease": False,
                    "body": "stable release",
                    "assets": [
                        {
                            "name": "release-manifest.json",
                            "browser_download_url": "https://example.invalid/release-manifest.json",
                        }
                    ],
                }
            ]
            if "releases?per_page=20" in url
            else {
                "version": "9.9.9",
                "channel": "stable",
                "platforms": {
                    "macos-universal": {
                        "filename": "Sadou-mac-9.9.9.pkg",
                        "url": "https://example.invalid/pkg",
                        "size_bytes": len(payload_bytes),
                        "sha256": sha,
                        "ed25519_signature": sig_mac,
                    },
                    "windows-x64": {
                        "filename": "Sadou-Setup-9.9.9.exe",
                        "url": "https://example.invalid/exe",
                        "size_bytes": len(payload_bytes),
                        "sha256": sha,
                        "ed25519_signature": sig_win,
                    },
                },
            }
        ),
    )

    async def _fail_download(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("background check must never auto-download")

    mgr.download_update = _fail_download  # type: ignore[method-assign]
    state = asyncio.run(mgr.check_for_updates(manual=False))
    assert state["status"] == "available"
    assert state["available_update"]["version"] == "9.9.9"


def test_default_update_channel_follows_build_channel_hint(tmp_path: Path) -> None:
    service = _make_service(tmp_path)
    bus = EventBus()

    alpha_mgr = UpdateManager(
        service=service,
        event_bus=bus,
        updates_dir=tmp_path / "updates-alpha",
        build_info=BuildInfo(
            version="0.1.0-alpha.1",
            build_number=1,
            built_at="",
            channel_hint="beta",
            platform="macos",
            arch="arm64",
            is_dev_build=False,
        ),
    )
    assert alpha_mgr.get_state()["settings"]["channel"] == "beta"

    stable_mgr = UpdateManager(
        service=service,
        event_bus=bus,
        updates_dir=tmp_path / "updates-stable",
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
    assert stable_mgr.get_state()["settings"]["channel"] == "stable"


def _sample_atom_feed(entries: list[tuple[str, str, str]]) -> str:
    items = []
    for tag, updated, title in entries:
        href = f"https://github.com/makergain-labs/social-auto-upload-desktop/releases/tag/{tag}"
        items.append(
            f"""
            <entry>
              <id>tag:github.com,2008:Repository/123/{tag}</id>
              <updated>{updated}</updated>
              <link rel="alternate" type="text/html" href="{href}"/>
              <title>{title}</title>
            </entry>
            """
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        + "".join(items)
        + "</feed>"
    )


def test_parse_github_releases_atom_and_channel_selection() -> None:
    from sadou.updater import parse_github_releases_atom, select_atom_entry_for_channel

    xml_text = _sample_atom_feed(
        [
            ("v0.2.0-beta.2", "2026-12-20T01:00:00Z", "Beta 2"),
            ("v0.2.0-beta.10", "2026-12-21T01:00:00Z", "Beta 10"),
            ("v0.1.0", "2026-12-19T01:00:00Z", "Stable 0.1.0"),
            ("v0.3.0%2Bbuild.1", "2026-12-22T01:00:00Z", "Encoded"),
            ("not-a-semver", "2026-12-22T02:00:00Z", "Invalid"),
        ]
    )
    entries = parse_github_releases_atom(xml_text)
    assert len(entries) == 5
    assert entries[3]["tag_name"] == "v0.3.0+build.1"

    beta = select_atom_entry_for_channel(entries, "beta")
    assert beta is not None and beta["tag_name"] == "v0.3.0+build.1"

    stable_only = parse_github_releases_atom(
        _sample_atom_feed([("v0.1.0-alpha.2", "2026-12-23T16:16:58Z", "Alpha 2")])
    )
    assert select_atom_entry_for_channel(stable_only, "stable") is None
    assert select_atom_entry_for_channel(stable_only, "beta")["tag_name"] == "v0.1.0-alpha.2"


def test_static_github_release_resolution_zero_api_quota(tmp_path: Path) -> None:
    import urllib.error

    service = _make_service(tmp_path)
    bus = EventBus()
    build = BuildInfo(
        version="0.1.0-alpha.1",
        build_number=1,
        built_at="",
        channel_hint="beta",
        platform="macos",
        arch="arm64",
        is_dev_build=False,
    )
    seen_urls: list[str] = []

    stable_manifest = {
        "version": "0.2.0",
        "channel": "stable",
        "is_prerelease": False,
        "platforms": {
            "macos-universal": {
                "filename": "Sadou-mac-0.2.0.pkg",
                "url": "https://github.com/makergain-labs/social-auto-upload-desktop/releases/download/v0.2.0/Sadou-mac-0.2.0.pkg",
                "size_bytes": 100,
                "sha256": "a" * 64,
                "ed25519_signature": "",
            }
        },
    }
    beta_manifest = {
        "version": "0.3.0-beta.1",
        "channel": "beta",
        "is_prerelease": True,
        "platforms": {
            "macos-universal": {
                "filename": "Sadou-mac-0.3.0-beta.1.pkg",
                "url": "https://github.com/makergain-labs/social-auto-upload-desktop/releases/download/v0.3.0-beta.1/Sadou-mac-0.3.0-beta.1.pkg",
                "size_bytes": 120,
                "sha256": "b" * 64,
                "ed25519_signature": "",
            }
        },
    }

    def fake_fetch_json(url: str) -> Any:
        seen_urls.append(url)
        assert "api.github.com" not in url
        if url.endswith("/releases/latest/download/release-manifest.json"):
            return stable_manifest
        if url.endswith("/releases/download/v0.3.0-beta.1/release-manifest.json"):
            return beta_manifest
        raise AssertionError(f"Unexpected JSON URL: {url}")

    def fake_fetch_text(url: str) -> str:
        seen_urls.append(url)
        assert url.endswith("/releases.atom")
        return _sample_atom_feed(
            [
                ("v0.2.0", "2026-12-20T00:00:00Z", "0.2.0"),
                ("v0.3.0-beta.1", "2026-12-21T00:00:00Z", "0.3.0-beta.1"),
            ]
        )

    mgr = UpdateManager(
        service=service,
        event_bus=bus,
        updates_dir=tmp_path / "updates",
        build_info=build,
        fetch_json=fake_fetch_json,
        fetch_text=fake_fetch_text,
        app_bundle_detector=lambda: None,
    )

    stable_state = asyncio.run(mgr.check_for_updates(manual=True, channel="stable"))
    assert stable_state["status"] == "available"
    assert stable_state["available_update"]["version"] == "0.2.0"

    beta_state = asyncio.run(mgr.check_for_updates(manual=True, channel="beta"))
    assert beta_state["status"] == "available"
    assert beta_state["available_update"]["version"] == "0.3.0-beta.1"
    assert not any("api.github.com" in u for u in seen_urls)

    # Stable when repo only has prereleases -> 404 on /latest/download, Atom has only alpha -> up_to_date
    def fake_fetch_json_prerelease_only(url: str) -> Any:
        assert "api.github.com" not in url
        raise urllib.error.HTTPError(url, 404, "Not Found", hdrs={}, fp=None)  # type: ignore[arg-type]

    def fake_fetch_text_prerelease_only(_url: str) -> str:
        return _sample_atom_feed([("v0.1.0-alpha.2", "2026-12-23T16:16:58Z", "Alpha 2")])

    mgr_pre = UpdateManager(
        service=service,
        event_bus=bus,
        updates_dir=tmp_path / "updates-pre",
        build_info=build,
        fetch_json=fake_fetch_json_prerelease_only,
        fetch_text=fake_fetch_text_prerelease_only,
        app_bundle_detector=lambda: None,
    )
    res_pre = asyncio.run(mgr_pre.check_for_updates(manual=True, channel="stable"))
    assert res_pre["status"] == "up_to_date"
    assert res_pre["last_error"] is None


def test_conditional_fetch_etag_304_and_static_fallback_to_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import urllib.error
    import urllib.request
    from email.message import Message
    from sadou import updater as updater_mod

    seen_if_none_match: list[str | None] = []
    responses: list[Any] = [
        (
            200,
            {"ETag": 'W/"etag-1"'},
            json.dumps(
                [
                    {
                        "tag_name": "v0.9.0",
                        "draft": False,
                        "prerelease": False,
                        "body": "fallback",
                        "assets": [
                            {
                                "name": "Sadou-mac-0.9.0.pkg",
                                "browser_download_url": "https://example.invalid/Sadou-mac-0.9.0.pkg",
                                "size": 42,
                            }
                        ],
                    }
                ]
            ).encode("utf-8"),
        ),
        (304, {}, b""),
    ]

    class _FakeHttpResp(io.BytesIO):
        def __init__(self, body: bytes, hdrs: dict[str, str]) -> None:
            super().__init__(body)
            self.headers = hdrs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    def fake_urlopen(req, timeout=15.0):
        seen_if_none_match.append(req.headers.get("If-none-match") or req.headers.get("If-None-Match"))
        code, hdrs, body = responses.pop(0)
        if code == 304:
            msg = Message()
            raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", hdrs=msg, fp=None)
        return _FakeHttpResp(body, hdrs)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    data1, etag1, nm1 = updater_mod._default_fetch_json_conditional(
        "https://api.github.com/repos/x/y/releases?per_page=20",
        user_agent="test",
    )
    assert nm1 is False and etag1 == 'W/"etag-1"' and isinstance(data1, list)
    data2, etag2, nm2 = updater_mod._default_fetch_json_conditional(
        "https://api.github.com/repos/x/y/releases?per_page=20",
        user_agent="test",
        etag=etag1,
    )
    assert nm2 is True and data2 is None and etag2 == 'W/"etag-1"'
    assert seen_if_none_match == [None, 'W/"etag-1"']

    # Static manifest 404 + Atom unavailable -> falls back to api.github.com and reuses 304 cache
    service = _make_service(tmp_path)
    mgr = UpdateManager(
        service=service,
        event_bus=EventBus(),
        updates_dir=tmp_path / "updates",
        build_info=BuildInfo(
            version="0.1.0",
            build_number=1,
            built_at="",
            channel_hint="stable",
            platform="macos",
            arch="arm64",
            is_dev_build=False,
        ),
        app_bundle_detector=lambda: None,
    )
    call_count = {"n": 0}

    def fake_cond(url: str, *, user_agent: str, etag: str | None = None, timeout: float = 15.0):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return (
                [
                    {
                        "tag_name": "v0.9.0",
                        "draft": False,
                        "prerelease": False,
                        "body": "fallback",
                        "assets": [
                            {
                                "name": "Sadou-mac-0.9.0.pkg",
                                "browser_download_url": "https://example.invalid/Sadou-mac-0.9.0.pkg",
                                "size": 42,
                            }
                        ],
                    }
                ],
                'W/"abc"',
                False,
            )
        assert etag == 'W/"abc"'
        return None, 'W/"abc"', True

    monkeypatch.setattr(updater_mod, "_default_fetch_json_conditional", fake_cond)
    monkeypatch.setattr(
        mgr,
        "_resolve_update_from_github_static",
        lambda _channel: (False, None),
    )

    s1 = asyncio.run(mgr.check_for_updates(manual=True, channel="stable"))
    s2 = asyncio.run(mgr.check_for_updates(manual=True, channel="stable"))
    assert s1["available_update"]["version"] == "0.9.0"
    assert s2["available_update"]["version"] == "0.9.0"
    assert call_count["n"] == 2


def test_rate_limit_403_backoff_and_log_dedup(tmp_path: Path) -> None:
    import time
    import urllib.error
    from email.message import Message

    service = _make_service(tmp_path)
    attempts = {"n": 0}

    def fake_fetch_json(url: str) -> Any:
        attempts["n"] += 1
        hdrs = Message()
        hdrs["X-RateLimit-Remaining"] = "0"
        hdrs["X-RateLimit-Reset"] = str(int(time.time()) + 600)
        raise urllib.error.HTTPError(url, 403, "rate limit exceeded", hdrs=hdrs, fp=None)

    mgr = UpdateManager(
        service=service,
        event_bus=EventBus(),
        updates_dir=tmp_path / "updates",
        build_info=BuildInfo(
            version="0.1.0",
            build_number=1,
            built_at="",
            channel_hint="stable",
            platform="macos",
            arch="arm64",
            is_dev_build=False,
        ),
        fetch_json=fake_fetch_json,
    )

    s1 = asyncio.run(mgr.check_for_updates(manual=False))
    assert s1["status"] == "error"
    assert "频率限制" in (s1["last_error"] or "")
    assert attempts["n"] == 1

    # Second background check during cooldown skips network and does not add duplicate warning logs.
    s2 = asyncio.run(mgr.check_for_updates(manual=False))
    assert s2["status"] == "error"
    assert attempts["n"] == 1

    # Manual check bypasses cooldown, still deduplicated only when manual=False; manual=True logs.
    s3 = asyncio.run(mgr.check_for_updates(manual=True))
    assert s3["status"] == "error"
    assert attempts["n"] == 2

    logs = service.list_system_logs(category="updater", limit=10)
    assert len(logs) == 2




def test_preview_build_follows_preview_updates_unless_user_chose_stable(tmp_path: Path) -> None:
    service = _make_service(tmp_path)
    # What older versions left behind: every check stored "stable" by itself.
    service.update_update_settings(last_checked_at="2026-12-01T00:00:00+00:00")
    assert service.get_update_settings()["channel"] == "stable"

    service.default_update_channel = "beta"
    assert service.get_update_settings()["channel"] == "beta"
    # Another check must not pin the user to either channel.
    service.update_update_settings(last_checked_at="2026-12-02T00:00:00+00:00")
    assert service.get_update_settings()["channel"] == "beta"

    service.update_update_settings(channel="stable")
    assert service.get_update_settings()["channel"] == "stable"

    service.update_update_settings(channel="beta")
    service.default_update_channel = "stable"
    assert service.get_update_settings()["channel"] == "beta"
