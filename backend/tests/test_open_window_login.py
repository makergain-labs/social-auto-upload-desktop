"""后台窗口里已登录时恢复账号状态；导出日志的文件名、昵称隐去。不访问真实平台。"""

from __future__ import annotations

import asyncio
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fastapi.testclient import TestClient

from sadou import log_export
from sadou.account_locks import AccountLockManager
from sadou.app import create_app
from sadou.browser_sessions import ManualBrowserSessionManager, _OpenBrowserEntry
from sadou.config import Settings
from sadou.db import Database
from sadou.events import EventBus
from sadou.logging_store import export_logs_zip
from sadou.runner.engine_exec import _classify_login_check
from sadou.security import generate_token
from sadou.service import ControlPlaneService
from sadou.upstream_bridge import VENDORED_SAU_DIR
from test_manual_publish_browser import _CHROME


class _Tab:
    connected = True

    def __init__(self, body: dict[str, Any] | None, cookies: list[dict[str, Any]]) -> None:
        self.body, self.cookies = body, cookies

    async def send(self, method: str, params: Any = None, **_: Any) -> dict[str, Any]:
        if method == "Runtime.evaluate":
            value = None if self.body is None else {"status": 200, "body": json.dumps(self.body)}
            return {"result": {"value": value}}
        if method == "Storage.getCookies":
            return {"cookies": self.cookies}
        return {}


def _cookie(name: str, value: str, domain: str) -> dict[str, Any]:
    return {"name": name, "value": value, "domain": domain, "path": "/", "secure": True}


def _setup(tmp_path: Path, platform: str, tab: _Tab, *, uid: str, nick: str = "演示号") -> Any:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc = svc.create_account(platform, nick, account_id="acc_1")
    svc.verify_account_identity("acc_1", platform_uid=uid, platform_nickname=nick)
    svc.update_account_health("acc_1", "auth_required")
    locks = AccountLockManager()
    rechecked: list[str] = []

    async def recheck(account_id: str) -> None:
        rechecked.append(account_id)

    mgr = ManualBrowserSessionManager(
        service=svc, account_locks=locks, event_bus=EventBus(), recheck_login=recheck
    )
    profile = Path(acc["profile_dir"])
    entry = _OpenBrowserEntry(
        account_id="acc_1", platform=platform, url="", browser_name="", proc=None, pgid=None,
        browser_profile=profile / "browser_profile", is_hub_tab=True, session_id="s",
        lease=locks.try_acquire(str(profile), account_id="acc_1", owner_kind="manual_browser", owner_id="x", label=""),
    )
    mgr._entries["acc_1"] = entry
    hub = SimpleNamespace(cdp=tab)
    confirm = lambda: asyncio.run(mgr._confirm_login_in_window(hub, entry))  # noqa: E731
    return SimpleNamespace(svc=svc, mgr=mgr, entry=entry, confirm=confirm, state=profile / "storage_state.json", rechecked=rechecked)


def _bjh(uid: str, name: str) -> dict[str, Any]:
    return {"data": {"user": {"app_id": uid, "name": name}}}


def test_signed_in_window_restores_account_and_saves_login(tmp_path: Path) -> None:
    w = _setup(tmp_path, "baijiahao", _Tab(_bjh("100", "演示号"), [_cookie("BDUSS", "new", ".baidu.com")]), uid="100")
    assert w.confirm() is True
    assert w.svc.get_account("acc_1")["health_status"] == "ok"
    assert json.loads(w.state.read_text())["cookies"][0]["value"] == "new"


def test_login_page_in_window_changes_nothing(tmp_path: Path) -> None:
    w = _setup(tmp_path, "baijiahao", _Tab(None, [_cookie("BDUSS", "new", ".baidu.com")]), uid="100")
    assert w.confirm() is False
    assert w.svc.get_account("acc_1")["health_status"] == "auth_required"
    assert not w.state.exists()


def test_other_account_in_window_is_refused_and_logged_once(tmp_path: Path) -> None:
    w = _setup(tmp_path, "baijiahao", _Tab(_bjh("999", "别人"), [_cookie("BDUSS", "x", ".baidu.com")]), uid="100")
    assert w.confirm() is False and w.confirm() is False
    assert w.svc.get_account("acc_1")["health_status"] == "auth_required"
    assert not w.state.exists()
    assert len([r for r in w.svc.list_system_logs() if r["action"] == "confirm_login_in_window"]) == 1


@pytest.mark.parametrize(("nick", "ok"), [("演示号", True), ("别人", False)])
def test_douyin_new_cookie_id_needs_same_nickname(tmp_path: Path, nick: str, ok: bool) -> None:
    tab = _Tab({"user": {"nickname": nick}}, [_cookie("uid_tt", "new", ".douyin.com")])
    w = _setup(tmp_path, "douyin", tab, uid="old")
    assert w.confirm() is ok
    account = w.svc.get_account("acc_1")
    assert (account["health_status"] == "ok") is ok
    assert account["platform_uid"] == ("new" if ok else "old")


def test_same_nickname_on_two_accounts_is_not_enough(tmp_path: Path) -> None:
    tab = _Tab({"user": {"nickname": "演示号"}}, [_cookie("uid_tt", "new", ".douyin.com")])
    w = _setup(tmp_path, "douyin", tab, uid="old")
    w.svc.create_account("douyin", "演示号", account_id="acc_2")
    assert w.confirm() is False
    assert w.svc.get_account("acc_1")["platform_uid"] == "old"


def test_closing_window_rechecks_only_accounts_still_needing_login(tmp_path: Path) -> None:
    w = _setup(tmp_path, "kuaishou", _Tab(None, []), uid="1")

    async def run() -> None:
        w.mgr._recheck_after_close("acc_1")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        w.svc.update_account_health("acc_1", "ok", mark_ok=True)
        w.mgr._recheck_after_close("acc_1")
        await asyncio.sleep(0)

    asyncio.run(run())
    assert w.rechecked == ["acc_1"]


def test_expired_reason_reaches_the_user_in_plain_words() -> None:
    lines = ["x", "[login-check] expired: 页面停在 /login", "invalid"]
    code, message = _classify_login_check(lines, "engine_bug", "invalid")
    assert code == "auth_required"
    assert "扫码登录" in message and "页面停在 /login" in message and "invalid" not in message


@pytest.mark.skipif(_CHROME is None, reason="没有可用的 Chrome")
def test_baijiahao_login_page_is_not_reported_as_valid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/home":
                self.send_response(302)
                self.send_header("Location", "/builder/theme/bjh/login")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<button>登录</button>".encode())

        def log_message(self, *_: Any) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))
    import uploader.baijiahao_uploader.main as mod

    monkeypatch.setattr(mod, "BAIJIAHAO_HOME_URL", f"http://127.0.0.1:{server.server_port}/home")
    monkeypatch.setattr(mod, "_resolve_account_file", lambda p: p)
    monkeypatch.setattr(mod, "_build_launch_kwargs", lambda *_a, **_k: {"headless": True, "executable_path": _CHROME})
    state = tmp_path / "storage_state.json"
    state.write_text('{"cookies": [], "origins": []}', encoding="utf-8")
    try:
        assert asyncio.run(mod.cookie_auth(str(state))) is False
    finally:
        server.shutdown()


def test_export_goes_to_downloads_with_system_and_time_in_the_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[Path] = []
    monkeypatch.setattr(log_export, "downloads_dir", lambda: tmp_path / "dl")
    monkeypatch.setattr("sadou.routers.system.reveal_file", lambda p: shown.append(p) or True)
    monkeypatch.setattr(log_export.py_platform, "system", lambda: "Darwin")
    token = generate_token()
    app = create_app(Settings(home_dir=tmp_path / "home", port=17865), token=token, bound_port=17865)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        assert client.post("/api/v1/logs/reveal-export", headers=headers).status_code == 404
        res = client.post("/api/v1/logs/export-to-downloads", headers=headers).json()
        assert re.fullmatch(r"sadou-logs-macOS-\d{4}-\d{2}-\d{2}-\d{6}\.zip", res["filename"])
        assert shown == [Path(res["path"])] and zipfile.is_zipfile(res["path"])
        assert client.post("/api/v1/logs/reveal-export", headers=headers).json()["ok"] is True
        assert len(shown) == 2


def test_same_second_export_does_not_overwrite(tmp_path: Path) -> None:
    now = datetime(2027, 1, 2, 13, 0, tzinfo=timezone.utc)
    first = log_export.save_logs_zip(b"a", now=now, directory=tmp_path)
    second = log_export.save_logs_zip(b"b", now=now, directory=tmp_path)
    assert first != second and first.read_bytes() == b"a"


def test_export_hides_account_names_and_states_the_system(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    svc.create_account("douyin", "小明", account_id="acc_a")
    svc.create_account("bilibili", "小明爱做饭", account_id="acc_b")
    svc.create_account("x", "Ming", account_id="acc_c")
    svc.append_system_log(level="info", category="c", action="a", message="打开「小明爱做饭」和「小明」、Ming，Mingling 不变")
    logs = tmp_path / "logs"
    logs.mkdir()
    with zipfile.ZipFile(io.BytesIO(export_logs_zip(logs, db))) as zf:
        message = json.loads(zf.read("system_logs.json"))[0]["message"]
        summary = json.loads(zf.read("summary.json"))
    assert message == "打开「[账号 acc_b]」和「[账号 acc_a]」、[账号 acc_c]，Mingling 不变"
    assert summary["system"].startswith(log_export.system_name())
    assert re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} [+-]\d{4}$", summary["exported_at_local"])


@pytest.mark.skipif(_CHROME is None, reason="没有可用的 Chrome")
def test_identity_is_read_inside_a_real_tab() -> None:
    from patchright.async_api import async_playwright

    from sadou.open_window_login import read_window_identity

    async def run() -> list[Any]:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True, executable_path=_CHROME)
            page = await browser.new_page()

            async def serve(route: Any) -> None:
                if "appinfo" in route.request.url:
                    await route.fulfill(json=_bjh("100", "演示号"))
                else:
                    await route.fulfill(content_type="text/html", body="<p>ok</p>")

            await page.route("**/*", serve)
            cdp = await page.context.new_cdp_session(page)

            class Client:
                async def send(self, method: str, params: Any, **_: Any) -> Any:
                    return await cdp.send(method, params)

            out = []
            for path in ("builder/rc/home", "builder/theme/bjh/login"):
                await page.goto(f"https://baijiahao.baidu.com/{path}")
                out.append(await read_window_identity(Client(), "s", "baijiahao"))
            await browser.close()
            return out

    signed_in, login_page = asyncio.run(run())
    assert signed_in is not None and (signed_in.uid, signed_in.nickname) == ("100", "演示号")
    assert login_page is None


def test_check_that_disagrees_with_a_recent_window_keeps_the_status(tmp_path: Path) -> None:
    from sadou.protocol import make_error_event
    from sadou.routers.accounts import run_account_check

    tab = _Tab({"user": {"nickname": "演示号"}}, [_cookie("uid_tt", "1", ".douyin.com")])
    w = _setup(tmp_path, "douyin", tab, uid="1")
    assert w.confirm() is True
    w.mgr._account_locks.release(w.entry.lease)

    class Expired:
        async def run(self, _req: Any, emit: Any) -> Any:
            await emit(make_error_event("auth_required", "登录已失效", retryable=False))
            return SimpleNamespace(exit_code=1, stderr_tail="", cancelled=False, saw_error=True)

    app = SimpleNamespace(state=SimpleNamespace(
        service=w.svc, account_locks=w.mgr._account_locks, adapter=Expired(),
        event_bus=EventBus(), settings=SimpleNamespace(home_dir=tmp_path),
    ))
    marker = w.state.parent / ".sau_window_login_confirmed"
    res = asyncio.run(run_account_check(app, "acc_1", online=True))
    assert res.inconclusive and res.health_status == "ok"

    import os

    os.utime(marker, (0, 0))
    res = asyncio.run(run_account_check(app, "acc_1", online=True))
    assert res.health_status == "auth_required"
