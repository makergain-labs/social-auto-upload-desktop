from __future__ import annotations

import asyncio
import json
import struct
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sadou.account_locks import AccountLockManager
from sadou.app import create_app
from sadou.browser import BrowserInfo
from sadou.browser_sessions import (
    ManualBrowserSessionManager,
    _ChromeHub,
    _load_origins_for_profile_seed,
    _to_cdp_cookie,
)
from sadou.cdp_client import _encode_ws_frame
from sadou.config import Settings
from sadou.db import Database
from sadou.events import EventBus
from sadou.service import ControlPlaneService


class _FakeProc:
    def __init__(self, pid: int = 12345) -> None:
        self.pid = pid
        self._rc: int | None = None
        self.terminated = False
        self.killed = False
        self.stdout = None
        self.stderr = None

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self.terminated = True
        self._rc = 0

    def kill(self) -> None:
        self.killed = True
        self._rc = -9


class _FakeCDPClient:
    def __init__(self) -> None:
        self.connected = True
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []
        self._event_cb: list[Any] = []
        self._disconnect_cb: list[Any] = []
        self._next_target = 0
        self._next_ctx = 0
        self._next_session = 0
        self.targets: dict[str, dict[str, Any]] = {
            "tgt_initial": {"targetId": "tgt_initial", "type": "page", "url": "about:blank"}
        }

    def on_event(self, cb: Any) -> None:
        self._event_cb.append(cb)

    def on_disconnect(self, cb: Any) -> None:
        self._disconnect_cb.append(cb)

    def emit_event(self, method: str, params: dict[str, Any], session_id: str | None = None) -> None:
        for cb in list(self._event_cb):
            cb(method, params, session_id)

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        p = dict(params or {})
        self.calls.append((method, p, session_id))
        if method == "Target.getTargets":
            return {"targetInfos": list(self.targets.values())}
        if method == "Target.createBrowserContext":
            self._next_ctx += 1
            return {"browserContextId": f"ctx_{self._next_ctx}"}
        if method == "Target.createTarget":
            self._next_target += 1
            tid = f"tgt_{self._next_target}"
            self.targets[tid] = {"targetId": tid, "type": "page", "url": p.get("url", "about:blank")}
            return {"targetId": tid}
        if method == "Target.attachToTarget":
            self._next_session += 1
            return {"sessionId": f"sess_{self._next_session}"}
        if method == "Target.closeTarget":
            tid = p.get("targetId")
            self.targets.pop(tid, None)
            return {"success": True}
        if method == "Browser.close":
            self.connected = False
            return {}
        return {}

    async def close(self) -> None:
        self.connected = False


def _make_fake_terminator() -> Any:
    async def _term(entry: Any) -> None:
        entry.proc.terminate()

    return _term


def _write_cred_file(profile_dir: Path, domain: str = ".douyin.com") -> Path:
    profile_dir.mkdir(parents=True, exist_ok=True)
    sf = profile_dir / "storage_state.json"
    sf.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "sessionid",
                        "value": "val_123",
                        "domain": domain,
                        "path": "/",
                        "secure": True,
                        "httpOnly": True,
                        "sameSite": "Lax",
                        "expires": 4102444800,
                    }
                ],
                "origins": [
                    {
                        "origin": f"https://creator{domain}",
                        "localStorage": [{"name": "token", "value": "ls_tok"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return sf


def _setup_hub_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[
    ManualBrowserSessionManager,
    ControlPlaneService,
    AccountLockManager,
    list[tuple[str, dict[str, Any]]],
    list[tuple[_FakeProc, _FakeCDPClient]],
]:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    locks = AccountLockManager()
    bus = EventBus()
    published: list[tuple[str, dict[str, Any]]] = []
    orig_publish = bus.publish

    def _capture_publish(event_type: str, payload: dict[str, Any]) -> None:
        published.append((event_type, payload))
        orig_publish(event_type, payload)

    monkeypatch.setattr(bus, "publish", _capture_publish)
    fake_chrome = BrowserInfo(
        name="Google Chrome",
        executable_path=str(tmp_path / "chrome"),
        kind="chrome",
    )
    monkeypatch.setattr("sadou.browser_sessions.detect_preferred_browser", lambda: fake_chrome)
    monkeypatch.setattr("sadou.browser_sessions.is_chromium_profile_locked", lambda _p: False)
    monkeypatch.setattr("sadou.browser_sessions._is_pgid_alive", lambda _pgid: False)

    hubs: list[tuple[_FakeProc, _FakeCDPClient]] = []
    mgr = ManualBrowserSessionManager(service=svc, account_locks=locks, event_bus=bus)
    monkeypatch.setattr(mgr, "_terminate_entry_process", _make_fake_terminator())
    monkeypatch.setattr(mgr, "_focus_entry", lambda _e: True)

    async def _fake_ensure_hub(preferred: BrowserInfo) -> _ChromeHub:
        if mgr._is_hub_alive() and mgr._hub is not None:
            return mgr._hub
        proc = _FakeProc(pid=7000 + len(hubs) + 1)
        cdp = _FakeCDPClient()
        hubs.append((proc, cdp))
        hub_dir = tmp_path / f"hub_{len(hubs)}"
        hub_dir.mkdir(parents=True, exist_ok=True)
        cache_dir = tmp_path / f"cache_{len(hubs)}"
        cache_dir.mkdir(parents=True, exist_ok=True)
        hub = _ChromeHub(
            proc=proc,
            pgid=proc.pid,
            port=9222,
            browser_name=preferred.name,
            user_data_dir=hub_dir,
            cache_dir=cache_dir,
            cdp=cdp,
            reusable_initial_target_id="tgt_initial",
        )

        def _on_event(method: str, params: dict[str, Any], _session_id: str | None) -> None:
            if method == "Target.targetDestroyed":
                tid = params.get("targetId")
                if isinstance(tid, str) and tid:
                    mgr._spawn_bg_task(mgr._handle_hub_target_destroyed(tid))

        cdp.on_event(_on_event)
        mgr._hub = hub
        return hub

    monkeypatch.setattr(mgr, "_ensure_hub", _fake_ensure_hub)
    return mgr, svc, locks, published, hubs


def test_cdp_frame_and_cookie_helpers(tmp_path: Path) -> None:
    frame = _encode_ws_frame(0x1, b'{"id":1}', mask_key=b"\x01\x02\x03\x04")
    assert frame[0] == 0x81
    assert (frame[1] & 0x80) == 0x80
    assert (frame[1] & 0x7F) == len(b'{"id":1}')

    # Large payload (>125 bytes) uses 16-bit extended length
    big = b"x" * 200
    big_frame = _encode_ws_frame(0x1, big, mask_key=b"\x00\x00\x00\x00")
    assert (big_frame[1] & 0x7F) == 126
    assert struct.unpack("!H", big_frame[2:4])[0] == 200

    p = _to_cdp_cookie(
        {"name": "sid", "value": "v", "domain": ".iqiyi.com", "sameSite": "None", "secure": False, "expires": 9999999999}
    )
    assert p is not None and p["secure"] is True and p["sameSite"] == "None"
    assert _to_cdp_cookie({"name": "", "domain": ".iqiyi.com"}) is None

    prof = tmp_path / "prof"
    _write_cred_file(prof, ".iqiyi.com")
    origins = _load_origins_for_profile_seed("iqiyi", prof)
    assert origins == {"https://creator.iqiyi.com": [("token", "ls_tok")]}
    assert _load_origins_for_profile_seed("bilibili", prof) == {}


def test_shared_hub_single_process_isolation_focus_refresh_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _run() -> None:
        mgr, svc, locks, published, hubs = _setup_hub_manager(tmp_path, monkeypatch)
        acc_iq = svc.create_account("iqiyi", "爱奇艺主号", account_id="acc_iq")
        acc_bjh = svc.create_account("baijiahao", "百家号主号", account_id="acc_bjh")
        acc_dy1 = svc.create_account("douyin", "抖音1", account_id="acc_dy1")
        acc_dy2 = svc.create_account("douyin", "抖音2", account_id="acc_dy2")
        _write_cred_file(Path(acc_iq["profile_dir"]), ".iqiyi.com")
        _write_cred_file(Path(acc_bjh["profile_dir"]), ".baidu.com")
        _write_cred_file(Path(acc_dy1["profile_dir"]), ".douyin.com")
        _write_cred_file(Path(acc_dy2["profile_dir"]), ".douyin.com")

        r1 = await mgr.open(acc_iq["id"])
        r2 = await mgr.open(acc_bjh["id"])
        r3 = await mgr.open(acc_dy1["id"])
        r4 = await mgr.open(acc_dy2["id"])

        # All 4 accounts share EXACTLY 1 Chrome Hub process!
        assert len(hubs) == 1
        assert {r1["pid"], r2["pid"], r3["pid"], r4["pid"]} == {hubs[0][0].pid}

        cdp = hubs[0][1]
        methods = [c[0] for c in cdp.calls]
        # 2nd douyin account MUST create an isolated BrowserContext
        assert methods.count("Target.createBrowserContext") == 1
        assert methods.count("Network.setCookies") == 4
        assert methods.count("Page.addScriptToEvaluateOnNewDocument") == 4

        # Focus activates target
        cdp.calls.clear()
        focused = await mgr.focus(acc_iq["id"])
        assert focused["ok"] is True and focused["focused"] is True
        assert cdp.calls[0][0] == "Target.activateTarget"

        # Refresh reloads in-place without closing hub
        cdp.calls.clear()
        refreshed = await mgr.refresh(acc_bjh["id"])
        assert refreshed["ok"] is True and refreshed["refreshed"] is True
        assert refreshed["pid"] == hubs[0][0].pid
        assert any(c[0] == "Page.reload" for c in cdp.calls)

        # Close 1 tab keeps hub alive and releases only that account lock
        closed = await mgr.close(acc_dy2["id"])
        assert closed["closed"] is True
        assert len(mgr.list_open()) == 3
        assert hubs[0][0].terminated is False
        assert any(c[0] == "Target.disposeBrowserContext" for c in cdp.calls)
        assert len({l.owner_id for l in locks._leases.values()}) == 3

        # External targetDestroyed automatically removes tab and releases lease
        iq_target_id = mgr._entries[acc_iq["id"]].target_id
        assert iq_target_id is not None
        cdp.emit_event("Target.targetDestroyed", {"targetId": iq_target_id})
        await asyncio.sleep(0.05)
        assert len(mgr.list_open()) == 2
        assert published[-1][0] == "open_browsers_updated"

        # Close all closes remaining tabs and shuts down the hub cleanly
        res_all = await mgr.close_all()
        assert res_all["ok"] is True and res_all["closed_count"] == 2
        assert mgr.list_open() == []
        assert {l.owner_id for l in locks._leases.values()} == set()
        assert hubs[0][0].terminated is True
        assert published[-1] == ("open_browsers_updated", {"items": []})

        await mgr.shutdown()

    asyncio.run(_run())


def test_open_browser_fastapi_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(home_dir=tmp_path / "home", port=17866)
    token = "test-browser-token"
    app = create_app(settings, token=token, bound_port=17866)
    headers = {"Authorization": f"Bearer {token}"}
    fake_chrome = BrowserInfo(
        name="Google Chrome",
        executable_path=str(tmp_path / "chrome"),
        kind="chrome",
    )
    monkeypatch.setattr("sadou.browser_sessions.detect_preferred_browser", lambda: fake_chrome)
    monkeypatch.setattr("sadou.browser_sessions.is_chromium_profile_locked", lambda _p: False)
    monkeypatch.setattr("sadou.browser_sessions._is_pgid_alive", lambda _pgid: False)

    with TestClient(app, base_url="http://127.0.0.1:17866") as client:
        svc: ControlPlaneService = client.app.state.service
        mgr: ManualBrowserSessionManager = client.app.state.manual_browsers
        monkeypatch.setattr(mgr, "_terminate_entry_process", _make_fake_terminator())
        monkeypatch.setattr(mgr, "_focus_entry", lambda _e: True)

        hub_proc = _FakeProc(pid=9901)
        hub_cdp = _FakeCDPClient()

        async def _fake_ensure_hub(preferred: BrowserInfo) -> _ChromeHub:
            if mgr._is_hub_alive() and mgr._hub is not None:
                return mgr._hub
            hub_dir = tmp_path / "api_hub"
            hub_dir.mkdir(parents=True, exist_ok=True)
            cache_dir = tmp_path / "api_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            mgr._hub = _ChromeHub(
                proc=hub_proc,
                pgid=hub_proc.pid,
                port=9223,
                browser_name=preferred.name,
                user_data_dir=hub_dir,
                cache_dir=cache_dir,
                cdp=hub_cdp,
                reusable_initial_target_id="tgt_initial",
            )
            return mgr._hub

        monkeypatch.setattr(mgr, "_ensure_hub", _fake_ensure_hub)

        acc1 = svc.create_account("iqiyi", "爱奇艺主号", account_id="acc_iq")
        acc2 = svc.create_account("baijiahao", "百家号主号", account_id="acc_bjh")

        r_open1 = client.post(f"/api/v1/accounts/{acc1['id']}/open-browser", headers=headers)
        assert r_open1.status_code == 200
        assert r_open1.json()["display_name"] == "爱奇艺主号"

        r_open2 = client.post(f"/api/v1/accounts/{acc2['id']}/open-browser", headers=headers)
        assert r_open2.status_code == 200
        # Same single Hub PID!
        assert r_open1.json()["pid"] == r_open2.json()["pid"] == 9901

        r_list = client.get("/api/v1/accounts/open-browsers", headers=headers)
        assert r_list.status_code == 200
        assert len(r_list.json()) == 2

        r_focus = client.post(f"/api/v1/accounts/{acc1['id']}/open-browser/focus", headers=headers)
        assert r_focus.status_code == 200
        assert r_focus.json()["focused"] is True

        r_focus_404 = client.post("/api/v1/accounts/nonexistent/open-browser/focus", headers=headers)
        assert r_focus_404.status_code == 404

        r_refresh = client.post(
            f"/api/v1/accounts/{acc1['id']}/open-browser/refresh",
            headers=headers,
            json={"url": "https://creator.iqiyi.com/wemedia/video/index"},
        )
        assert r_refresh.status_code == 200
        assert r_refresh.json()["refreshed"] is True
        assert r_refresh.json()["url"] == "https://creator.iqiyi.com/wemedia/video/index"

        r_close = client.post(f"/api/v1/accounts/{acc1['id']}/open-browser/close", headers=headers)
        assert r_close.status_code == 200
        assert r_close.json()["closed"] is True
        assert len(client.get("/api/v1/accounts/open-browsers", headers=headers).json()) == 1

        r_close_all = client.post("/api/v1/accounts/open-browsers/close-all", headers=headers)
        assert r_close_all.status_code == 200
        assert r_close_all.json()["closed_count"] == 1
        assert client.get("/api/v1/accounts/open-browsers", headers=headers).json() == []
        assert hub_proc.terminated is True


def test_embedded_browser_acquire_release_and_sadou_origin(tmp_path: Path) -> None:
    from sadou.config import DEFAULT_ALLOWED_ORIGINS

    assert "sadou://app" in DEFAULT_ALLOWED_ORIGINS
    assert "null" not in DEFAULT_ALLOWED_ORIGINS

    settings = Settings(home_dir=tmp_path / "home", port=17867)
    token = "test-embedded-token"
    app = create_app(settings, token=token, bound_port=17867)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17867") as client:
        svc: ControlPlaneService = client.app.state.service
        acc = svc.create_account("iqiyi", "爱奇艺内嵌测试", account_id="acc_emb")
        _write_cred_file(Path(acc["profile_dir"]), ".iqiyi.com")

        # sadou://app origin allowed; Origin: null strictly rejected with 403
        r_ok_origin = client.get(
            "/health", headers={**headers, "Origin": "sadou://app"}
        )
        assert r_ok_origin.status_code == 200
        r_null_origin = client.get("/health", headers={**headers, "Origin": "null"})
        assert r_null_origin.status_code == 403

        # Acquire embedded lease returns normalized cookies + origins
        r_acq = client.post(
            f"/api/v1/accounts/{acc['id']}/embedded-browser/acquire",
            headers=headers,
        )
        assert r_acq.status_code == 200
        body = r_acq.json()
        assert body["ok"] is True
        assert body["platform"] == "iqiyi"
        assert len(body["cookies"]) == 1
        assert body["origins"] == {"https://creator.iqiyi.com": [["token", "ls_tok"]]}
        lease_id = body["lease_id"]

        # Conflicting external open-browser must be blocked (409) while embedded lease is held
        r_conflict = client.post(
            f"/api/v1/accounts/{acc['id']}/open-browser",
            headers=headers,
        )
        assert r_conflict.status_code == 409

        # Re-acquiring embedded lease for the same account is idempotent
        r_acq2 = client.post(
            f"/api/v1/accounts/{acc['id']}/embedded-browser/acquire",
            headers=headers,
        )
        assert r_acq2.status_code == 200
        assert r_acq2.json()["lease_id"] == lease_id

        # Release frees the lock
        r_rel = client.post(
            f"/api/v1/accounts/{acc['id']}/embedded-browser/release",
            headers=headers,
            json={"lease_id": lease_id},
        )
        assert r_rel.status_code == 200
        assert r_rel.json()["released"] is True

        # Acquire again & release-all
        r_acq3 = client.post(
            f"/api/v1/accounts/{acc['id']}/embedded-browser/acquire",
            headers=headers,
        )
        assert r_acq3.status_code == 200
        r_rel_all = client.post(
            "/api/v1/accounts/embedded-browser/release-all",
            headers=headers,
        )
        assert r_rel_all.status_code == 200
        assert r_rel_all.json()["released_count"] == 1


def test_youtube_and_dbsc_accounts_bypass_shared_hub_and_skip_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import sqlite3
    import time
    from sadou.browser_sessions import _has_device_bound_sessions

    db = Database(tmp_path / "test.db")
    db.init_schema()
    svc = ControlPlaneService(db, profiles_dir=tmp_path / "profiles")
    acc = svc.create_account("youtube", "YT DBSC", account_id="acc_yt_dbsc")
    profile_dir = Path(acc["profile_dir"])
    bp = profile_dir / "browser_profile"
    db_path = bp / "Default" / "Cookies"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE cookies (name TEXT, encrypted_value BLOB)")
    conn.execute("INSERT INTO cookies (name, encrypted_value) VALUES (?, ?)", ("__Secure-1PSID", b"v11ok"))
    conn.commit()
    conn.close()
    (bp / "Default" / "Device Bound Sessions").write_bytes(b"SQLite")
    state_file = profile_dir / "storage_state.json"
    state_file.write_text('{"cookies": []}', encoding="utf-8")
    # Force storage_state mtime newer than Cookies DB to prove DBSC still skips destructive seeding
    future_t = time.time() + 60
    os.utime(state_file, (future_t, future_t))

    assert _has_device_bound_sessions(bp) is True

    mgr = ManualBrowserSessionManager(
        service=svc,
        account_locks=AccountLockManager(),
        event_bus=EventBus(),
    )
    chrome = tmp_path / "chrome"
    chrome.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        "sadou.browser_sessions.detect_preferred_browser",
        lambda: type("B", (), {"name": "Google Chrome", "executable_path": str(chrome)})(),
    )
    monkeypatch.setattr("sadou.browser_sessions._profile_has_v10_cookies", lambda _bp: False)

    hub_called = False
    seed_called = False
    spawned_args: list[list[str]] = []
    spawned: list[Any] = []

    async def _fail_hub(*_a, **_kw):
        nonlocal hub_called
        hub_called = True
        raise AssertionError("YouTube/DBSC account must NOT use Shared Chrome Hub")

    async def _fail_seed(*_a, **_kw):
        nonlocal seed_called
        seed_called = True
        raise AssertionError("Live DBSC browser_profile must NOT be re-seeded")

    class _FakeProc:
        def __init__(self) -> None:
            self.pid = 12345
            self._rc: int | None = None

        def poll(self):
            return self._rc

        def terminate(self):
            self._rc = 0

        def kill(self):
            self._rc = -9

    def _fake_spawn(args):
        spawned_args.append(list(args))
        spawned.append(_FakeProc())
        return spawned[-1]

    monkeypatch.setattr(mgr, "_ensure_hub", _fail_hub)
    monkeypatch.setattr(mgr, "_seed_profile_cookies", _fail_seed)
    monkeypatch.setattr(mgr, "_spawn_native_chrome", _fake_spawn)
    monkeypatch.setattr(mgr, "_focus_entry", lambda _e: None)

    res = asyncio.run(mgr.open(acc["id"]))
    assert res["ok"] is True
    assert hub_called is False
    assert seed_called is False
    assert len(spawned_args) == 1
    assert any(str(bp) in a for a in spawned_args[0])

    # The process is made up, so no real taskkill may run. A slow one must not stop the close.
    def _slow_taskkill(cmd, **_kw):
        raise subprocess.TimeoutExpired(cmd, 5)

    if os.name == "nt":
        monkeypatch.setattr("sadou.browser_sessions.subprocess.run", _slow_taskkill)
    asyncio.run(mgr.close_all())
    if os.name == "nt":
        assert spawned[0].poll() == -9
    db.close()
