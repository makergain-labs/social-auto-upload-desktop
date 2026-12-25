from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sadou.adapters.base import EventCallback, RunnerResult
from sadou.app import create_app
from sadou.browser import check_chrome_profile_compatibility, read_chromium_singleton_pid
from sadou.config import Settings
from sadou.protocol import (
    RunnerRequest,
    make_receipt_event,
    make_waiting_human_event,
)
from sadou.security import generate_token
from sadou.service import ControlPlaneService
from sadou.upstream_bridge import VENDORED_SAU_DIR


def _load_browser_hook(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from utils import browser_hook

    return browser_hook


def test_persistent_browser_proxy_migrates_cookies_and_releases_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bh = _load_browser_hook(monkeypatch, tmp_path)
    user_data = tmp_path / "browser_profile"
    state_file = tmp_path / "storage_state.json"
    state_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "sessionid",
                        "value": "abc123",
                        "domain": ".douyin.com",
                        "path": "/",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    fake_chrome = tmp_path / "chrome"
    fake_chrome.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("SAU_CHROME_EXECUTABLE", str(fake_chrome))
    monkeypatch.setenv("SAU_BROWSER_USER_DATA_DIR", str(user_data))

    calls: dict[str, Any] = {"persistent": [], "launch": [], "added_cookies": []}

    class _FakePage:
        url = "about:blank"

        def is_closed(self) -> bool:
            return False

    class _FakeCtx:
        def __init__(self) -> None:
            self.pages = [_FakePage()]
            self._cookies: list[dict[str, Any]] = []
            self.closed = False

        async def cookies(self) -> list[dict[str, Any]]:
            return list(self._cookies)

        async def add_cookies(self, items: list[dict[str, Any]]) -> None:
            self._cookies.extend(items)
            calls["added_cookies"].extend(items)

        async def new_page(self) -> _FakePage:
            p = _FakePage()
            self.pages.append(p)
            return p

        async def close(self) -> None:
            self.closed = True

    class _FakeBrowserType:
        name = "chromium"

        async def launch(self, *args, **kwargs):
            calls["launch"].append(dict(kwargs))
            return "ephemeral_browser"

        async def launch_persistent_context(self, user_data_dir, **kwargs):
            calls["persistent"].append((user_data_dir, dict(kwargs)))
            return _FakeCtx()

    fake_mod = type("FakeMod", (), {"BrowserType": _FakeBrowserType})
    orig_import = __import__

    def _patched_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "patchright.async_api":
            return fake_mod
        return orig_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr("builtins.__import__", _patched_import)
    bh._patch_browser_type_module("patchright.async_api", is_async=True)

    async def _exercise() -> None:
        bt = _FakeBrowserType()
        browser = await bt.launch(headless=False, channel="chromium")
        # Re-entrant launch while user_data_dir is reserved must fall back to ephemeral launch.
        nested = await bt.launch(headless=True, channel="chromium")
        assert nested == "ephemeral_browser"
        assert len(calls["launch"]) == 1
        assert calls["launch"][0]["executable_path"] == str(fake_chrome)
        assert "channel" not in calls["launch"][0]

        ctx = await browser.new_context(storage_state=str(state_file))
        assert len(calls["persistent"]) == 1
        pers_dir, pers_kwargs = calls["persistent"][0]
        assert Path(pers_dir) == user_data.resolve()
        assert "channel" not in pers_kwargs
        assert "storage_state" not in pers_kwargs
        assert pers_kwargs["executable_path"] == str(fake_chrome)
        assert len(calls["added_cookies"]) == 1
        assert calls["added_cookies"][0]["name"] == "sessionid"

        # First new_page() reuses the initial about:blank tab.
        p1 = await ctx.new_page()
        assert p1 is ctx._ctx.pages[0]

        await ctx.close()
        await browser.close()

        # After closing, the persistent dir lock must be released and reusable.
        browser2 = await bt.launch(headless=True)
        assert hasattr(browser2, "new_context")
        await browser2.close()

    asyncio.run(_exercise())


def test_resolve_login_wait_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bh = _load_browser_hook(monkeypatch, tmp_path)
    monkeypatch.setenv("SAU_LOGIN_TIMEOUT_SECONDS", "1200")
    poll, checks = bh.resolve_login_wait_budget(2, 60)
    assert poll == 2
    assert checks == 600


def test_clear_account_session_removes_browser_profile_dir(tmp_path: Path) -> None:
    from sadou.db import Database

    settings = Settings(home_dir=tmp_path / "sau", port=17899)
    db = Database(settings.db_path)
    db.init_schema()
    try:
        svc = ControlPlaneService(db, settings.profiles_dir)
        acc = svc.create_account(platform="douyin", display_name="抖音测试")
        pdir = Path(acc["profile_dir"])
        (pdir / "storage_state.json").write_text("{}", encoding="utf-8")
        bp = pdir / "browser_profile" / "Default"
        bp.mkdir(parents=True)
        (bp / "Cookies").write_bytes(b"sqlite")

        res = svc.clear_account_session(acc["id"])
        assert "storage_state.json" in res["removed_files"]
        assert "browser_profile" in res["removed_files"]
        assert not (pdir / "browser_profile").exists()
        assert not (pdir / "storage_state.json").exists()
    finally:
        db.close()


def test_singleton_pid_and_chrome_profile_compat(tmp_path: Path) -> None:
    pdir = tmp_path / "bp"
    pdir.mkdir()
    assert read_chromium_singleton_pid(pdir) is None
    # Non-existent Chrome path safely returns None/no-op.
    check_chrome_profile_compatibility(None, pdir)


class _FakeAsyncLoginAdapter:
    def __init__(self, *, wait_cancel: bool = False) -> None:
        self.wait_cancel = wait_cancel
        self.calls: list[RunnerRequest] = []

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        self.calls.append(request)
        await on_event(make_waiting_human_event("qr_login", "请在弹出窗口扫码"))
        if self.wait_cancel and cancel_event is not None:
            await cancel_event.wait()
            return RunnerResult(exit_code=130, saw_receipt=False, saw_error=False, cancelled=True)
        await asyncio.sleep(0.05)
        await on_event(make_receipt_event(status="success", message="模拟扫码登录成功"))
        return RunnerResult(exit_code=0, saw_receipt=True, saw_error=False, cancelled=False)


def test_async_login_session_lifecycle_and_cancel(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17892)
    token = generate_token()
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(settings, token=token, bound_port=17892, enable_scheduler=False)

    with TestClient(app, base_url="http://127.0.0.1:17892") as client:
        fake = _FakeAsyncLoginAdapter(wait_cancel=False)
        app.state.login_sessions._adapter = fake

        acc_resp = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "异步测试号"},
        )
        assert acc_resp.status_code == 201
        acc_id = acc_resp.json()["id"]

        start = client.post(f"/api/v1/accounts/{acc_id}/login/start", headers=headers)
        assert start.status_code == 200
        start_data = start.json()
        assert start_data["status"] in {"starting", "waiting_human", "verifying", "succeeded"}

        # Wait for background completion.
        final = start_data
        for _ in range(40):
            st = client.get(f"/api/v1/accounts/{acc_id}/login/status", headers=headers)
            assert st.status_code == 200
            final = st.json()
            if final["status"] == "succeeded":
                break
            time.sleep(0.05)
        assert final["status"] == "succeeded"
        assert final["health_status"] == "ok"

        sessions = client.get("/api/v1/accounts/login-sessions", headers=headers)
        assert sessions.status_code == 200
        assert any(s["account_id"] == acc_id for s in sessions.json())

        # Verify cancel flow and session reuse.
        cancel_adapter = _FakeAsyncLoginAdapter(wait_cancel=True)
        app.state.login_sessions._adapter = cancel_adapter
        s1 = client.post(f"/api/v1/accounts/{acc_id}/login/start", headers=headers).json()
        s2 = client.post(f"/api/v1/accounts/{acc_id}/login/start", headers=headers).json()
        assert s1["session_id"] == s2["session_id"]
        assert len(cancel_adapter.calls) == 1

        cancelled = client.post(
            f"/api/v1/accounts/{acc_id}/login/cancel",
            headers=headers,
            json={"session_id": s1["session_id"]},
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"


def test_stealth_js_skipped_under_patchright_and_opt_in_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from utils import base_social_media

    class _FakePatchrightCtx:
        __module__ = "patchright._impl._browser_context"

        def __init__(self) -> None:
            self.scripts: list[Any] = []

        async def add_init_script(self, **kwargs: Any) -> None:
            self.scripts.append(kwargs)

    # Default (unset): Patchright context skips stealth.min.js injection.
    monkeypatch.delenv("SAU_ENABLE_STEALTH_JS", raising=False)
    ctx1 = _FakePatchrightCtx()
    asyncio.run(base_social_media.set_init_script(ctx1))
    assert ctx1.scripts == []

    # Explicit disable: skips injection.
    monkeypatch.setenv("SAU_ENABLE_STEALTH_JS", "0")
    ctx2 = _FakePatchrightCtx()
    asyncio.run(base_social_media.set_init_script(ctx2))
    assert ctx2.scripts == []

    # Explicit opt-in: injects stealth.min.js.
    monkeypatch.setenv("SAU_ENABLE_STEALTH_JS", "1")
    ctx3 = _FakePatchrightCtx()
    asyncio.run(base_social_media.set_init_script(ctx3))
    assert len(ctx3.scripts) == 1
    assert str(ctx3.scripts[0]["path"]).endswith("stealth.min.js")


def test_login_qrcode_emits_inline_data_url_and_deduplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    monkeypatch.setenv("SAU_DESKTOP_EVENTS", "1")
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from utils import login_qrcode

    png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    data_url = f"data:image/png;base64,{png_b64}"
    out_path = tmp_path / "dy_qr.png"
    login_qrcode.save_data_url_image(data_url, out_path)
    assert out_path.is_file()

    # Calling emit again with the same image_path (no data_url) must deduplicate.
    login_qrcode.emit_desktop_qrcode(image_path=out_path)
    captured = [line for line in capsys.readouterr().out.splitlines() if line.startswith("@@SAU_EVENT@@ ")]
    assert len(captured) == 1
    payload = json.loads(captured[0][len("@@SAU_EVENT@@ ") :])
    assert payload["event"] == "waiting_human"
    assert payload["qr_data_url"] == data_url


def test_clean_native_login_and_qr_transcript_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sadou.browser import BrowserInfo
    from sadou.login_sessions import _format_transcript

    # Raw base64 QR data URL must never leak into persisted log transcripts.
    transcript = _format_transcript(
        [
            {
                "event": "waiting_human",
                "reason": "qr_login",
                "message": "请扫码",
                "qr_data_url": "data:image/png;base64,SUPER_LONG_BASE64_PAYLOAD",
            }
        ]
    )
    assert "[QR_IMAGE]" in transcript
    assert "SUPER_LONG_BASE64_PAYLOAD" not in transcript

    settings = Settings(home_dir=tmp_path / "sau", port=17893)
    token = generate_token()
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(settings, token=token, bound_port=17893, enable_scheduler=False)

    launched_args: list[list[str]] = []

    class _FakeProc:
        pid = 999999

        def __init__(self) -> None:
            self._rc: int | None = None

        def poll(self):
            return self._rc

        def terminate(self):
            self._rc = 0

        def wait(self, timeout=None):
            self._rc = 0
            return 0

        def kill(self):
            self._rc = -9

    class _VerifyAdapter:
        def __init__(self) -> None:
            self.actions: list[str] = []

        async def run(
            self,
            request: RunnerRequest,
            on_event: EventCallback,
            *,
            cancel_event: asyncio.Event | None = None,
        ) -> RunnerResult:
            self.actions.append(request.action)
            if request.action == "verify_clean_login":
                vpath = Path(request.profile_dir) / ".sau_verified_identity.json"
                vpath.write_text(
                    json.dumps({"platform": "youtube", "platform_uid": "yt_channel:UC12345678"}),
                    encoding="utf-8",
                )
                await on_event(make_receipt_event(status="success", message="youtube 核验通过"))
                return RunnerResult(exit_code=0, saw_receipt=True, saw_error=False)
            await on_event(
                make_waiting_human_event(
                    "qr_login",
                    "请扫码",
                    qr_data_url="data:image/png;base64,AAAA",
                )
            )
            await asyncio.sleep(0.05)
            await on_event(make_receipt_event(status="success", message="扫码成功"))
            return RunnerResult(exit_code=0, saw_receipt=True, saw_error=False)

    monkeypatch.setattr(
        "sadou.login_sessions.detect_preferred_browser",
        lambda: BrowserInfo(kind="chrome", name="Google Chrome", executable_path="/fake/chrome"),
    )

    with TestClient(app, base_url="http://127.0.0.1:17893") as client:
        fake_adapter = _VerifyAdapter()
        app.state.login_sessions._adapter = fake_adapter
        launched_procs: list[_FakeProc] = []

        def _spawn_fake(args):
            launched_args.append(list(args))
            proc = _FakeProc()
            launched_procs.append(proc)
            return proc

        monkeypatch.setattr(
            app.state.login_sessions,
            "_launch_clean_chrome_process",
            _spawn_fake,
        )

        # 1) Overseas YouTube uses zero-CDP clean_native login.
        yt = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "youtube", "display_name": "YT测试"},
        ).json()
        start_yt = client.post(f"/api/v1/accounts/{yt['id']}/login/start", headers=headers)
        assert start_yt.status_code == 200
        assert start_yt.json()["login_mode"] == "clean_native"

        # Wait until waiting_human with can_complete=True.
        for _ in range(30):
            st = client.get(f"/api/v1/accounts/{yt['id']}/login/status", headers=headers).json()
            if st["status"] == "waiting_human":
                break
            time.sleep(0.03)
        assert st["can_complete"] is (os.name != "nt")
        assert launched_args
        assert not any("remote-debugging-port" in a for a in launched_args[0])
        assert any(a.startswith("--user-data-dir=") for a in launched_args[0])

        # Missing session_id rejected when session is active.
        assert client.post(f"/api/v1/accounts/{yt['id']}/login/complete", headers=headers).status_code == 400
        complete_resp = client.post(
            f"/api/v1/accounts/{yt['id']}/login/complete",
            headers=headers,
            json={"session_id": st["session_id"]},
        )
        if os.name == "nt":
            # Windows returns 200 keeping waiting_human; simulate the user closing the browser.
            assert complete_resp.status_code == 200
            assert complete_resp.json()["status"] == "waiting_human"
            launched_procs[-1].terminate()
        final_yt = st
        for _ in range(40):
            final_yt = client.get(f"/api/v1/accounts/{yt['id']}/login/status", headers=headers).json()
            if final_yt["status"] == "succeeded":
                break
            time.sleep(0.05)
        assert final_yt["status"] == "succeeded"
        assert final_yt["health_status"] == "ok"
        assert "verify_clean_login" in fake_adapter.actions

        # 2) Domestic Douyin streams inline QR data URL and clears it on completion.
        dy = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "DY二维码测试"},
        ).json()
        client.post(f"/api/v1/accounts/{dy['id']}/login/start", headers=headers)
        final_dy = {}
        for _ in range(40):
            final_dy = client.get(f"/api/v1/accounts/{dy['id']}/login/status", headers=headers).json()
            if final_dy["status"] == "succeeded":
                break
            time.sleep(0.05)
        assert final_dy["status"] == "succeeded"
        assert final_dy["qr_data_url"] is None


def test_a1_unique_profile_dirs_no_case_collision_or_delete_reuse(tmp_path: Path) -> None:
    from sadou.db import Database

    settings = Settings(home_dir=tmp_path / "sau", port=17901)
    db = Database(settings.db_path)
    db.init_schema()
    try:
        svc = ControlPlaneService(db, settings.profiles_dir)
        a1 = svc.create_account(platform="douyin", display_name="A1", account_id="SampleA")
        a2 = svc.create_account(platform="douyin", display_name="A2", account_id="samplea")
        p1 = Path(a1["profile_dir"])
        p2 = Path(a2["profile_dir"])
        assert not p1.samefile(p2)

        marker = p1 / "browser_profile" / "old_session.txt"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("secret-from-old-account", encoding="utf-8")

        svc.delete_account("SampleA")
        recreated = svc.create_account(platform="douyin", display_name="A1-new", account_id="SampleA")
        p_new = Path(recreated["profile_dir"])
        assert p_new != p1
        assert not (p_new / "browser_profile" / "old_session.txt").exists()

        # Startup conflict audit pauses legacy accounts sharing the same physical dir.
        shared = settings.profiles_dir / "shared_legacy"
        shared.mkdir(parents=True, exist_ok=True)
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO accounts (id, platform, display_name, profile_dir, health_status, created_at) "
                "VALUES ('leg1', 'douyin', 'Legacy1', ?, 'ok', '2026-01-01T00:00:00+00:00')",
                (str(shared),),
            )
            conn.execute(
                "INSERT INTO accounts (id, platform, display_name, profile_dir, health_status, created_at) "
                "VALUES ('leg2', 'douyin', 'Legacy2', ?, 'ok', '2026-01-01T00:00:00+00:00')",
                (str(shared),),
            )
        conflicts = svc.audit_profile_dir_conflicts()
        assert len(conflicts) == 1
        assert set(conflicts[0]["account_ids"]) == {"leg1", "leg2"}
        assert svc.get_account("leg1")["health_status"] == "auth_required"
        assert svc.get_account("leg2")["health_status"] == "auth_required"
    finally:
        db.close()


def test_a2_account_lock_blocks_clear_delete_and_check_during_login(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17902)
    token = generate_token()
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(settings, token=token, bound_port=17902, enable_scheduler=False)

    with TestClient(app, base_url="http://127.0.0.1:17902") as client:
        hold_adapter = _FakeAsyncLoginAdapter(wait_cancel=True)
        app.state.login_sessions._adapter = hold_adapter
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "互斥测试"},
        ).json()
        acc_id = acc["id"]

        started = client.post(f"/api/v1/accounts/{acc_id}/login/start", headers=headers).json()
        assert client.post(f"/api/v1/accounts/{acc_id}/clear-session", headers=headers).status_code == 409
        assert client.delete(f"/api/v1/accounts/{acc_id}", headers=headers).status_code == 409
        assert client.post(f"/api/v1/accounts/{acc_id}/check", headers=headers).status_code == 409
        assert client.post(f"/api/v1/accounts/{acc_id}/login/cancel", headers=headers).status_code == 400

        cancelled = client.post(
            f"/api/v1/accounts/{acc_id}/login/cancel",
            headers=headers,
            json={"session_id": started["session_id"]},
        )
        assert cancelled.status_code == 200
        # After cancellation completes and lease releases, clear-session succeeds.
        assert client.post(f"/api/v1/accounts/{acc_id}/clear-session", headers=headers).status_code == 200


def test_a3_terminal_qr_suppressed_and_auth_screenshots_excluded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from datetime import datetime, timezone
    from sadou.db import Database
    from sadou.logging_store import export_logs_zip

    monkeypatch.setenv("SAU_DESKTOP_EVENTS", "1")
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from utils import failure_capture, login_qrcode

    login_qrcode.print_terminal_qrcode("https://example.com/qr", tmp_path / "q.png", "抖音APP")
    assert capsys.readouterr().out == ""

    assert failure_capture._is_sensitive_auth_url("https://accounts.google.com/signin/v2")
    assert failure_capture._is_sensitive_auth_url("https://www.instagram.com/challenge/123")
    assert failure_capture._is_sensitive_auth_url("https://open.weixin.qq.com/connect/qrconnect")
    assert not failure_capture._is_sensitive_auth_url("https://creator.douyin.com/creator-micro/content/upload")

    settings = Settings(home_dir=tmp_path / "sau", port=17903)
    db = Database(settings.db_path)
    db.init_schema()
    try:
        failures_dir = settings.logs_dir / "failures"
        failures_dir.mkdir(parents=True, exist_ok=True)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        login_stem = f"{today}_120000_douyin_login_account"
        check_stem = f"{today}_120000_douyin_check_account"
        pub_stem = f"{today}_120000_douyin_publish_video"
        otp_stem = f"{today}_120001_douyin_publish_video"
        (failures_dir / f"{login_stem}_p0.png").write_bytes(b"PNG-LOGIN")
        (failures_dir / f"{login_stem}.json").write_text(
            json.dumps({"action": "login_account", "pages": [{"text_snippet": "SECRET_PHONE_BODY"}]}),
            encoding="utf-8",
        )
        (failures_dir / f"{check_stem}_p0.png").write_bytes(b"PNG-CHECK-QR")
        (failures_dir / f"{check_stem}.json").write_text(
            json.dumps({
                "action": "check_account",
                "pages": [{"url": "https://channels.weixin.qq.com/login.html", "text_snippet": "AUTH_BODY"}],
            }),
            encoding="utf-8",
        )
        (failures_dir / f"{pub_stem}_p0.png").write_bytes(b"PNG-PUB")
        (failures_dir / f"{pub_stem}_p1.png").write_bytes(b"PNG-PUB-UNREF")
        (failures_dir / f"{pub_stem}.json").write_text(
            json.dumps({
                "action": "publish_video",
                "pages": [
                    {
                        "url": "https://creator.douyin.com/creator-micro/content/upload",
                        "text_snippet": "ok",
                        "screenshot": f"{pub_stem}_p0.png",
                    }
                ],
            }),
            encoding="utf-8",
        )
        (failures_dir / f"{otp_stem}_p0.png").write_bytes(b"PNG-OTP")
        (failures_dir / f"{otp_stem}.json").write_text(
            json.dumps({
                "action": "publish_video",
                "pages": [
                    {
                        "url": "https://creator.douyin.com/creator-micro/content/upload",
                        "text_snippet": "one-time code 123456",
                        "screenshot": f"{otp_stem}_p0.png",
                    }
                ],
            }),
            encoding="utf-8",
        )
        zip_bytes = export_logs_zip(settings.logs_dir, db)
        import io, zipfile

        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = set(zf.namelist())
            check_json = zf.read(f"failures/{check_stem}.json").decode("utf-8")
            otp_json = zf.read(f"failures/{otp_stem}.json").decode("utf-8")
        assert f"failures/{login_stem}_p0.png" not in names
        assert f"failures/{login_stem}.json" not in names
        assert f"failures/{check_stem}_p0.png" not in names
        assert f"failures/{pub_stem}_p1.png" not in names
        assert f"failures/{otp_stem}_p0.png" not in names
        assert "AUTH_BODY" not in check_json
        assert "123456" not in otp_json
        assert f"failures/{pub_stem}_p0.png" in names
    finally:
        db.close()


def test_b1_b2_auth_proxy_rejected_and_strict_clean_login_verify(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sadou.login_sessions import validate_clean_native_proxy
    from sadou.sau_runner import _evaluate_clean_login_auth

    with pytest.raises(ValueError, match="用户名/密码"):
        validate_clean_native_proxy("http://user:pass@127.0.0.1:7890")
    assert validate_clean_native_proxy("http://127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert validate_clean_native_proxy(None) is None

    # Challenge / checkpoint / Studio root with SID only must NEVER pass!
    ok_fb, _ = _evaluate_clean_login_auth(
        "facebook-page", "https://www.facebook.com/checkpoint/123/", {"c_user", "xs"},
        page_signals={"has_business_nav": True},
    )
    assert not ok_fb
    ok_ig, _ = _evaluate_clean_login_auth(
        "instagram", "https://www.instagram.com/challenge/abc/", {"ds_user_id", "sessionid"},
        page_signals={"has_business_nav": True},
    )
    assert not ok_ig
    ok_yt_root, _ = _evaluate_clean_login_auth(
        "youtube", "https://studio.youtube.com/", {"SID"},
    )
    assert not ok_yt_root
    ok_yt_ch, _ = _evaluate_clean_login_auth(
        "youtube", "https://studio.youtube.com/channel/UC12345678", {"SID"},
        page_signals={"has_business_nav": True},
    )
    assert ok_yt_ch
    ok_yt_404, _ = _evaluate_clean_login_auth(
        "youtube", "https://studio.youtube.com/channel/UC12345678/404", {"SID"},
        page_signals={"has_business_nav": False},
    )
    assert not ok_yt_404
    ok_not_ig, _ = _evaluate_clean_login_auth(
        "instagram", "https://notinstagram.com/", {"ds_user_id", "sessionid"},
        page_signals={"has_business_nav": True},
    )
    assert not ok_not_ig
    ok_fb_dup_asset, _ = _evaluate_clean_login_auth(
        "facebook-page", "https://business.facebook.com/latest/home?asset_id=111&asset_id=222", {"c_user", "xs"},
        page_signals={"has_business_nav": True},
    )
    assert not ok_fb_dup_asset
    for bad_yt_url, bad_cookies in (
        ("https://studio.youtube.com/?next=/channel/UC12345678", {"SID"}),
        ("https://www.youtube.com/channel/UC12345678", {"SID"}),
        ("https://studio.youtube.com/channel/", {"SID"}),
        ("https://studio.youtube.com/channel/UC12345678", set()),
    ):
        bad_ok, _ = _evaluate_clean_login_auth("youtube", bad_yt_url, bad_cookies)
        assert not bad_ok, bad_yt_url
    ok_fb_no_asset, _ = _evaluate_clean_login_auth(
        "facebook-page", "https://business.facebook.com/latest/home", {"c_user", "xs"},
        page_signals={"has_business_nav": True},
    )
    assert not ok_fb_no_asset
    ok_fb_biz, _ = _evaluate_clean_login_auth(
        "facebook-page", "https://business.facebook.com/latest/home?asset_id=123456", {"c_user", "xs"},
        page_signals={"has_business_nav": True},
    )
    assert ok_fb_biz


def test_b2_identity_uid_change_pauses_jobs_instead_of_overwriting(tmp_path: Path) -> None:
    from sadou.db import Database

    settings = Settings(home_dir=tmp_path / "sau", port=17904)
    db = Database(settings.db_path)
    db.init_schema()
    try:
        svc = ControlPlaneService(db, settings.profiles_dir)
        acc = svc.create_account(platform="douyin", display_name="原号")
        with db.transaction() as conn:
            conn.execute(
                "UPDATE accounts SET platform_uid = 'UID_OLD', health_status = 'ok' WHERE id = ?",
                (acc["id"],),
            )
            conn.execute(
                "INSERT INTO publish_batches (id, title_hint, video_path, video_sha256, cover_map_json, ai_declaration, created_at) "
                "VALUES ('b1', 't', '', '', '{}', 0, '2026-01-01T00:00:00+00:00')"
            )
            conn.execute(
                "INSERT INTO publish_jobs (id, batch_id, account_id, platform, payload_json, status, paused, idempotency_key, clicked_publish, created_at, updated_at) "
                "VALUES ('j1', 'b1', ?, 'douyin', '{}', 'queued', 0, 'idem1', 0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                (acc["id"],),
            )
        state = Path(acc["profile_dir"]) / "storage_state.json"
        state.write_text(
            json.dumps({"cookies": [{"name": "uid_tt", "value": "UID_NEW", "domain": ".douyin.com"}]}),
            encoding="utf-8",
        )
        res = svc.check_identity_change_and_apply(acc["id"])
        assert res["ok"] is False
        assert res["identity_changed"] is True
        assert svc.get_account(acc["id"])["platform_uid"] == "UID_OLD"
        assert svc.get_account(acc["id"])["health_status"] == "auth_required"
        with db.read() as conn:
            paused = conn.execute("SELECT paused FROM publish_jobs WHERE id = 'j1'").fetchone()["paused"]
        assert paused == 1
    finally:
        db.close()


def test_b4_sau_adapter_streams_large_qr_events_without_64k_crash(tmp_path: Path) -> None:
    import base64
    from sadou.adapters.sau_adapter import SauAdapter

    script = tmp_path / "emit_qr.py"
    script.write_text(
        "import base64, json, sys\n"
        "for kb in (32, 48, 50, 256):\n"
        "    b64 = base64.b64encode(b'X' * (kb * 1024)).decode('ascii')\n"
        "    evt = {'event': 'waiting_human', 'reason': 'qr_login', 'message': f'{kb}KiB', 'qr_data_url': 'data:image/png;base64,' + b64}\n"
        "    sys.stdout.write(json.dumps(evt) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    adapter = SauAdapter(runner_command=[sys.executable, str(script)])
    received: list[str] = []

    async def _on_evt(evt) -> None:
        if evt.event == "waiting_human" and evt.qr_data_url:
            received.append(evt.message or "")

    res = asyncio.run(
        adapter.run(
            RunnerRequest(action="login_account", platform="douyin", profile_dir=str(tmp_path)),
            _on_evt,
        )
    )
    assert res.exit_code == 0
    assert received == ["32KiB", "48KiB", "50KiB", "256KiB"]

    # Over-limit (257 KiB) gracefully skips emitting without raising.
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from utils import login_qrcode

    big_url = "data:image/png;base64," + base64.b64encode(b"Y" * (257 * 1024)).decode("ascii")
    login_qrcode.emit_desktop_qrcode(data_url=big_url)


def test_b6_secondary_context_is_isolated_ephemeral_and_migration_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bh = _load_browser_hook(monkeypatch, tmp_path)
    user_data = tmp_path / "bp_b6"
    state_file = tmp_path / "storage_state.json"
    state_file.write_text(
        json.dumps({"cookies": [{"name": "sid", "value": "v1", "domain": ".example.com", "path": "/"}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("SAU_BROWSER_USER_DATA_DIR", str(user_data))

    events: list[str] = []

    class _FakeCtx:
        def __init__(self, name: str) -> None:
            self.name = name
            self.pages = []
            self.cookies_list: list[dict[str, Any]] = []
            self.closed = False

        async def cookies(self):
            return list(self.cookies_list)

        async def add_cookies(self, items):
            self.cookies_list.extend(items)
            events.append(f"add_cookies:{self.name}")

        async def close(self):
            self.closed = True
            events.append(f"close_ctx:{self.name}")

    class _FakeEphemeralBrowser:
        async def new_context(self, **kwargs):
            return _FakeCtx("anon")

        async def close(self):
            events.append("close_browser:anon")

    async def _orig_launch(bt, *args, **kwargs):
        events.append("orig_launch")
        return _FakeEphemeralBrowser()

    async def _orig_launch_persistent(bt, udir, **kwargs):
        events.append("orig_launch_persistent")
        return _FakeCtx("primary")

    proxy = bh._PersistentBrowserProxy(
        browser_type=object(),
        orig_launch=_orig_launch,
        orig_launch_persistent=_orig_launch_persistent,
        norm_dir=bh._reserve_persistent_dir(str(user_data)),
        launch_kwargs={},
    )

    async def _run() -> None:
        primary = await proxy.new_context(storage_state=str(state_file))
        anon = await proxy.new_context()
        assert primary is not anon
        assert (user_data / ".sau_cookie_migrated.json").is_file()
        await anon.close()
        assert "close_ctx:anon" in events
        assert "close_browser:anon" in events
        assert "close_ctx:primary" not in events
        await proxy.close()
        assert "close_ctx:primary" in events

    asyncio.run(_run())




def test_round1_blocker01_shared_profile_blocked_at_every_gate(tmp_path: Path) -> None:
    from sadou.db import Database
    from sadou.events import EventBus
    from sadou.login_sessions import LoginSessionManager
    from sadou.adapters.sau_adapter import SauAdapter

    settings = Settings(home_dir=tmp_path / "sau", port=17910)
    db = Database(settings.db_path)
    db.init_schema()
    try:
        svc = ControlPlaneService(db, settings.profiles_dir)
        shared = settings.profiles_dir / "shared_legacy"
        shared.mkdir(parents=True, exist_ok=True)
        with db.transaction() as conn:
            for aid, name in (("s1", "旧号1"), ("s2", "旧号2")):
                conn.execute(
                    "INSERT INTO accounts (id, platform, display_name, profile_dir, health_status, created_at) "
                    "VALUES (?, 'douyin', ?, ?, 'ok', '2026-01-01T00:00:00+00:00')",
                    (aid, name, str(shared)),
                )
            conn.execute(
                "INSERT INTO publish_batches (id, title_hint, video_path, video_sha256, cover_map_json, ai_declaration, created_at) "
                "VALUES ('b1', 't', '', '', '{}', 0, '2026-01-01T00:00:00+00:00')"
            )
            conn.execute(
                "INSERT INTO publish_jobs (id, batch_id, account_id, platform, payload_json, status, paused, idempotency_key, clicked_publish, created_at, updated_at) "
                "VALUES ('j1', 'b1', 's1', 'douyin', '{}', 'queued', 1, 'idem_s1', 0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
            )

        conflicts = svc.audit_profile_dir_conflicts()
        assert len(conflicts) == 1
        with pytest.raises(ValueError, match="共用同一本地 Profile"):
            svc.resume_job("j1")
        with pytest.raises(ValueError, match="共用同一本地 Profile"):
            svc.clear_account_session("s1")
        with db.transaction() as conn:
            conn.execute("UPDATE publish_jobs SET paused = 0 WHERE id = 'j1'")
        claimed = svc.claim_queued_job(
            "j1",
            lease_until="2026-12-31T00:00:00+00:00",
            expected_scheduled_at=None,
            expected_publish_mode="automatic",
            log_message="try claim",
        )
        assert claimed is None
        with db.read() as conn:
            jrow = conn.execute("SELECT status, paused FROM publish_jobs WHERE id = 'j1'").fetchone()
        assert jrow["status"] == "queued"
        assert jrow["paused"] == 1

        mgr = LoginSessionManager(service=svc, adapter=SauAdapter(), event_bus=EventBus())
        started = mgr.start("s1")
        assert started["status"] == "failed"
        assert started["error_code"] == "platform_risk"
    finally:
        db.close()


def test_round1_blocker02_login_freezes_account_and_pauses_jobs_until_verified(tmp_path: Path) -> None:
    from sadou.db import Database
    from sadou.events import EventBus
    from sadou.login_sessions import LoginSessionManager

    settings = Settings(home_dir=tmp_path / "sau", port=17911)
    db = Database(settings.db_path)
    db.init_schema()
    try:
        svc = ControlPlaneService(db, settings.profiles_dir)
        acc = svc.create_account(platform="douyin", display_name="冻结测试")
        with db.transaction() as conn:
            conn.execute(
                "UPDATE accounts SET platform_uid = 'UID_A', health_status = 'ok' WHERE id = ?",
                (acc["id"],),
            )
            conn.execute(
                "INSERT INTO publish_batches (id, title_hint, video_path, video_sha256, cover_map_json, ai_declaration, created_at) "
                "VALUES ('b1', 't', '', '', '{}', 0, '2026-01-01T00:00:00+00:00')"
            )
            conn.execute(
                "INSERT INTO publish_jobs (id, batch_id, account_id, platform, payload_json, status, paused, idempotency_key, clicked_publish, created_at, updated_at) "
                "VALUES ('j_ok', 'b1', ?, 'douyin', '{}', 'queued', 0, 'idem_ok', 0, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                (acc["id"],),
            )
        state = Path(acc["profile_dir"]) / "storage_state.json"
        state.write_text(
            json.dumps({"cookies": [{"name": "uid_tt", "value": "UID_A", "domain": ".douyin.com"}]}),
            encoding="utf-8",
        )

        # 1) Cancel keeps account auth_required and queued job paused.
        mgr = LoginSessionManager(service=svc, adapter=_FakeAsyncLoginAdapter(wait_cancel=True), event_bus=EventBus())

        async def _run_cancel() -> None:
            st = mgr.start(acc["id"])
            await asyncio.sleep(0.05)
            assert svc.get_account(acc["id"])["health_status"] == "auth_required"
            with db.read() as conn:
                assert conn.execute("SELECT paused FROM publish_jobs WHERE id = 'j_ok'").fetchone()["paused"] == 1
            await mgr.cancel(acc["id"], session_id=st["session_id"])

        asyncio.run(_run_cancel())
        assert svc.get_account(acc["id"])["health_status"] == "auth_required"
        with db.read() as conn:
            assert conn.execute("SELECT paused FROM publish_jobs WHERE id = 'j_ok'").fetchone()["paused"] == 1

        # 2) Verified same-UID login restores health_status='ok' and resumes paused job.
        class _OkQrAdapter:
            async def run(self, request, on_event, *, cancel_event=None):
                await on_event(make_waiting_human_event("qr_login", "scan", qr_data_url="data:image/png;base64,AAAA"))
                await on_event(make_receipt_event(status="success", message="ok"))
                return RunnerResult(exit_code=0, saw_receipt=True, saw_error=False)

        mgr_ok = LoginSessionManager(service=svc, adapter=_OkQrAdapter(), event_bus=EventBus())

        async def _run_ok() -> None:
            with db.transaction() as conn:
                conn.execute("UPDATE publish_jobs SET paused = 0 WHERE id = 'j_ok'")
            mgr_ok.start(acc["id"])
            session = mgr_ok._sessions[acc["id"]]
            assert session._task is not None
            await session._task
            assert session.status == "succeeded"
            # MEDIUM 32: raw QR data URL must be stripped from stored _events.
            assert all("qr_data_url" not in evt for evt in session._events)

        asyncio.run(_run_ok())
        assert svc.get_account(acc["id"])["health_status"] == "ok"
        with db.read() as conn:
            assert conn.execute("SELECT paused FROM publish_jobs WHERE id = 'j_ok'").fetchone()["paused"] == 0
    finally:
        db.close()


def test_round1_blocker03_missing_uid_and_silent_overwrite_blocked(tmp_path: Path) -> None:
    from sadou.db import Database

    settings = Settings(home_dir=tmp_path / "sau", port=17912)
    db = Database(settings.db_path)
    db.init_schema()
    try:
        svc = ControlPlaneService(db, settings.profiles_dir)
        yt = svc.create_account(platform="youtube", display_name="YT绑定")
        with db.transaction() as conn:
            conn.execute(
                "UPDATE accounts SET platform_uid = 'yt_channel:UC_OLD1234', health_status = 'ok' WHERE id = ?",
                (yt["id"],),
            )
        # Only generic SID cookie present — must NOT count as verified YouTube channel!
        (Path(yt["profile_dir"]) / "storage_state.json").write_text(
            json.dumps({"cookies": [{"name": "SID", "value": "sid123", "domain": ".google.com"}]}),
            encoding="utf-8",
        )
        res = svc.check_identity_change_and_apply(yt["id"])
        assert res["ok"] is False
        assert res["identity_unverified"] is True
        assert svc.get_account(yt["id"])["health_status"] == "auth_required"

        # Writing different verified channel ID bound to storage_state hash blocks overwrite.
        import hashlib
        state_sha = hashlib.sha256((Path(yt["profile_dir"]) / "storage_state.json").read_bytes()).hexdigest()
        (Path(yt["profile_dir"]) / ".sau_verified_identity.json").write_text(
            json.dumps({
                "platform": "youtube",
                "platform_uid": "yt_channel:UC_NEW5678",
                "storage_state_sha256": state_sha,
            }),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="身份变化"):
            svc.verify_account_identity(yt["id"])
        assert svc.get_account(yt["id"])["platform_uid"] == "yt_channel:UC_OLD1234"
    finally:
        db.close()


def test_round1_high07_09_11_13_15_and_medium_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64
    from sadou.account_locks import AccountLockManager
    from sadou.browser import BrowserInfo
    from sadou.db import Database
    from sadou.events import EventBus
    from sadou.login_sessions import (
        LoginSessionManager,
        _terminate_native_chrome,
        validate_clean_native_proxy,
    )
    from sadou.protocol import make_error_event, parse_runner_event
    from sadou.sau_runner import _parse_proxy_for_playwright
    from sadou.upstream_bridge import _build_env

    # IPv6 proxy formatting (HIGH 15 / MEDIUM 24)
    assert validate_clean_native_proxy("http://[::1]:7890") == "http://[::1]:7890"
    assert _parse_proxy_for_playwright("http://[::1]:7890") == {"server": "http://[::1]:7890"}
    monkeypatch.setenv("SAU_PROXY_URL", "http://127.0.0.1:9999")
    env_no_proxy = _build_env(
        RunnerRequest(action="check_account", platform="douyin", profile_dir=str(tmp_path / "p")),
        platform="douyin",
        headless=True,
    )
    assert "SAU_PROXY_URL" not in env_no_proxy

    # POSIX _terminate_native_chrome returns False if proc still alive (HIGH 09)
    class _StuckProc:
        pid = 888888
        def poll(self): return None
        def terminate(self): pass
        def wait(self, timeout=None): raise TimeoutError("stuck")
        def kill(self): pass

    if os.name != "nt":
        assert _terminate_native_chrome(_StuckProc(), tmp_path / "bp_stuck", graceful_timeout=0.05) is False

    # Clean-native init failure releases lease instead of permanently locking account (HIGH 07)
    settings = Settings(home_dir=tmp_path / "sau", port=17913)
    db = Database(settings.db_path)
    db.init_schema()
    try:
        svc = ControlPlaneService(db, settings.profiles_dir)
        locks = AccountLockManager()
        yt = svc.create_account(platform="youtube", display_name="YT权限")
        monkeypatch.setattr(
            "sadou.login_sessions.detect_preferred_browser",
            lambda: BrowserInfo(kind="chrome", name="Google Chrome", executable_path="/fake/chrome"),
        )
        mgr = LoginSessionManager(service=svc, adapter=_FakeAsyncLoginAdapter(), event_bus=EventBus(), account_locks=locks)
        monkeypatch.setattr(
            "sadou.login_sessions.build_clean_native_chrome_args",
            lambda *a, **kw: (_ for _ in ()).throw(PermissionError("denied")),
        )

        async def _run_init_fail() -> None:
            mgr.start(yt["id"])
            session = mgr._sessions[yt["id"]]
            assert session._task is not None
            await session._task
            assert session.status == "failed"
            assert not locks.is_busy(yt["profile_dir"])

        asyncio.run(_run_init_fail())

        # Restore build args and verify receipt followed by error yields failed (MEDIUM 21)
        monkeypatch.setattr(
            "sadou.login_sessions.build_clean_native_chrome_args",
            lambda exe, bp, url, proxy_url=None: [exe, f"--user-data-dir={bp}", url],
        )
        # Re-test receipt followed by error yields failed (MEDIUM 21)
        class _ReceiptThenErrorAdapter:
            async def run(self, request, on_event, *, cancel_event=None):
                await on_event(make_receipt_event(status="success", message="premature ok"))
                await on_event(make_error_event("engine_bug", "later error"))
                return RunnerResult(exit_code=1, saw_receipt=True, saw_error=True)

        dy = svc.create_account(platform="douyin", display_name="回执冲突")
        mgr2 = LoginSessionManager(service=svc, adapter=_ReceiptThenErrorAdapter(), event_bus=EventBus())

        async def _run_r2e() -> None:
            mgr2.start(dy["id"])
            s = mgr2._sessions[dy["id"]]
            assert s._task is not None
            await s._task
            assert s.status == "failed"

        asyncio.run(_run_r2e())

        # purge_account prevents recreated ID from inheriting old session (MEDIUM 17)
        mgr2.purge_account(dy["id"])
        assert mgr2.get(dy["id"])["status"] == "idle"
    finally:
        db.close()

    # failure_capture iframe qrconnect detection (HIGH 11)
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from utils import failure_capture

    class _FakeFrame:
        url = "https://open.weixin.qq.com/connect/qrconnect?appid=123"

    class _FakePage:
        url = "https://channels.weixin.qq.com/platform/home"
        frames = [_FakeFrame()]
        async def evaluate(self, _js): return False

    assert asyncio.run(failure_capture._is_sensitive_page(_FakePage(), _FakePage.url)) is True

    # 422 validation error drops raw secret input (HIGH 13)
    settings_api = Settings(home_dir=tmp_path / "sau_api", port=17914)
    token = generate_token()
    app = create_app(settings_api, token=token, bound_port=17914, enable_scheduler=False)
    with TestClient(app, base_url="http://127.0.0.1:17914") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers={"Authorization": f"Bearer {token}"},
            json={"platform": "x", "display_name": "XSecret"},
        ).json()
        resp = client.put(
            f"/api/v1/accounts/{acc['id']}/x-credentials",
            headers={"Authorization": f"Bearer {token}"},
            json={"oauth2_access_token": ["SYNTH_SECRET_TOKEN_XYZ"]},
        )
        assert resp.status_code == 422
        assert "SYNTH_SECRET_TOKEN_XYZ" not in resp.text
        logs = client.get("/api/v1/logs/system", headers={"Authorization": f"Bearer {token}"}).text
        assert "SYNTH_SECRET_TOKEN_XYZ" not in logs

    # Exact 256 KiB QR base64 boundary on receiver (MEDIUM 25)
    ok_256 = "data:image/png;base64," + base64.b64encode(b"A" * (256 * 1024)).decode("ascii")
    over_257 = "data:image/png;base64," + base64.b64encode(b"A" * (256 * 1024 + 1)).decode("ascii")
    e_ok = parse_runner_event(json.dumps({"event": "waiting_human", "reason": "qr_login", "message": "ok", "qr_data_url": ok_256}))
    e_over = parse_runner_event(json.dumps({"event": "waiting_human", "reason": "qr_login", "message": "over", "qr_data_url": over_257}))
    assert e_ok is not None and e_ok.qr_data_url == ok_256
    assert e_over is not None and e_over.qr_data_url is None

    # Cookie migration retries after transient failure (MEDIUM 31)
    bh = _load_browser_hook(monkeypatch, tmp_path)
    bp_mig = tmp_path / "bp_mig"
    bp_mig.mkdir(parents=True, exist_ok=True)
    attempts = {"n": 0}

    class _FlakyCtx:
        async def cookies(self): return []
        async def add_cookies(self, items):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("transient error")

    mig_proxy = bh._PersistentBrowserProxy(
        browser_type=object(),
        orig_launch=None,
        orig_launch_persistent=None,
        norm_dir=str(bp_mig),
        launch_kwargs={},
    )
    seed = {"cookies": [{"name": "sid", "value": "v", "domain": ".example.com", "path": "/"}]}
    asyncio.run(mig_proxy._maybe_migrate_seed_cookies(_FlakyCtx(), seed))
    assert not (bp_mig / ".sau_cookie_migrated.json").exists()
    asyncio.run(mig_proxy._maybe_migrate_seed_cookies(_FlakyCtx(), seed))
    assert attempts["n"] == 2
    assert (bp_mig / ".sau_cookie_migrated.json").is_file()


def test_round2_blockers_b01_to_b05_and_high_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    from sadou.db import Database
    from sadou.events import EventBus
    from sadou.login_sessions import LoginSessionManager
    from sadou.logging_store import export_logs_zip
    from sadou.upstream_bridge import _build_env
    from datetime import datetime, timezone
    import io, zipfile

    settings = Settings(home_dir=tmp_path / "sau", port=17920)
    db = Database(settings.db_path)
    db.init_schema()
    try:
        svc = ControlPlaneService(db, settings.profiles_dir)

        # B01: auth_required quarantine blocks resume, create_batch, and claim_queued_job
        acc = svc.create_account(platform="douyin", display_name="隔离号")
        batch = svc.create_batch_with_jobs(
            title_hint="t",
            video_path="/tmp/v.mp4",
            video_sha256="sha_r2_b01",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "T"}}],
        )
        jid = batch["jobs"][0]["id"]
        frozen, paused_ids, fts = svc.freeze_account_for_login(acc["id"])
        assert frozen["health_status"] == "auth_required"
        assert paused_ids == [jid]
        with pytest.raises(ValueError, match="auth_required"):
            svc.resume_job(jid)
        with pytest.raises(ValueError, match="auth_required"):
            svc.create_batch_with_jobs(
                title_hint="t2",
                video_path="/tmp/v2.mp4",
                video_sha256="sha_r2_b01_2",
                jobs_spec=[{"account_id": acc["id"], "payload": {"title": "T2"}}],
            )
        with db.transaction() as conn:
            conn.execute("UPDATE publish_jobs SET paused = 0 WHERE id = ?", (jid,))
        claimed = svc.claim_queued_job(
            jid,
            lease_until="2026-12-31T00:00:00+00:00",
            expected_scheduled_at=None,
            expected_publish_mode="automatic",
            log_message="try",
        )
        assert claimed is None
        with db.read() as conn:
            assert conn.execute("SELECT paused FROM publish_jobs WHERE id = ?", (jid,)).fetchone()["paused"] == 1

        # Manual pause during login bumps updated_at and survives unpause_jobs_after_login_verified
        svc.pause_job(jid, reason="用户手动暂停")
        resumed = svc.unpause_jobs_after_login_verified(acc["id"], paused_ids, expected_updated_at=fts)
        assert resumed == []

        # B02: stale .sau_verified_identity.json ignored when storage_state_sha256 mismatches
        ig = svc.create_account(platform="instagram", display_name="IG快照")
        ig_state = Path(ig["profile_dir"]) / "storage_state.json"
        ig_state.write_text(
            json.dumps({"cookies": [{"name": "ds_user_id", "value": "IG_LIVE_B", "domain": ".instagram.com"}]}),
            encoding="utf-8",
        )
        (Path(ig["profile_dir"]) / ".sau_verified_identity.json").write_text(
            json.dumps({
                "platform": "instagram",
                "platform_uid": "IG_OLD_A",
                "storage_state_sha256": hashlib.sha256(b"OLD_STATE").hexdigest(),
            }),
            encoding="utf-8",
        )
        from sadou.service import _extract_identity_from_profile
        assert _extract_identity_from_profile("instagram", Path(ig["profile_dir"]))["platform_uid"] == "IG_LIVE_B"

        # B03: concurrent manual rebind during login rejects auto-resume
        dy2 = svc.create_account(platform="douyin", display_name="并发改绑")
        with db.transaction() as conn:
            conn.execute("UPDATE accounts SET platform_uid = 'UID_INIT', health_status = 'ok' WHERE id = ?", (dy2["id"],))
        (Path(dy2["profile_dir"]) / "storage_state.json").write_text(
            json.dumps({"cookies": [{"name": "uid_tt", "value": "UID_NEW", "domain": ".douyin.com"}]}),
            encoding="utf-8",
        )
        with db.transaction() as conn:
            conn.execute("UPDATE accounts SET platform_uid = 'UID_NEW' WHERE id = ?", (dy2["id"],))
        id_res = svc.check_identity_change_and_apply(dy2["id"], expected_previous_uid="UID_INIT")
        assert id_res["ok"] is False
        assert id_res["identity_changed"] is True

        # B04: save_x_credentials clears stale identity/refresh_token when access_token changes
        x_acc = svc.create_account(platform="x", display_name="X原子")
        x_file = Path(x_acc["profile_dir"]) / "x_credentials.json"
        x_file.write_text(
            json.dumps({
                "oauth2_client_id": "cid",
                "oauth2_access_token": "tok_A",
                "oauth2_refresh_token": "ref_A",
                "user_id": "X_USER_A",
                "username": "user_a",
            }),
            encoding="utf-8",
        )
        svc.save_x_credentials(x_acc["id"], {"oauth2_access_token": "tok_B"})
        saved_x = json.loads(x_file.read_text(encoding="utf-8"))
        assert saved_x["oauth2_access_token"] == "tok_B"
        assert "user_id" not in saved_x
        assert "oauth2_refresh_token" not in saved_x

        # B05: mismatched job platform rejected
        fbp = svc.create_account(platform="facebook-page", display_name="FB专页")
        with pytest.raises(ValueError, match="不一致"):
            svc.create_batch_with_jobs(
                title_hint="t",
                video_path="/tmp/v.mp4",
                video_sha256="sha_r2_b05",
                jobs_spec=[{"account_id": fbp["id"], "platform": "facebook", "payload": {"title": "T"}}],
            )

        # H02: verify_account_identity commits auth_required & paused=1 BEFORE raising ValueError
        dy3 = svc.create_account(platform="douyin", display_name="回滚测试")
        with db.transaction() as conn:
            conn.execute("UPDATE accounts SET platform_uid = 'U1', health_status = 'ok' WHERE id = ?", (dy3["id"],))
        b3 = svc.create_batch_with_jobs(
            title_hint="t",
            video_path="/tmp/v3.mp4",
            video_sha256="sha_r2_h02",
            jobs_spec=[{"account_id": dy3["id"], "payload": {"title": "T3"}}],
        )
        j3 = b3["jobs"][0]["id"]
        (Path(dy3["profile_dir"]) / "storage_state.json").write_text(
            json.dumps({"cookies": [
                {"name": "uid", "value": "WRONG_DOMAIN", "domain": ".other.com"},
                {"name": "uid_tt", "value": "U2", "domain": ".douyin.com"},
            ]}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="身份变化"):
            svc.verify_account_identity(dy3["id"])
        assert svc.get_account(dy3["id"])["health_status"] == "auth_required"
        with db.read() as conn:
            assert conn.execute("SELECT paused FROM publish_jobs WHERE id = ?", (j3,)).fetchone()["paused"] == 1

        # H09: incomplete {} metadata & sensitive text in business URL excluded from ZIP
        failures_dir = settings.logs_dir / "failures"
        failures_dir.mkdir(parents=True, exist_ok=True)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        inc_stem = f"{today}_130000_douyin_publish_video"
        sen_stem = f"{today}_130001_tencent_publish_video"
        (failures_dir / f"{inc_stem}.json").write_text("{}", encoding="utf-8")
        (failures_dir / f"{inc_stem}_p0.png").write_bytes(b"PNG-INC")
        (failures_dir / f"{sen_stem}.json").write_text(
            json.dumps({
                "action": "publish_video",
                "pages": [{"url": "https://channels.weixin.qq.com/platform", "text_snippet": "请扫码登录继续操作"}],
            }),
            encoding="utf-8",
        )
        (failures_dir / f"{sen_stem}_p0.png").write_bytes(b"PNG-SEN")
        zbytes = export_logs_zip(settings.logs_dir, db)
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            znames = set(zf.namelist())
            sen_txt = zf.read(f"failures/{sen_stem}.json").decode("utf-8")
        assert f"failures/{inc_stem}_p0.png" not in znames
        assert f"failures/{inc_stem}.json" not in znames
        assert f"failures/{sen_stem}_p0.png" not in znames
        assert "请扫码登录" not in sen_txt

        # H11: platform-specific proxy env vars cleared when account has no proxy
        monkeypatch.setenv("SAU_INSTAGRAM_PROXY", "http://127.0.0.1:8888")
        monkeypatch.setenv("YT_PROXY", "http://127.0.0.1:8889")
        clean_env = _build_env(
            RunnerRequest(action="check_account", platform="instagram", profile_dir=str(tmp_path / "ip")),
            platform="instagram",
            headless=True,
        )
        assert "SAU_INSTAGRAM_PROXY" not in clean_env
        assert "YT_PROXY" not in clean_env

        # N01: Windows manual-close clean-native login waits for natural proc exit
        from sadou.browser import BrowserInfo
        import os as _real_os

        class _FakeNtOS:
            name = "nt"

            def __getattr__(self, key: str):
                return getattr(_real_os, key)

        monkeypatch.setattr("sadou.login_sessions.os", _FakeNtOS())
        monkeypatch.setattr(
            "sadou.login_sessions.detect_preferred_browser",
            lambda: BrowserInfo(kind="chrome", name="Google Chrome", executable_path="C:/chrome.exe"),
        )
        monkeypatch.setattr(
            "sadou.login_sessions.build_clean_native_chrome_args",
            lambda exe, bp, url, proxy_url=None: [exe, f"--user-data-dir={bp}", url],
        )

        class _WinExitProc:
            pid = 4242
            def __init__(self): self.polls = 0
            def poll(self):
                self.polls += 1
                return 0 if self.polls >= 2 else None
            def terminate(self): raise AssertionError("Windows manual close must not terminate")
            def wait(self, timeout=None): return 0
            def kill(self): raise AssertionError("Windows manual close must not kill")

        class _WinVerifyAdapter:
            async def run(self, request, on_event, *, cancel_event=None):
                sf = Path(request.profile_dir) / "storage_state.json"
                sf.write_text("{}", encoding="utf-8")
                (Path(request.profile_dir) / ".sau_verified_identity.json").write_text(
                    json.dumps({
                        "platform": "youtube",
                        "platform_uid": "yt_channel:UCWIN1234",
                        "storage_state_sha256": hashlib.sha256(b"{}").hexdigest(),
                    }),
                    encoding="utf-8",
                )
                await on_event(make_receipt_event(status="success", message="win ok"))
                return RunnerResult(exit_code=0, saw_receipt=True, saw_error=False)

        yt_win = svc.create_account(platform="youtube", display_name="YTWin")
        mgr_win = LoginSessionManager(service=svc, adapter=_WinVerifyAdapter(), event_bus=EventBus())
        monkeypatch.setattr(mgr_win, "_launch_clean_chrome_process", lambda _args: _WinExitProc())

        async def _run_win() -> None:
            started = mgr_win.start(yt_win["id"])
            sess = mgr_win._sessions[yt_win["id"]]
            assert sess._task is not None
            await sess._task
            assert sess.status == "succeeded"
            assert started["can_complete"] is False

        asyncio.run(_run_win())
    finally:
        db.close()


def test_round3_release_gate_regressions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient
    from sadou.account_locks import AccountLockManager
    from sadou.adapters.base import EngineAdapter, RunnerResult
    from sadou.app import create_app
    from sadou.db import Database
    from sadou.events import EventBus
    from sadou.login_sessions import LoginSessionManager
    from sadou.protocol import make_receipt_event
    from sadou.scheduler import JobScheduler
    from sadou.security import generate_token

    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))

    # 1. R3-B01: local check (online=False) must NOT release auth_required quarantine.
    settings = Settings(home_dir=tmp_path / "sau_r4", port=17940)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17940, enable_scheduler=False)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app, base_url="http://127.0.0.1:17940") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "QuarantinedDY"},
        ).json()
        with app.state.db.transaction() as conn:
            conn.execute(
                "UPDATE accounts SET platform_uid = 'dy_111', health_status = 'auth_required' WHERE id = ?",
                (acc["id"],),
            )
        sf = Path(acc["profile_dir"]) / "storage_state.json"
        sf.write_text(
            json.dumps({"cookies": [{"name": "sessionid", "value": "x", "domain": ".douyin.com"}]}),
            encoding="utf-8",
        )
        # Even if a fake local adapter succeeds, quarantined account stays auth_required.
        class _LocalOkAdapter(EngineAdapter):
            name = "local-ok"
            supported_platforms = frozenset({"douyin"})
            async def run(self, request, on_event, *, cancel_event=None):
                await on_event(make_receipt_event(status="success", message="local file ok"))
                return RunnerResult(exit_code=0, saw_receipt=True, saw_error=False)
        app.state.adapter = _LocalOkAdapter()
        resp = client.post(f"/api/v1/accounts/{acc['id']}/check?online=false", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["ok"] is False
        assert resp.json()["health_status"] == "auth_required"

    # 2. R3-B02: facebook_uploader._verify_expected_facebook_uid rejects live c_user mismatch.
    from uploader.meta_uploader.facebook_uploader import main as fb_main
    class _FbCtx:
        async def cookies(self):
            return [{"name": "c_user", "value": "22222", "domain": ".facebook.com"}]
    monkeypatch.setenv("SAU_EXPECTED_PLATFORM_UID", "11111")
    with pytest.raises(RuntimeError, match="不一致"):
        asyncio.run(fb_main._verify_expected_facebook_uid(_FbCtx()))
    monkeypatch.setenv("SAU_EXPECTED_PLATFORM_UID", "22222")
    assert asyncio.run(fb_main._verify_expected_facebook_uid(_FbCtx())) == "22222"

    # 3. R3-B03: Threads rejects conflicting instagram.com vs threads.net ds_user_id cookies.
    from uploader.meta_uploader.threads_uploader import main as th_main
    class _ThCtx:
        async def cookies(self):
            return [
                {"name": "ds_user_id", "value": "111", "domain": ".threads.net"},
                {"name": "ds_user_id", "value": "222", "domain": ".instagram.com"},
            ]
    monkeypatch.setenv("SAU_EXPECTED_PLATFORM_UID", "111")
    with pytest.raises(RuntimeError, match="冲突"):
        asyncio.run(th_main._verify_expected_threads_uid(_ThCtx(), page=None))
    monkeypatch.delenv("SAU_EXPECTED_PLATFORM_UID", raising=False)

    db = Database(tmp_path / "r4_unit.db")
    db.init_schema()
    try:
        svc = ControlPlaneService(db, tmp_path / "r4_profiles")

        # 4. R3-B04: X refresh-token-only replacement clears stale oauth2_access_token.
        x_acc = svc.create_account(platform="x", display_name="XAcc")
        svc.save_x_credentials(
            x_acc["id"],
            {"oauth2_access_token": "old_access", "oauth2_refresh_token": "old_refresh"},
        )
        svc.save_x_credentials(x_acc["id"], {"oauth2_refresh_token": "new_refresh"})
        creds = json.loads((Path(x_acc["profile_dir"]) / "x_credentials.json").read_text(encoding="utf-8"))
        assert creds.get("oauth2_refresh_token") == "new_refresh"
        assert not creds.get("oauth2_access_token")

        # 5. R3-H05 / R3-M02: _reap_retained_lease keeps lease while alive/locked, releases once clear.
        from sadou.account_locks import AccountBusyError

        locks = AccountLockManager()
        lease = locks.try_acquire(
            x_acc["profile_dir"],
            account_id=x_acc["id"],
            owner_kind="login_session",
            owner_id="login_r4",
            label="r4 test",
        )
        mgr = LoginSessionManager(service=svc, adapter=None, event_bus=EventBus(), account_locks=locks)
        bp = Path(x_acc["profile_dir"]) / "browser_profile"
        if os.name != "nt":
            mgr._retained_leases[x_acc["id"]] = (999999, bp, lease)
            monkeypatch.setattr("sadou.login_sessions._is_pgid_alive", lambda _pgid: True)
            monkeypatch.setattr("sadou.login_sessions.is_chromium_profile_locked", lambda _p: False)
            assert mgr._reap_retained_lease(x_acc["id"]) is False
            assert x_acc["id"] in mgr._retained_leases
            with pytest.raises(AccountBusyError):
                locks.try_acquire(
                    x_acc["profile_dir"],
                    account_id=x_acc["id"],
                    owner_kind="publish",
                    owner_id="pub_r4",
                    label="r4 pub",
                )
            monkeypatch.setattr("sadou.login_sessions._is_pgid_alive", lambda _pgid: False)
            monkeypatch.setattr("sadou.login_sessions.is_chromium_profile_locked", lambda _p: True)
            assert mgr._reap_retained_lease(x_acc["id"]) is False
        else:
            locks.release(lease)
        monkeypatch.setattr("sadou.login_sessions.is_chromium_profile_locked", lambda _p: False)
        assert mgr._reap_retained_lease(x_acc["id"]) is True
        assert x_acc["id"] not in mgr._retained_leases
        reacquired = locks.try_acquire(
            x_acc["profile_dir"],
            account_id=x_acc["id"],
            owner_kind="publish",
            owner_id="pub_r4",
            label="r4 pub",
        )
        locks.release(reacquired)

        # 6. R3-M09: Bilibili invalid PNG (fake header+trailer, no valid CRC/IHDR/IDAT/IEND) is rejected.
        import struct
        import zlib
        from sadou.sau_runner import _is_valid_png_bytes

        fake_png = b"\x89PNG\r\n\x1a\n" + (b"FAKE" * 16) + b"\x00\x00\x00\x00IEND\xaeB`\x82"
        assert _is_valid_png_bytes(fake_png) is False

        def _chunk(ctype: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

        valid_png = (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
            + _chunk(b"IEND", b"")
        )
        assert _is_valid_png_bytes(valid_png) is True
        corrupted_crc = valid_png[:-1] + bytes([valid_png[-1] ^ 0xFF])
        assert _is_valid_png_bytes(corrupted_crc) is False
    finally:
        db.close()

    # 7. R3-H11: scheduler must NOT commit SUCCESS when receipt is followed by exit_code=1 / saw_error=True.
    from sadou.state_machine import JobStatus

    db2 = Database(tmp_path / "r4_sched.db")
    db2.init_schema()
    try:
        svc2 = ControlPlaneService(db2, tmp_path / "r4_sched_profiles")
        dy2 = svc2.create_account(platform="douyin", display_name="SchedDY")
        batch = svc2.create_batch_with_jobs(
            title_hint="Mismatch Test",
            video_path=str(tmp_path / "v.mp4"),
            video_sha256="sha_r4_mismatch",
            jobs_spec=[{"account_id": dy2["id"], "payload": {"title": "T"}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]

        class _BadExitAfterReceiptAdapter(EngineAdapter):
            name = "bad-exit"
            supported_platforms = frozenset({"douyin"})
            async def run(self, request, on_event, *, cancel_event=None):
                await on_event(make_receipt_event(status="success", work_id="w123", message="posted"))
                return RunnerResult(exit_code=1, saw_receipt=True, saw_error=True)

        scheduler = JobScheduler(
            service=svc2,
            adapter=_BadExitAfterReceiptAdapter(),
            event_bus=EventBus(),
            poll_interval=0.05,
        )

        async def _run_sched() -> None:
            scheduler.start()
            try:
                for _ in range(40):
                    j = svc2.get_job(job_id)
                    if j["status"] in {"success", "failed", "unknown"}:
                        break
                    await asyncio.sleep(0.05)
            finally:
                await scheduler.stop()

        asyncio.run(_run_sched())
        assert svc2.get_job(job_id)["status"] != "success"
    finally:
        db2.close()


def test_kuaishou_error_classification_schedule_and_ai_declaration(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone
    from sadou.policies import validate_publish_payload
    from sadou.protocol import RunnerRequest
    from sadou.sau_runner import _classify_upstream_error
    from sadou.upstream_bridge import build_upstream_command

    # 1. Benign "cookie 有效" INFO/SUCCESS lines must NOT turn a ValueError into auth_required.
    lines = [
        "2026-12-21 22:00:38 | SUCCESS: 🥳 cookie 有效",
        "2026-12-21 22:00:39 | INFO: 🧍 小人先检查 cookie、视频文件、封面和发布时间",
        "2026-12-21 22:00:42 | SUCCESS: 🥳 cookie 有效",
        "Traceback (most recent call last):",
        '  File "base_video.py", line 68, in validate_publish_date',
        '    raise ValueError("定时发布时间必须大于当前时间 2 小时")',
        "ValueError: 定时发布时间必须大于当前时间 2 小时",
    ]
    code, msg = _classify_upstream_error(lines, exit_code=1)
    assert code == "user_input", f"expected user_input, got {code}: {msg}"
    assert "2 小时" in msg

    # Genuine cookie expiration still maps to auth_required.
    auth_lines = [
        "2026-12-21 22:00:38 | INFO: cookie 已失效（跳到登录页）",
        "RuntimeError: Kuaishou cookie is missing or expired",
    ]
    auth_code, _ = _classify_upstream_error(auth_lines, exit_code=1)
    assert auth_code == "auth_required"

    # 2. Pre-flight rejects Kuaishou schedule < 2h and formats message in hours.
    now = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)
    too_soon = (now + timedelta(minutes=90)).isoformat()
    res_soon = validate_publish_payload(
        "kuaishou",
        content_type="video",
        title="测试",
        publish_mode="scheduled",
        scheduled_at=too_soon,
        now=now,
    )
    assert any("2 小时" in e for e in res_soon["errors"])

    # 3. Kuaishou accepts ai_declaration for both video and image_note.
    for ct in ("video", "image_note"):
        res_ai = validate_publish_payload(
            "kuaishou",
            content_type=ct,
            title="AI 作品",
            ai_declaration=True,
            now=now,
        )
        assert not any("AI 生成内容声明" in e for e in res_ai["errors"])

    # 4. upstream_bridge emits --ai-declaration for Kuaishou video & note.
    v_req = RunnerRequest(
        action="publish_video",
        platform="kuaishou",
        profile_dir=str(tmp_path),
        video_path="/tmp/v.mp4",
        title="AI 视频",
        ai_declaration=True,
    )
    v_cmd, _ = build_upstream_command(v_req, work_dir=tmp_path, sau_bin=["sau"])
    assert "--ai-declaration" in v_cmd

    n_req = RunnerRequest(
        action="publish_note",
        platform="kuaishou",
        profile_dir=str(tmp_path),
        media_paths=["/tmp/p1.png"],
        title="AI 图文",
        ai_declaration=True,
    )
    n_cmd, _ = build_upstream_command(n_req, work_dir=tmp_path, sau_bin=["sau"])
    assert "--ai-declaration" in n_cmd


def test_manual_browser_open_all_platforms_and_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient
    from sadou.account_locks import AccountBusyError, AccountLockManager
    from sadou.app import create_app
    from sadou.browser import BrowserInfo
    from sadou.browser_sessions import PLATFORM_CREATOR_URLS, ManualBrowserSessionManager
    from sadou.db import Database
    from sadou.events import EventBus
    from sadou.policies import PLATFORM_POLICIES
    from sadou.sau_runner import _load_cookies_for_profile_seed
    from sadou.security import generate_token

    # 1. All 21 platforms have a valid creator URL.
    assert set(PLATFORM_POLICIES.keys()).issubset(set(PLATFORM_CREATOR_URLS.keys()))
    for plat, url in PLATFORM_CREATOR_URLS.items():
        assert url.startswith(("https://", "http://")), f"{plat} invalid url: {url}"

    # 2. Cookie loader supports both storage_state.json and Bilibili cookies.json.
    ks_dir = tmp_path / "ks_prof"
    ks_dir.mkdir()
    (ks_dir / "storage_state.json").write_text(
        json.dumps({"cookies": [{"name": "userId", "value": "1", "domain": ".kuaishou.com"}, {"name": "bad", "value": "2"}]}),
        encoding="utf-8",
    )
    loaded_ks = _load_cookies_for_profile_seed("kuaishou", ks_dir)
    assert len(loaded_ks) == 1 and loaded_ks[0]["name"] == "userId"

    bili_dir = tmp_path / "bili_prof"
    bili_dir.mkdir()
    (bili_dir / "cookies.json").write_text(
        json.dumps({"cookie_info": {"cookies": [{"name": "SESSDATA", "value": "abc", "http_only": True}]}}),
        encoding="utf-8",
    )
    loaded_bili = _load_cookies_for_profile_seed("bilibili", bili_dir)
    assert len(loaded_bili) == 1
    assert loaded_bili[0]["name"] == "SESSDATA"
    assert loaded_bili[0]["domain"] == ".bilibili.com"
    assert loaded_bili[0]["httpOnly"] is True

    # Prefer biliup_cookies.json over legacy cookies.json when present.
    (bili_dir / "biliup_cookies.json").write_text(
        json.dumps({"cookie_info": {"cookies": [{"name": "SESSDATA", "value": "preferred", "http_only": True}]}}),
        encoding="utf-8",
    )
    loaded_bili_pref = _load_cookies_for_profile_seed("bilibili", bili_dir)
    assert len(loaded_bili_pref) == 1
    assert loaded_bili_pref[0]["value"] == "preferred"

    # 3. ManualBrowserSessionManager acquires lock, focuses when open, releases after exit.
    db = Database(tmp_path / "mb.db")
    db.init_schema()
    try:
        svc = ControlPlaneService(db, tmp_path / "mb_profiles")
        # Unauthenticated proxy exercises Path B (per-account isolated native Chrome);
        # Path A (shared Chrome Hub) is covered in test_manual_browser_sessions.py.
        acc = svc.create_account(
            platform="kuaishou",
            display_name="KSBrowser",
            proxy_url="http://127.0.0.1:7890",
        )
        locks = AccountLockManager()
        mgr = ManualBrowserSessionManager(service=svc, account_locks=locks, event_bus=EventBus())

        monkeypatch.setattr(
            "sadou.browser_sessions.detect_preferred_browser",
            lambda: BrowserInfo(kind="chrome", name="Google Chrome", executable_path="/bin/echo"),
        )
        monkeypatch.setattr("sadou.browser_sessions._is_pgid_alive", lambda _pgid: False)
        monkeypatch.setattr("sadou.browser_sessions.is_chromium_profile_locked", lambda _p: False)

        class _FakeProc:
            pid = 55555
            def __init__(self) -> None:
                self.rc: int | None = None
            def poll(self) -> int | None:
                return self.rc

        fake_proc = _FakeProc()
        launched_via: list[str] = []

        def _fake_managed(**_kwargs):
            launched_via.append("managed")
            return fake_proc

        def _fake_native(_args):
            launched_via.append("native")
            return fake_proc

        monkeypatch.setattr(mgr, "_spawn_managed_browser_runner", _fake_managed)
        monkeypatch.setattr(mgr, "_spawn_native_chrome", _fake_native)
        monkeypatch.setattr(mgr, "_focus_entry", lambda _entry: True)

        async def _run_mgr() -> None:
            res1 = await mgr.open(acc["id"])
            assert res1["ok"] is True
            assert res1["already_open"] is False
            assert res1["url"] == PLATFORM_CREATOR_URLS["kuaishou"]
            # Without an auth proxy, all platforms open via clean native Chrome (full sandbox).
            assert launched_via == ["native"]

            # Clean-native platform (YouTube) with unauthenticated proxy also uses zero-CDP native Chrome.
            yt_acc = svc.create_account(
                platform="youtube",
                display_name="YTBrowser",
                proxy_url="http://127.0.0.1:7890",
            )
            res_yt = await mgr.open(yt_acc["id"])
            assert res_yt["ok"] is True
            assert launched_via == ["native", "native"]

            # Account with an authenticated proxy falls back to the managed runner.
            proxy_acc = svc.create_account(
                platform="douyin",
                display_name="DYProxyBrowser",
                proxy_url="http://user:pass@127.0.0.1:8888",
            )
            res_proxy = await mgr.open(proxy_acc["id"])
            assert res_proxy["ok"] is True
            assert launched_via == ["native", "native", "managed"]

            # Account lock blocks concurrent publish/check while browser is open.
            with pytest.raises(AccountBusyError):
                locks.try_acquire(
                    acc["profile_dir"],
                    account_id=acc["id"],
                    owner_kind="publish",
                    owner_id="pub_1",
                    label="publish",
                )

            # Second open focuses existing window.
            res2 = await mgr.open(acc["id"])
            assert res2["already_open"] is True

            # Closing process allows reap and releases lock.
            fake_proc.rc = 0
            assert mgr._reap(acc["id"]) is True
            lease = locks.try_acquire(
                acc["profile_dir"],
                account_id=acc["id"],
                owner_kind="publish",
                owner_id="pub_2",
                label="publish",
            )
            locks.release(lease)

            # One-time re-seed when mock-keychain marker is absent even if Cookies DB is newer.
            reseed_acc = svc.create_account(
                platform="douyin",
                display_name="DYReseed",
                proxy_url="http://127.0.0.1:7890",
            )
            reseed_profile = Path(reseed_acc["profile_dir"])
            reseed_bp = reseed_profile / "browser_profile"
            reseed_cookies_db = reseed_bp / "Default" / "Cookies"
            reseed_cookies_db.parent.mkdir(parents=True, exist_ok=True)
            state_file = reseed_profile / "storage_state.json"
            state_file.write_text(json.dumps({"cookies": []}), encoding="utf-8")
            reseed_cookies_db.write_bytes(b"sqlite")
            os.utime(state_file, (1_700_000_000, 1_700_000_000))
            os.utime(reseed_cookies_db, (1_800_000_000, 1_800_000_000))
            seed_calls: list[str] = []

            async def _fake_seed(**kw):
                seed_calls.append(kw["platform"])
                return True

            monkeypatch.setattr(mgr, "_seed_profile_cookies", _fake_seed)
            fake_proc.rc = None
            res_reseed_1 = await mgr.open(reseed_acc["id"])
            assert res_reseed_1["ok"] is True
            assert seed_calls == ["douyin"]
            assert (reseed_bp / ".sau_mock_keychain_v1").is_file()
            fake_proc.rc = 0
            assert mgr._reap(reseed_acc["id"]) is True

            fake_proc.rc = None
            res_reseed_2 = await mgr.open(reseed_acc["id"])
            assert res_reseed_2["ok"] is True
            assert seed_calls == ["douyin"]
            fake_proc.rc = 0
            assert mgr._reap(reseed_acc["id"]) is True

            await mgr.shutdown()

        asyncio.run(_run_mgr())
    finally:
        db.close()

    # 4. API endpoint works and rejects invalid URL scheme.
    settings = Settings(home_dir=tmp_path / "sau_mb_api", port=17955)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17955, enable_scheduler=False)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app, base_url="http://127.0.0.1:17955") as client:
        acc_api = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={
                "platform": "douyin",
                "display_name": "DYOpen",
                "proxy_url": "http://127.0.0.1:7890",
            },
        ).json()
        bad = client.post(
            f"/api/v1/accounts/{acc_api['id']}/open-browser",
            headers=headers,
            json={"url": "file:///etc/passwd"},
        )
        assert bad.status_code == 400
        monkeypatch.setattr(
            "sadou.browser_sessions.detect_preferred_browser",
            lambda: BrowserInfo(kind="chrome", name="Google Chrome", executable_path="/bin/echo"),
        )
        monkeypatch.setattr("sadou.browser_sessions._is_pgid_alive", lambda _pgid: False)
        monkeypatch.setattr("sadou.browser_sessions.is_chromium_profile_locked", lambda _p: False)

        class _DoneProc:
            pid = 66666
            def poll(self) -> int:
                return 0

        monkeypatch.setattr(app.state.manual_browsers, "_spawn_native_chrome", lambda _args: _DoneProc())
        ok = client.post(
            f"/api/v1/accounts/{acc_api['id']}/open-browser",
            headers=headers,
            json={},
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["ok"] is True
        assert body["url"] == PLATFORM_CREATOR_URLS["douyin"]


def test_retry_schedule_validation_immediate_switch_and_progress_inference(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone
    from sadou.db import Database
    from sadou.sau_runner import _infer_progress_from_log_line
    from sadou.state_machine import JobStatus

    db = Database(tmp_path / "retry_sched.db")
    db.init_schema()
    try:
        svc = ControlPlaneService(db, tmp_path / "retry_profiles")
        acc = svc.create_account(platform="kuaishou", display_name="KSRetry")
        soon = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
        batch = svc.create_batch_with_jobs(
            title_hint="Soon Sched",
            video_path="/tmp/v.mp4",
            video_sha256="sha_ks_retry_soon",
            allow_past_schedule=True,
            jobs_spec=[
                {
                    "account_id": acc["id"],
                    "payload": {
                        "title": "Test",
                        "publish_mode": "scheduled",
                        "schedule_strategy": "platform",
                        "scheduled_at": soon,
                    },
                }
            ],
        )
        job_id = batch["jobs"][0]["id"]
        svc.transition_job(job_id, JobStatus.RUNNING)
        svc.transition_job(job_id, JobStatus.FAILED, error_detail="定时不足2小时")

        # Normal retry rejects < 2h Kuaishou schedule instead of silently queueing.
        with pytest.raises(ValueError, match="2 小时"):
            svc.retry_job(job_id)

        # Batch retry skips the invalid-schedule job with explicit reason.
        batch_res = svc.retry_failed_in_batch(batch["id"])
        assert batch_res["retried_job_ids"] == []
        assert len(batch_res["skipped"]) == 1
        assert "2 小时" in batch_res["skipped"][0]["reason"]

        # Switching to immediate requeues cleanly as automatic publish.
        retried = svc.retry_job(job_id, switch_to_immediate=True)
        assert retried["status"] == "queued"
        assert retried["payload"]["publish_mode"] == "automatic"
        assert retried["payload"].get("scheduled_at") is None
    finally:
        db.close()

    # Progress inference strips ANSI codes and tracks upload % monotonically.
    r1 = _infer_progress_from_log_line("\x1b[32m2026-12-21 | SUCCESS: cookie 有效\x1b[0m", 15)
    assert r1 is not None and r1[0] == 22
    r2 = _infer_progress_from_log_line("正在上传中 50%", 22)
    assert r2 is not None and r2[0] == 51 and "50%" in r2[2]
    r3 = _infer_progress_from_log_line("视频已经传完啦", 51)
    assert r3 is not None and r3[0] == 72
    r4 = _infer_progress_from_log_line("即将点击快手视频发布按钮", 72)
    assert r4 is not None and r4[0] == 92


def test_chmod_private_preserves_dir_execute_and_managed_startup_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import os
    from sadou.account_locks import AccountLockManager
    from sadou.browser import BrowserInfo
    from sadou.browser_sessions import ManualBrowserSessionManager
    from sadou.db import Database
    from sadou.events import EventBus
    from sadou.sau_runner import _chmod_private

    d = tmp_path / "bp_dir"
    d.mkdir()
    os.chmod(d, 0o755)
    _chmod_private(d)
    if os.name != "nt":
        assert (d.stat().st_mode & 0o777) == 0o700

    f = d / "state.json"
    f.write_text("{}", encoding="utf-8")
    os.chmod(f, 0o644)
    _chmod_private(f)
    if os.name != "nt":
        assert (f.stat().st_mode & 0o777) == 0o600

    # Managed runner emitting error event must raise and release lock (no zombie entry).
    db = Database(tmp_path / "err_mb.db")
    db.init_schema()
    try:
        svc = ControlPlaneService(db, tmp_path / "err_mb_profiles")
        acc = svc.create_account(
            platform="kuaishou",
            display_name="KSErr",
            proxy_url="http://u:p@127.0.0.1:8888",
        )
        locks = AccountLockManager()
        mgr = ManualBrowserSessionManager(service=svc, account_locks=locks, event_bus=EventBus())
        monkeypatch.setattr(
            "sadou.browser_sessions.detect_preferred_browser",
            lambda: BrowserInfo(kind="chrome", name="Google Chrome", executable_path="/bin/echo"),
        )

        class _ErrProc:
            pid = 77777
            stdout = io.StringIO('{"event":"error","code":"engine_bug","message":"boom"}\n')
            stderr = io.StringIO("")
            def poll(self): return 1
            def wait(self, timeout=None): return 1
            def terminate(self): pass

        monkeypatch.setattr(mgr, "_spawn_managed_browser_runner", lambda **_kw: _ErrProc())

        async def _run() -> None:
            with pytest.raises(RuntimeError, match="boom"):
                await mgr.open(acc["id"])
            assert acc["id"] not in mgr._entries
            lease = locks.try_acquire(
                acc["profile_dir"],
                account_id=acc["id"],
                owner_kind="publish",
                owner_id="p_after_err",
                label="after err",
            )
            locks.release(lease)

        asyncio.run(_run())
    finally:
        db.close()


def test_normalize_cookies_for_persistent_seed() -> None:
    from sadou.sau_runner import _normalize_cookies_for_persistent_seed

    now = 1_800_000_000.0
    ttl = 24 * 3600
    raw = [
        {"name": "session_neg", "value": "a", "domain": ".example.com", "expires": -1},
        {"name": "session_zero", "value": "b", "domain": ".example.com", "expires": 0},
        {"name": "session_missing", "value": "c", "domain": ".example.com"},
        {"name": "valid_future", "value": "d", "domain": ".example.com", "expires": now + 3600},
        {"name": "already_expired", "value": "e", "domain": ".example.com", "expires": now - 10},
    ]

    normalized = _normalize_cookies_for_persistent_seed(raw, now=now, session_ttl_seconds=ttl)
    by_name = {c["name"]: c for c in normalized}

    assert set(by_name.keys()) == {"session_neg", "session_zero", "session_missing", "valid_future"}
    assert by_name["session_neg"]["expires"] == now + ttl
    assert by_name["session_zero"]["expires"] == now + ttl
    assert by_name["session_missing"]["expires"] == now + ttl
    assert by_name["valid_future"]["expires"] == now + 3600
    # Original dicts are not mutated.
    assert raw[0]["expires"] == -1
    assert "expires" not in raw[2]


def test_manual_browser_open_rejects_locked_profile_and_seed_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    from sadou.account_locks import AccountLockManager
    from sadou.browser import BrowserInfo
    from sadou.browser_sessions import ManualBrowserSessionManager
    from sadou.db import Database
    from sadou.events import EventBus

    db = Database(tmp_path / "mb_guards.db")
    db.init_schema()
    try:
        svc = ControlPlaneService(db, tmp_path / "mb_guards_profiles")
        locks = AccountLockManager()
        mgr = ManualBrowserSessionManager(service=svc, account_locks=locks, event_bus=EventBus())

        monkeypatch.setattr(
            "sadou.browser_sessions.detect_preferred_browser",
            lambda: BrowserInfo(kind="chrome", name="Google Chrome", executable_path="/bin/echo"),
        )
        monkeypatch.setattr("sadou.browser_sessions._is_pgid_alive", lambda _pgid: False)

        spawn_calls: list[list[str]] = []
        monkeypatch.setattr(
            mgr,
            "_spawn_native_chrome",
            lambda args: spawn_calls.append(args),
        )

        # 1. Locked browser_profile raises RuntimeError and releases the lock (POSIX only check).
        locked_acc = svc.create_account(platform="kuaishou", display_name="KSLocked")
        monkeypatch.setattr("sadou.browser_sessions.is_chromium_profile_locked", lambda _p: True)

        async def _test_locked() -> None:
            if os.name == "nt":
                return
            with pytest.raises(RuntimeError, match="仍在运行"):
                await mgr.open(locked_acc["id"])
            assert spawn_calls == []
            assert locked_acc["id"] not in mgr._entries
            lease = locks.try_acquire(
                locked_acc["profile_dir"],
                account_id=locked_acc["id"],
                owner_kind="publish",
                owner_id="p_after_locked",
                label="after locked",
            )
            locks.release(lease)

        asyncio.run(_test_locked())

        # 2. Failed seed raises RuntimeError, does not write marker, does not spawn Chrome, and releases lock.
        seed_fail_acc = svc.create_account(
            platform="douyin",
            display_name="DYSeedFail",
            proxy_url="http://127.0.0.1:7890",
        )
        profile_dir = Path(seed_fail_acc["profile_dir"])
        (profile_dir / "storage_state.json").write_text(
            json.dumps({"cookies": [{"name": "sid", "value": "v", "domain": ".douyin.com"}]}),
            encoding="utf-8",
        )
        monkeypatch.setattr("sadou.browser_sessions.is_chromium_profile_locked", lambda _p: False)

        async def _fake_seed_fail(**_kw):
            return False

        monkeypatch.setattr(mgr, "_seed_profile_cookies", _fake_seed_fail)

        async def _test_seed_fail() -> None:
            with pytest.raises(RuntimeError, match="同步账号登录态"):
                await mgr.open(seed_fail_acc["id"])
            assert not (profile_dir / "browser_profile" / ".sau_mock_keychain_v1").exists()
            assert spawn_calls == []
            assert seed_fail_acc["id"] not in mgr._entries
            lease = locks.try_acquire(
                seed_fail_acc["profile_dir"],
                account_id=seed_fail_acc["id"],
                owner_kind="publish",
                owner_id="p_after_seed_fail",
                label="after seed fail",
            )
            locks.release(lease)

        asyncio.run(_test_seed_fail())
    finally:
        db.close()
