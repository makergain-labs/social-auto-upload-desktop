from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.embedded_sync import (
    STATE_SYNC_REV_FILE,
    canonical_cookie_key,
    merge_cookies_three_way,
    normalize_electron_cookie,
    sync_embedded_session,
)


def test_normalize_electron_cookie_rules() -> None:
    # hostOnly restored accurately, session cookie gets expires=-1, partitionKey stripped
    c1 = normalize_electron_cookie(
        {
            "name": "sid",
            "value": "abc",
            "domain": ".douyin.com",
            "hostOnly": True,
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "sameSite": "unspecified",
            "partitionKey": {"topLevelSite": "https://douyin.com"},
        }
    )
    assert c1 is not None
    assert c1["domain"] == "douyin.com"
    assert c1["expires"] == -1
    assert c1["sameSite"] == "Lax"
    assert "partitionKey" not in c1

    # sameSite=no_restriction with secure=False downgrades to Lax
    c2 = normalize_electron_cookie(
        {
            "name": "pref",
            "value": "1",
            "domain": "douyin.com",
            "hostOnly": False,
            "secure": False,
            "sameSite": "no_restriction",
            "expirationDate": 1893456000.5,
        }
    )
    assert c2 is not None
    assert c2["domain"] == ".douyin.com"
    assert c2["sameSite"] == "Lax"
    assert c2["expires"] == 1893456000.5

    # __Host- prefix enforces host-only, secure, path=/
    c3 = normalize_electron_cookie(
        {
            "name": "__Host-token",
            "value": "xyz",
            "domain": ".douyin.com",
            "hostOnly": False,
            "path": "/sub",
            "secure": False,
            "sameSite": "none",
        }
    )
    assert c3 is not None
    assert c3["domain"] == "douyin.com"
    assert c3["path"] == "/"
    assert c3["secure"] is True
    assert c3["sameSite"] == "None"


def test_merge_cookies_three_way_semantics() -> None:
    disk = [
        {"name": "session_old", "value": "1", "domain": ".douyin.com", "path": "/"},
        {"name": "keep_me", "value": "2", "domain": ".douyin.com", "path": "/"},
        {"name": "uninjected", "value": "3", "domain": ".douyin.com", "path": "/"},
        {"name": "other_domain", "value": "4", "domain": ".example.com", "path": "/"},
    ]
    base_keys = {
        canonical_cookie_key("session_old", ".douyin.com", "/"),
        canonical_cookie_key("keep_me", ".douyin.com", "/"),
    }
    incoming = [
        {"name": "keep_me", "value": "2-new", "domain": ".douyin.com", "path": "/"},
        {"name": "added", "value": "5", "domain": ".douyin.com", "path": "/"},
        {"name": "evil", "value": "6", "domain": ".evil.test", "path": "/"},
    ]
    merged, stats = merge_cookies_three_way(disk, base_keys, incoming, ("douyin.com",))
    by_name = {c["name"]: c["value"] for c in merged}
    assert "session_old" not in by_name  # logged out -> deleted
    assert by_name["keep_me"] == "2-new"
    assert by_name["uninjected"] == "3"
    assert by_name["other_domain"] == "4"
    assert by_name["added"] == "5"
    assert "evil" not in by_name
    assert stats == {"added": 1, "updated": 1, "removed": 1, "kept": 2, "ignored_domain": 1}


def test_sync_uid_mismatch_backups_and_markers(tmp_path: Path) -> None:
    profile = tmp_path / "acc_1"
    browser_profile = profile / "browser_profile"
    browser_profile.mkdir(parents=True)
    (browser_profile / ".sau_cookie_migrated.json").write_text("{}", encoding="utf-8")
    (browser_profile / ".sau_chrome_cookie_sync_v2").write_text("ok", encoding="utf-8")

    # Unsupported platforms
    bili = sync_embedded_session(platform="bilibili", profile_dir=profile, base_injected_keys=[], raw_cookies=[])
    assert bili["ok"] is False and bili["supported"] is False
    x_res = sync_embedded_session(platform="x", profile_dir=profile, base_injected_keys=[], raw_cookies=[])
    assert x_res["ok"] is False and x_res["supported"] is False

    # Seed initial state
    state_file = profile / "storage_state.json"
    state_file.write_text(
        json.dumps({"cookies": [{"name": "uid_tt", "value": "111", "domain": ".douyin.com", "path": "/"}], "origins": []}),
        encoding="utf-8",
    )

    # UID mismatch rejected & staged file removed
    mismatch = sync_embedded_session(
        platform="douyin",
        profile_dir=profile,
        base_injected_keys=[canonical_cookie_key("uid_tt", ".douyin.com", "/")],
        raw_cookies=[{"name": "uid_tt", "value": "999", "domain": ".douyin.com", "hostOnly": False, "path": "/"}],
        expected_platform_uid="111",
    )
    assert mismatch["ok"] is False
    assert mismatch["rejected_reason"] == "account_mismatch"
    assert not (profile / "storage_state.staged.json").exists()
    assert json.loads(state_file.read_text(encoding="utf-8"))["cookies"][0]["value"] == "111"

    # Matching UID commits, rotates backups, marks browser_profile stale
    for i in range(4):
        res = sync_embedded_session(
            platform="douyin",
            profile_dir=profile,
            base_injected_keys=[canonical_cookie_key("uid_tt", ".douyin.com", "/")],
            raw_cookies=[
                {"name": "uid_tt", "value": "111", "domain": ".douyin.com", "hostOnly": False, "path": "/"},
                {"name": "s_v", "value": f"v{i}", "domain": ".douyin.com", "hostOnly": False, "path": "/"},
            ],
            raw_origins={"https://creator.douyin.com": [["k", f"v{i}"]]},
            expected_platform_uid="111",
        )
        assert res["ok"] is True

    assert (profile / "storage_state.json.bak.1").is_file()
    assert (profile / "storage_state.json.bak.2").is_file()
    assert (profile / "storage_state.json.bak.3").is_file()
    assert not (profile / "storage_state.json.bak.4").exists()
    assert not (browser_profile / ".sau_cookie_migrated.json").exists()
    assert not (browser_profile / ".sau_chrome_cookie_sync_v2").exists()
    rev_text = (browser_profile / STATE_SYNC_REV_FILE).read_text(encoding="utf-8").strip()
    assert rev_text.startswith("stale:")


def test_api_sync_session_lease_and_grace(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sadou-home", port=17865)
    app = create_app(settings, token="test-token", bound_port=17865)
    headers = {"Authorization": "Bearer test-token"}

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "内嵌测试"},
        ).json()
        aid = acc["id"]

        # Without lease -> rejected
        bad = client.post(
            f"/api/v1/accounts/{aid}/embedded-browser/sync-session",
            headers=headers,
            json={"lease_id": "fake", "cookies": []},
        )
        assert bad.status_code == 400

        acq = client.post(
            f"/api/v1/accounts/{aid}/embedded-browser/acquire",
            headers=headers,
            json={},
        ).json()
        lease_id = acq["lease_id"]

        ok = client.post(
            f"/api/v1/accounts/{aid}/embedded-browser/sync-session",
            headers=headers,
            json={
                "lease_id": lease_id,
                "base_injected_keys": [],
                "cookies": [{"name": "sessionid", "value": "tok", "domain": ".douyin.com", "hostOnly": False, "path": "/"}],
            },
        )
        assert ok.status_code == 200
        assert ok.json()["ok"] is True

        # Release -> same lease_id still accepted within 60s grace window
        client.post(
            f"/api/v1/accounts/{aid}/embedded-browser/release",
            headers=headers,
            json={"lease_id": lease_id},
        )
        grace = client.post(
            f"/api/v1/accounts/{aid}/embedded-browser/sync-session",
            headers=headers,
            json={
                "lease_id": lease_id,
                "cookies": [{"name": "sessionid", "value": "tok2", "domain": ".douyin.com", "hostOnly": False, "path": "/"}],
            },
        )
        assert grace.status_code == 200

        # Re-acquire new lease -> old released lease_id MUST be rejected even within 60s
        acq2 = client.post(
            f"/api/v1/accounts/{aid}/embedded-browser/acquire",
            headers=headers,
            json={},
        ).json()
        assert acq2["lease_id"] != lease_id
        stale = client.post(
            f"/api/v1/accounts/{aid}/embedded-browser/sync-session",
            headers=headers,
            json={"lease_id": lease_id, "cookies": []},
        )
        assert stale.status_code == 400


def test_sync_empty_wipe_guard_and_third_party_cookie_crowd_out(tmp_path: Path) -> None:
    profile = tmp_path / "acc_guard"
    profile.mkdir(parents=True)
    state_file = profile / "storage_state.json"
    state_file.write_text(
        json.dumps({"cookies": [{"name": "sessionid", "value": "keep", "domain": ".douyin.com", "path": "/"}], "origins": []}),
        encoding="utf-8",
    )

    # Empty incoming cookies must NOT wipe existing session
    empty_res = sync_embedded_session(
        platform="douyin",
        profile_dir=profile,
        base_injected_keys=[canonical_cookie_key("sessionid", ".douyin.com", "/")],
        raw_cookies=[],
    )
    assert empty_res["ok"] is True
    assert empty_res.get("skipped_empty_wipe") is True
    assert json.loads(state_file.read_text(encoding="utf-8"))["cookies"][0]["value"] == "keep"

    # 600 unrelated third-party cookies BEFORE platform cookie must NOT crowd it out
    many_third_party = [
        {"name": f"ad_{i}", "value": "v", "domain": ".tracker.example", "hostOnly": False, "path": "/"}
        for i in range(600)
    ]
    raw_cookies = [
        *many_third_party,
        {"name": "sessionid", "value": "fresh", "domain": ".douyin.com", "hostOnly": False, "path": "/"},
    ]
    crowd_res = sync_embedded_session(
        platform="douyin",
        profile_dir=profile,
        base_injected_keys=[canonical_cookie_key("sessionid", ".douyin.com", "/")],
        raw_cookies=raw_cookies,
    )
    assert crowd_res["ok"] is True
    assert crowd_res.get("skipped_empty_wipe") is not True
    saved = json.loads(state_file.read_text(encoding="utf-8"))["cookies"]
    assert any(c["name"] == "sessionid" and c["value"] == "fresh" for c in saved)
