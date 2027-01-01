from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sadou.account_locks import AccountLockManager
from sadou.browser import BrowserInfo
from sadou.browser_sessions import ManualBrowserSessionManager, _ChromeHub
from sadou.db import Database
from sadou.events import EventBus
from sadou.platforms import full_chrome_headless_platforms
from sadou.protocol import RunnerRequest
from sadou.service import ControlPlaneService
from sadou.upstream_bridge import VENDORED_SAU_DIR, build_upstream_command


def _make_exec_file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(path, 0o755)
    return path


def _load_vendor_module(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str):
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    if "conf" in sys.modules:
        importlib.reload(sys.modules["conf"])
    return importlib.import_module(name)


def test_tencent_declared_full_chrome_and_bridge_omits_headless_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "tencent" in full_chrome_headless_platforms()

    full_chrome = _make_exec_file(tmp_path / "full-chrome")
    headless_shell = _make_exec_file(tmp_path / "headless-shell")
    profile_dir = tmp_path / "profiles" / "acc1"
    profile_dir.mkdir(parents=True)
    video_path = tmp_path / "v.mp4"
    video_path.write_bytes(b"mp4")

    monkeypatch.setattr(
        "sadou.upstream_bridge.resolve_headless_browser_executable",
        lambda _exe: str(headless_shell),
    )

    req_tx = RunnerRequest(
        action="publish_video",
        platform="tencent",
        account_id="acc1",
        profile_dir=str(profile_dir),
        chrome_executable=str(full_chrome),
        video_path=str(video_path),
        title="视频号测试标题六字",
    )
    _cmd, env_tx = build_upstream_command(req_tx, work_dir=tmp_path / "w1", sau_bin=["sau"])
    assert "SAU_HEADLESS_CHROME_EXECUTABLE" not in env_tx

    # Explicit override on a non-unified platform (douyin) still sets SAU_HEADLESS_CHROME_EXECUTABLE.
    req_dy = RunnerRequest(
        action="publish_video",
        platform="douyin",
        account_id="acc2",
        profile_dir=str(profile_dir),
        chrome_executable=str(full_chrome),
        headless_chrome_executable=str(headless_shell),
        video_path=str(video_path),
        title="抖音测试",
    )
    _cmd2, env_dy = build_upstream_command(req_dy, work_dir=tmp_path / "w2", sau_bin=["sau"])
    assert env_dy["SAU_HEADLESS_CHROME_EXECUTABLE"] == str(headless_shell)


def test_browser_hook_keeps_tencent_on_full_chrome_and_primary_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    full_chrome = _make_exec_file(tmp_path / "full-chrome")
    headless_shell = _make_exec_file(tmp_path / "headless-shell")
    base_profile = tmp_path / "browser_profile"

    monkeypatch.setenv("SAU_CHROME_EXECUTABLE", str(full_chrome))
    monkeypatch.setenv("SAU_HEADLESS_CHROME_EXECUTABLE", str(headless_shell))
    monkeypatch.setenv("SAU_BROWSER_USER_DATA_DIR", str(base_profile))
    monkeypatch.setenv("SAU_LOG_PLATFORM", "tencent")
    monkeypatch.delenv("SAU_DISABLE_PERSISTENT_PROFILE", raising=False)

    bh = _load_vendor_module(monkeypatch, tmp_path, "utils.browser_hook")

    assert (
        bh._resolve_effective_user_data_dir(
            {"headless": True, "executable_path": str(headless_shell)}
        )
        == str(base_profile)
    )
    override = bh._apply_chromium_launch_override(
        SimpleNamespace(name="chromium"),
        {"headless": True},
    )
    assert override["executable_path"] == str(full_chrome)
    assert "channel" not in override

    # Without SAU_LOG_PLATFORM=tencent, headless shell still diverts to _headless dir.
    monkeypatch.setenv("SAU_LOG_PLATFORM", "douyin")
    assert (
        bh._resolve_effective_user_data_dir(
            {"headless": True, "executable_path": str(headless_shell)}
        )
        == f"{base_profile}_headless"
    )


def test_browser_hook_promotes_and_restores_session_cookies_async_and_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bh = _load_vendor_module(monkeypatch, tmp_path, "utils.browser_hook")
    now = time.time()

    seed_payload = {
        "cookies": [
            {
                "name": "wxuin",
                "value": "persistent_uin",
                "domain": ".channels.weixin.qq.com",
                "path": "/",
                "expires": now + 3600 * 24 * 7,
            },
            {
                "name": "sessionid",
                "value": "ephemeral_sid",
                "domain": ".channels.weixin.qq.com",
                "path": "/",
                "expires": -1,
            },
            {
                "name": "expired_ck",
                "value": "gone",
                "domain": ".channels.weixin.qq.com",
                "path": "/",
                "expires": now - 60,
            },
        ]
    }

    class _FakeAsyncCtx:
        def __init__(self, initial: list[dict[str, Any]]) -> None:
            self._cookies = list(initial)
            self.added: list[dict[str, Any]] = []

        async def cookies(self) -> list[dict[str, Any]]:
            return list(self._cookies)

        async def add_cookies(self, items: list[dict[str, Any]]) -> None:
            self.added.extend(items)
            self._cookies.extend(items)

    class _FakeSyncCtx:
        def __init__(self, initial: list[dict[str, Any]]) -> None:
            self._cookies = list(initial)
            self.added: list[dict[str, Any]] = []

        def cookies(self) -> list[dict[str, Any]]:
            return list(self._cookies)

        def add_cookies(self, items: list[dict[str, Any]]) -> None:
            self.added.extend(items)
            self._cookies.extend(items)

    # Case 1: Fresh marker, overlapping wxuin present, sessionid missing -> restores ONLY sessionid promoted > now.
    for is_async in (True, False):
        bp = tmp_path / ("bp_fresh_a" if is_async else "bp_fresh_s")
        bp.mkdir(parents=True)
        seed_file = tmp_path / ("seed_fresh_a.json" if is_async else "seed_fresh_s.json")
        seed_file.write_text(json.dumps(seed_payload), encoding="utf-8")
        marker = bp / ".sau_cookie_migrated.json"
        marker.write_text(json.dumps({"status": "migrated", "count": 2}), encoding="utf-8")
        os.utime(seed_file, (now - 10, now - 10))
        os.utime(marker, (now, now))

        live_existing = [
            {
                "name": "wxuin",
                "value": "live_wxuin_keep",
                "domain": ".channels.weixin.qq.com",
                "path": "/",
                "expires": now + 9999,
            }
        ]
        if is_async:
            proxy = bh._PersistentBrowserProxy(
                browser_type=SimpleNamespace(name="chromium"),
                orig_launch=None,
                orig_launch_persistent=None,
                norm_dir=str(bp),
                launch_kwargs={},
            )
            ctx = _FakeAsyncCtx(live_existing)
            asyncio.run(proxy._maybe_migrate_seed_cookies(ctx, str(seed_file)))
        else:
            proxy_s = bh._SyncPersistentBrowserProxy(
                browser_type=SimpleNamespace(name="chromium"),
                orig_launch=None,
                orig_launch_persistent=None,
                norm_dir=str(bp),
                launch_kwargs={},
            )
            ctx = _FakeSyncCtx(live_existing)
            proxy_s._maybe_migrate_seed_cookies(ctx, str(seed_file))

        assert [c["name"] for c in ctx.added] == ["sessionid"]
        assert ctx.added[0]["expires"] > now + 3600

    # Case 2: Non-fresh marker, overlapping wxuin present, sessionid missing -> restores ONLY sessionid without overwriting wxuin.
    for is_async in (True, False):
        bp = tmp_path / ("bp_nofresh_a" if is_async else "bp_nofresh_s")
        bp.mkdir(parents=True)
        seed_file = tmp_path / ("seed_nf_a.json" if is_async else "seed_nf_s.json")
        seed_file.write_text(json.dumps(seed_payload), encoding="utf-8")
        live_existing = [
            {
                "name": "wxuin",
                "value": "live_wxuin_keep",
                "domain": ".channels.weixin.qq.com",
                "path": "/",
                "expires": now + 9999,
            }
        ]
        if is_async:
            proxy = bh._PersistentBrowserProxy(
                browser_type=SimpleNamespace(name="chromium"),
                orig_launch=None,
                orig_launch_persistent=None,
                norm_dir=str(bp),
                launch_kwargs={},
            )
            ctx = _FakeAsyncCtx(live_existing)
            asyncio.run(proxy._maybe_migrate_seed_cookies(ctx, str(seed_file)))
        else:
            proxy_s = bh._SyncPersistentBrowserProxy(
                browser_type=SimpleNamespace(name="chromium"),
                orig_launch=None,
                orig_launch_persistent=None,
                norm_dir=str(bp),
                launch_kwargs={},
            )
            ctx = _FakeSyncCtx(live_existing)
            proxy_s._maybe_migrate_seed_cookies(ctx, str(seed_file))

        assert [c["name"] for c in ctx.added] == ["sessionid"]
        assert ctx.added[0]["expires"] > now + 3600
        marker_data = json.loads((bp / ".sau_cookie_migrated.json").read_text(encoding="utf-8"))
        assert marker_data["status"] == "migrated"

    # Case 3: DBSC profile with fresh marker must NOT inject even missing session cookies.
    dbsc_bp = tmp_path / "bp_dbsc_fresh"
    dbsc_file = dbsc_bp / "Default" / "Device Bound Sessions"
    dbsc_file.parent.mkdir(parents=True)
    dbsc_file.write_bytes(b"SQLite")
    seed_dbsc = tmp_path / "seed_dbsc.json"
    seed_dbsc.write_text(json.dumps(seed_payload), encoding="utf-8")
    marker_dbsc = dbsc_bp / ".sau_cookie_migrated.json"
    marker_dbsc.write_text(json.dumps({"status": "skipped_existing_cookies", "count": 2}), encoding="utf-8")
    os.utime(seed_dbsc, (now - 10, now - 10))
    os.utime(marker_dbsc, (now, now))
    dbsc_proxy = bh._PersistentBrowserProxy(
        browser_type=SimpleNamespace(name="chromium"),
        orig_launch=None,
        orig_launch_persistent=None,
        norm_dir=str(dbsc_bp),
        launch_kwargs={},
    )
    dbsc_ctx = _FakeAsyncCtx([])
    asyncio.run(dbsc_proxy._maybe_migrate_seed_cookies(dbsc_ctx, str(seed_dbsc)))
    assert dbsc_ctx.added == []


def test_tencent_cookie_auth_saves_before_identity_and_skips_non_tencent_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tx_mod = _load_vendor_module(monkeypatch, tmp_path, "uploader.tencent_uploader.main")
    identity_mod = importlib.import_module("utils.account_identity")

    account_file = tmp_path / "storage_state.json"
    original_state = {
        "cookies": [
            {"name": "sessionid", "value": "old", "domain": ".channels.weixin.qq.com", "path": "/"}
        ],
        "origins": [],
    }
    account_file.write_text(json.dumps(original_state), encoding="utf-8")

    refreshed_state = {
        "cookies": [
            {"name": "sessionid", "value": "rotated", "domain": ".channels.weixin.qq.com", "path": "/"}
        ],
        "origins": [],
    }
    non_tencent_state = {
        "cookies": [{"name": "other", "value": "x", "domain": ".example.com", "path": "/"}],
        "origins": [],
    }

    current_state: dict[str, Any] = {"data": refreshed_state}
    seen_sha_during_identity: list[str] = []

    class _FakePage:
        url = tx_mod.TENCENT_UPLOAD_URL
        frames: list[Any] = []

        async def goto(self, _url: str, **_kw: Any) -> None:
            return None

        async def wait_for_url(self, _pattern: str, **_kw: Any) -> None:
            raise TimeoutError("not redirected")

    class _FakeContext:
        async def new_page(self) -> _FakePage:
            return _FakePage()

        async def storage_state(self, path: str | None = None) -> dict[str, Any]:
            if path:
                Path(path).write_text(json.dumps(current_state["data"]), encoding="utf-8")
            return current_state["data"]

        async def close(self) -> None:
            return None

    class _FakeBrowser:
        async def new_context(self, **_kw: Any) -> _FakeContext:
            return _FakeContext()

        async def close(self) -> None:
            return None

    class _FakeChromium:
        async def launch(self, **_kw: Any) -> _FakeBrowser:
            return _FakeBrowser()

    class _FakePW:
        chromium = _FakeChromium()

        async def __aenter__(self) -> "_FakePW":
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

    async def _noop_init(ctx: Any) -> Any:
        return ctx

    async def _fake_extract(_plat: str, _page: Any, _ctx: Any, acc_file: str, logger: Any = None) -> None:
        seen_sha_during_identity.append(hashlib.sha256(Path(acc_file).read_bytes()).hexdigest())

    monkeypatch.setattr(tx_mod, "async_playwright", lambda: _FakePW())
    monkeypatch.setattr(tx_mod, "set_init_script", _noop_init)
    monkeypatch.setattr(identity_mod, "extract_and_write_platform_identity", _fake_extract)

    # Valid auth with Tencent cookie writes refreshed state BEFORE identity extraction.
    assert asyncio.run(tx_mod.cookie_auth(str(account_file))) is True
    saved_after = json.loads(account_file.read_text(encoding="utf-8"))
    assert saved_after["cookies"][0]["value"] == "rotated"
    expected_sha = hashlib.sha256(account_file.read_bytes()).hexdigest()
    assert seen_sha_during_identity == [expected_sha]

    # Non-Tencent cookies must NOT overwrite existing storage_state.json.
    current_state["data"] = non_tencent_state
    assert asyncio.run(tx_mod.cookie_auth(str(account_file))) is True
    still_saved = json.loads(account_file.read_text(encoding="utf-8"))
    assert still_saved["cookies"][0]["value"] == "rotated"


def test_tencent_cookie_gen_closes_browser_before_cookie_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tx_mod = _load_vendor_module(monkeypatch, tmp_path, "uploader.tencent_uploader.main")
    identity_mod = importlib.import_module("utils.account_identity")

    account_file = tmp_path / "storage_state.json"
    events: list[str] = []

    class _FakePage:
        url = tx_mod.TENCENT_UPLOAD_URL

        async def goto(self, _url: str) -> None:
            return None

    class _FakeContext:
        async def new_page(self) -> _FakePage:
            return _FakePage()

        async def storage_state(self, path: str | None = None) -> dict[str, Any]:
            events.append("storage_state")
            data = {
                "cookies": [
                    {"name": "sessionid", "value": "fresh", "domain": ".channels.weixin.qq.com", "path": "/"}
                ],
                "origins": [],
            }
            if path:
                Path(path).write_text(json.dumps(data), encoding="utf-8")
            return data

        async def close(self) -> None:
            events.append("context_close")

    class _FakeBrowser:
        async def new_context(self, **_kw: Any) -> _FakeContext:
            return _FakeContext()

        async def close(self) -> None:
            events.append("browser_close")

    class _FakeChromium:
        async def launch(self, **_kw: Any) -> _FakeBrowser:
            return _FakeBrowser()

    class _FakePW:
        chromium = _FakeChromium()

        async def __aenter__(self) -> "_FakePW":
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

    async def _fake_qr(*_a: Any, **_kw: Any) -> dict[str, str]:
        qr_path = tmp_path / "qr.png"
        qr_path.write_bytes(b"png")
        return {"image_path": str(qr_path), "image_data_url": "data:image/png;base64,AA=="}

    async def _fake_wait(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return tx_mod._build_login_result(True, "success", "ok", str(account_file), None, tx_mod.TENCENT_UPLOAD_URL)

    async def _fake_extract(*_a: Any, **_kw: Any) -> None:
        events.append("extract_identity")

    async def _fake_cookie_auth(_path: str) -> bool:
        events.append("cookie_auth")
        return True

    monkeypatch.setattr(tx_mod, "async_playwright", lambda: _FakePW())
    monkeypatch.setattr(tx_mod, "_save_tencent_qrcode", _fake_qr)
    monkeypatch.setattr(tx_mod, "_wait_for_tencent_login", _fake_wait)
    monkeypatch.setattr(tx_mod, "cookie_auth", _fake_cookie_auth)
    monkeypatch.setattr(identity_mod, "extract_and_write_platform_identity", _fake_extract)
    monkeypatch.setattr(asyncio, "sleep", lambda _s: _noop_coro())

    res = asyncio.run(tx_mod.tencent_cookie_gen(str(account_file), headless=True))
    assert res["success"] is True
    assert events.index("context_close") < events.index("cookie_auth")
    assert events.index("browser_close") < events.index("cookie_auth")
    assert events.count("context_close") == 1
    assert events.count("browser_close") == 1


async def _noop_coro() -> None:
    return None


def test_shared_hub_syncs_tencent_cookies_and_isolates_wechat_domain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeProc:
        def __init__(self, pid: int = 8001) -> None:
            self.pid = pid
            self._rc: int | None = None

        def poll(self) -> int | None:
            return self._rc

        def terminate(self) -> None:
            self._rc = 0

        def kill(self) -> None:
            self._rc = -9

    class _SyncCDPClient:
        def __init__(self) -> None:
            self.connected = True
            self.calls: list[tuple[str, dict[str, Any], str | None]] = []
            self._event_cb: list[Any] = []
            self._next_target = 0
            self._next_ctx = 0
            self._next_session = 0
            self.targets: dict[str, dict[str, Any]] = {
                "tgt_initial": {"targetId": "tgt_initial", "type": "page", "url": "about:blank"}
            }
            self.cookies_by_ctx: dict[str | None, list[dict[str, Any]]] = {}

        def on_event(self, cb: Any) -> None:
            self._event_cb.append(cb)

        def on_disconnect(self, _cb: Any) -> None:
            return None

        def emit_event(self, method: str, params: dict[str, Any]) -> None:
            for cb in list(self._event_cb):
                cb(method, params, None)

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
            if method == "Storage.getCookies":
                return {"cookies": self.cookies_by_ctx.get(p.get("browserContextId"), [])}
            if method == "Target.closeTarget":
                self.targets.pop(p.get("targetId"), None)
                return {"success": True}
            if method == "Browser.close":
                self.connected = False
                return {}
            return {}

        async def close(self) -> None:
            self.connected = False

    async def _run() -> None:
        db = Database(tmp_path / "state.db")
        db.init_schema()
        svc = ControlPlaneService(db, tmp_path / "profiles")
        locks = AccountLockManager()
        bus = EventBus()
        mgr = ManualBrowserSessionManager(service=svc, account_locks=locks, event_bus=bus)
        fake_chrome = BrowserInfo(name="Google Chrome", executable_path=str(tmp_path / "chrome"), kind="chrome")
        monkeypatch.setattr("sadou.browser_sessions.detect_preferred_browser", lambda: fake_chrome)
        monkeypatch.setattr("sadou.browser_sessions.is_chromium_profile_locked", lambda _p: False)
        monkeypatch.setattr("sadou.browser_sessions._is_pgid_alive", lambda _pgid: False)
        monkeypatch.setattr(mgr, "_focus_entry", lambda _e: True)

        async def _fake_term(entry: Any) -> None:
            entry.proc.terminate()

        monkeypatch.setattr(mgr, "_terminate_entry_process", _fake_term)
        cdp = _SyncCDPClient()
        proc = _FakeProc()

        async def _fake_ensure_hub(preferred: BrowserInfo) -> _ChromeHub:
            if mgr._is_hub_alive() and mgr._hub is not None:
                return mgr._hub
            hub_dir = tmp_path / "hub"
            cache_dir = tmp_path / "cache"
            hub_dir.mkdir(exist_ok=True)
            cache_dir.mkdir(exist_ok=True)
            hub = _ChromeHub(
                proc=proc,
                pgid=proc.pid,
                port=9225,
                browser_name=preferred.name,
                user_data_dir=hub_dir,
                cache_dir=cache_dir,
                cdp=cdp,
                reusable_initial_target_id="tgt_initial",
            )

            def _on_event(method: str, params: dict[str, Any], _sid: str | None) -> None:
                if method == "Target.targetDestroyed":
                    tid = params.get("targetId")
                    if isinstance(tid, str) and tid:
                        mgr._spawn_bg_task(mgr._handle_hub_target_destroyed(tid))

            cdp.on_event(_on_event)
            mgr._hub = hub
            return hub

        monkeypatch.setattr(mgr, "_ensure_hub", _fake_ensure_hub)

        tx = svc.create_account("tencent", "视频号主号", account_id="acc_tx")
        wx = svc.create_account("wechat", "公众号主号", account_id="acc_wx")
        tx_state = Path(tx["profile_dir"]) / "storage_state.json"
        wx_state = Path(wx["profile_dir"]) / "storage_state.json"
        tx_state.write_text(
            json.dumps(
                {
                    "cookies": [
                        {
                            "name": "sessionid",
                            "value": "tx_old",
                            "domain": ".channels.weixin.qq.com",
                            "path": "/",
                            "secure": True,
                            "httpOnly": True,
                            "expires": -1,
                        }
                    ],
                    "origins": [],
                }
            ),
            encoding="utf-8",
        )
        wx_state.write_text(
            json.dumps(
                {
                    "cookies": [
                        {
                            "name": "slave_sid",
                            "value": "wx_old",
                            "domain": ".mp.weixin.qq.com",
                            "path": "/",
                            "secure": True,
                            "httpOnly": True,
                            "expires": -1,
                        }
                    ],
                    "origins": [],
                }
            ),
            encoding="utf-8",
        )

        await mgr.open(tx["id"])
        await mgr.open(wx["id"])

        # Overlapping weixin.qq.com domain MUST isolate wechat into its own BrowserContext.
        assert mgr._entries[tx["id"]].browser_context_id is None
        assert mgr._entries[wx["id"]].browser_context_id == "ctx_1"

        # Simulate cookie rotation in both tabs.
        cdp.cookies_by_ctx[None] = [
            {
                "name": "sessionid",
                "value": "tx_rotated_on_close",
                "domain": ".channels.weixin.qq.com",
                "path": "/",
                "secure": True,
                "httpOnly": True,
                "expires": time.time() + 3600,
            }
        ]
        cdp.cookies_by_ctx["ctx_1"] = [
            {
                "name": "slave_sid",
                "value": "wx_rotated_on_destroy",
                "domain": ".mp.weixin.qq.com",
                "path": "/",
                "secure": True,
                "httpOnly": True,
                "expires": time.time() + 3600,
            }
        ]

        # 1) Explicit close() syncs rotated cookies before closing target.
        await mgr.close(tx["id"])
        tx_after = json.loads(tx_state.read_text(encoding="utf-8"))
        assert tx_after["cookies"][0]["value"] == "tx_rotated_on_close"

        # 2) External Target.targetDestroyed syncs rotated cookies before disposing BrowserContext.
        wx_tid = mgr._entries[wx["id"]].target_id
        assert wx_tid is not None
        cdp.emit_event("Target.targetDestroyed", {"targetId": wx_tid})
        # The sync runs in the background; slow machines need more than a fixed short wait.
        for _ in range(100):
            await asyncio.sleep(0.05)
            wx_after = json.loads(wx_state.read_text(encoding="utf-8"))
            if wx_after["cookies"][0]["value"] != "wx_old":
                break
        assert wx_after["cookies"][0]["value"] == "wx_rotated_on_destroy"

        await mgr.shutdown()
        db.close()

    asyncio.run(_run())
