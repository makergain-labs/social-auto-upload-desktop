from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.security import generate_token, write_daemon_info, write_daemon_token


def test_token_and_daemon_info_files_have_mode_0600(tmp_path: Path) -> None:
    token = generate_token()
    assert len(token) == 64  # 32 random bytes hex-encoded
    int(token, 16)  # valid hex

    token_path = write_daemon_token(tmp_path / "daemon.token", token)
    if os.name != "nt":
        assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert token_path.read_text(encoding="utf-8").strip() == token

    info_path = write_daemon_info(
        tmp_path / "daemon.json", host="127.0.0.1", port=17865, pid=12345, version="0.1.0"
    )
    if os.name != "nt":
        assert stat.S_IMODE(info_path.stat().st_mode) == 0o600
    data = json.loads(info_path.read_text(encoding="utf-8"))
    assert data["host"] == "127.0.0.1"
    assert data["port"] == 17865
    assert data["pid"] == 12345
    assert data["version"] == "0.1.0"
    assert "started_at" in data


def test_middleware_enforces_token_host_and_origin(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau-home", port=17865)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865)

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        # Missing Bearer token -> 401
        r = client.get("/health")
        assert r.status_code == 401
        assert r.headers.get("www-authenticate") == "Bearer"

        # Wrong Bearer token -> 401
        r = client.get("/health", headers={"Authorization": "Bearer wrong-token"})
        assert r.status_code == 401

        # Valid Bearer token, absent Origin (CLI/MCP) -> 200
        r = client.get("/health", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        # Invalid Host headers -> 403 even with valid token
        for bad_host in ("evil.com", "localhost:17865", "127.0.0.1:9999", "testserver"):
            r = client.get(
                "/health",
                headers={"Authorization": f"Bearer {token}", "Host": bad_host},
            )
            assert r.status_code == 403, f"expected 403 for Host={bad_host}, got {r.status_code}"

        # Disallowed Origin headers -> 403 even with valid token
        for bad_origin in ("https://evil.com", "http://localhost:3000", "null"):
            r = client.get(
                "/health",
                headers={"Authorization": f"Bearer {token}", "Origin": bad_origin},
            )
            assert r.status_code == 403, f"expected 403 for Origin={bad_origin}, got {r.status_code}"

        # Allowed Tauri Origin headers -> 200 with CORS echo
        for good_origin in ("tauri://localhost", "https://tauri.localhost"):
            r = client.get(
                "/health",
                headers={"Authorization": f"Bearer {token}", "Origin": good_origin},
            )
            assert r.status_code == 200
            assert r.headers.get("access-control-allow-origin") == good_origin
            assert r.headers.get("vary") == "Origin"

            # Preflight OPTIONS succeeds without Bearer token
            preflight = client.options(
                "/health",
                headers={"Origin": good_origin},
            )
            assert preflight.status_code == 204
            assert preflight.headers.get("access-control-allow-origin") == good_origin


def test_daemon_rejects_non_loopback_host(tmp_path: Path) -> None:
    from sadou.daemon import run_daemon

    with pytest.raises(ValueError, match="127.0.0.1"):
        run_daemon(home_dir=tmp_path / "sau", host="0.0.0.0", port=0)
