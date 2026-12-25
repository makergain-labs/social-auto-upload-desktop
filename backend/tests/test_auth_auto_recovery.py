from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from sadou.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sadou.app import create_app
from sadou.config import Settings
from sadou.db import Database
from sadou.events import EventBus
from sadou.protocol import (
    RunnerEvent,
    RunnerRequest,
    make_commit_point_event,
    make_error_event,
    make_receipt_event,
)
from sadou.sau_runner import has_syncable_local_cookies, is_account_mismatch_error
from sadou.scheduler import JobScheduler
from sadou.service import ControlPlaneService
from sadou.state_machine import JobStatus


def _write_storage_state(
    profile_dir: Path,
    *,
    domain: str = ".douyin.com",
    expires_offset: float = 3600.0,
) -> Path:
    profile_dir.mkdir(parents=True, exist_ok=True)
    state_file = profile_dir / "storage_state.json"
    state_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "sessionid",
                        "value": "abc123",
                        "domain": domain,
                        "path": "/",
                        "expires": time.time() + expires_offset,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return state_file


class _ScriptedAdapter(EngineAdapter):
    name = "scripted"
    supported_platforms = frozenset({"douyin", "iqiyi", "tiktok", "baijiahao", "youtube"})

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[RunnerRequest] = []

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        self.calls.append(request)
        return await self._handler(request, on_event, len(self.calls))


def _make_app(tmp_path: Path, adapter: EngineAdapter) -> tuple[TestClient, dict[str, str]]:
    settings = Settings(home_dir=tmp_path / "home", port=17865)
    token = "test-token-123"
    app = create_app(settings, token=token, bound_port=17865)
    client = TestClient(app, base_url="http://127.0.0.1:17865")
    return client, {"Authorization": f"Bearer {token}"}


def test_check_account_auto_recovers_once_and_passes(tmp_path: Path) -> None:
    check_attempts = 0

    async def _handler(req: RunnerRequest, on_event: EventCallback, _idx: int) -> RunnerResult:
        nonlocal check_attempts
        if req.action == "check_account":
            check_attempts += 1
            if check_attempts == 1:
                await on_event(make_error_event("auth_required", "cookie 失效"))
                return RunnerResult(exit_code=1, saw_error=True)
            await on_event(make_receipt_event("success", message="在线校验通过"))
            return RunnerResult(exit_code=0, saw_receipt=True)
        if req.action == "seed_browser_profile":
            assert req.force_resync is True
            assert req.headless_chrome_executable is None
            await on_event(make_receipt_event("success", message="已同步 1 条 Cookie"))
            return RunnerResult(exit_code=0, saw_receipt=True)
        raise AssertionError(f"Unexpected action: {req.action}")

    adapter = _ScriptedAdapter(_handler)
    client, headers = _make_app(tmp_path, adapter)
    with client:
        client.app.state.adapter = adapter
        svc: ControlPlaneService = client.app.state.service
        acc = svc.create_account("douyin", "DY", account_id="acc_dy_1")
        _write_storage_state(Path(acc["profile_dir"]))
        resp = client.post(f"/api/v1/accounts/{acc['id']}/check?online=true", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["health_status"] == "ok"
        assert "自动重新同步" in body["message"]
        assert [c.action for c in adapter.calls] == [
            "check_account",
            "seed_browser_profile",
            "check_account",
        ]
        assert svc.get_account(acc["id"])["health_status"] == "ok"


def test_check_account_auto_recover_still_fails_marks_auth_required(tmp_path: Path) -> None:
    async def _handler(req: RunnerRequest, on_event: EventCallback, _idx: int) -> RunnerResult:
        if req.action == "check_account":
            await on_event(make_error_event("auth_required", "登录态已过期"))
            return RunnerResult(exit_code=1, saw_error=True)
        if req.action == "seed_browser_profile":
            assert req.force_resync is True
            await on_event(make_receipt_event("success", message="已同步 1 条 Cookie"))
            return RunnerResult(exit_code=0, saw_receipt=True)
        raise AssertionError(f"Unexpected action: {req.action}")

    adapter = _ScriptedAdapter(_handler)
    client, headers = _make_app(tmp_path, adapter)
    with client:
        client.app.state.adapter = adapter
        svc: ControlPlaneService = client.app.state.service
        acc = svc.create_account("iqiyi", "iQIYI", account_id="acc_iqiyi_1")
        _write_storage_state(Path(acc["profile_dir"]), domain=".iqiyi.com")
        resp = client.post(f"/api/v1/accounts/{acc['id']}/check?online=true", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert body["health_status"] == "auth_required"
        assert "重新扫码" in body["message"]
        assert [c.action for c in adapter.calls] == [
            "check_account",
            "seed_browser_profile",
            "check_account",
        ]


def test_check_account_uid_mismatch_does_not_auto_recover(tmp_path: Path) -> None:
    async def _handler(req: RunnerRequest, on_event: EventCallback, _idx: int) -> RunnerResult:
        await on_event(make_error_event("auth_required", "当前登录账号与账号绑定平台 UID 不一致"))
        return RunnerResult(exit_code=1, saw_error=True)

    adapter = _ScriptedAdapter(_handler)
    client, headers = _make_app(tmp_path, adapter)
    with client:
        client.app.state.adapter = adapter
        svc: ControlPlaneService = client.app.state.service
        acc = svc.create_account("douyin", "DY", account_id="acc_dy_uid")
        _write_storage_state(Path(acc["profile_dir"]))
        resp = client.post(f"/api/v1/accounts/{acc['id']}/check?online=true", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["ok"] is False
        assert [c.action for c in adapter.calls] == ["check_account"]


def test_check_account_missing_or_expired_cookies_does_not_auto_recover(tmp_path: Path) -> None:
    async def _handler(req: RunnerRequest, on_event: EventCallback, _idx: int) -> RunnerResult:
        await on_event(make_error_event("auth_required", "未登录"))
        return RunnerResult(exit_code=1, saw_error=True)

    adapter = _ScriptedAdapter(_handler)
    client, headers = _make_app(tmp_path, adapter)
    with client:
        client.app.state.adapter = adapter
        svc: ControlPlaneService = client.app.state.service
        acc_missing = svc.create_account("douyin", "Missing", account_id="acc_missing")
        resp1 = client.post(f"/api/v1/accounts/{acc_missing['id']}/check?online=true", headers=headers)
        assert resp1.status_code == 200
        assert resp1.json()["ok"] is False

        acc_expired = svc.create_account("tiktok", "Expired", account_id="acc_expired")
        _write_storage_state(Path(acc_expired["profile_dir"]), domain=".tiktok.com", expires_offset=-60.0)
        resp2 = client.post(f"/api/v1/accounts/{acc_expired['id']}/check?online=true", headers=headers)
        assert resp2.status_code == 200
        assert resp2.json()["ok"] is False

        assert [c.action for c in adapter.calls] == ["check_account", "check_account"]


def test_scheduler_pre_commit_auth_required_auto_recovers_and_retries_once(tmp_path: Path) -> None:
    async def _run() -> None:
        publish_attempts = 0

        async def _handler(req: RunnerRequest, on_event: EventCallback, _idx: int) -> RunnerResult:
            nonlocal publish_attempts
            if req.action == "publish_video":
                publish_attempts += 1
                if publish_attempts == 1:
                    await on_event(make_error_event("auth_required", "cookie 失效"))
                    return RunnerResult(exit_code=1, saw_error=True, saw_commit_point=False)
                await on_event(make_commit_point_event("clicked publish"))
                await on_event(make_receipt_event("success", work_id="w_ok_1"))
                return RunnerResult(exit_code=0, saw_receipt=True, saw_commit_point=True)
            if req.action == "seed_browser_profile":
                assert req.force_resync is True
                await on_event(make_receipt_event("success", message="seeded"))
                return RunnerResult(exit_code=0, saw_receipt=True)
            if req.action == "check_account":
                assert req.verify_online is True
                await on_event(make_receipt_event("success", message="online ok"))
                return RunnerResult(exit_code=0, saw_receipt=True)
            raise AssertionError(f"Unexpected action: {req.action}")

        video = tmp_path / "v.mp4"
        video.write_bytes(b"mp4")
        db = Database(tmp_path / "state.db")
        db.init_schema()
        svc = ControlPlaneService(db, tmp_path / "profiles")
        acc = svc.create_account("douyin", "DY", account_id="acc_dy_rec")
        _write_storage_state(Path(acc["profile_dir"]))
        batch = svc.create_batch_with_jobs(
            title_hint="Auto Recover",
            video_path=str(video),
            video_sha256="a" * 64,
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Test"}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        adapter = _ScriptedAdapter(_handler)
        scheduler = JobScheduler(
            service=svc,
            adapter=adapter,
            event_bus=EventBus(),
            poll_interval=0.05,
            check_media_exists=False,
        )
        scheduler.start()
        try:
            for _ in range(80):
                if svc.get_job(job_id)["status"] == "success":
                    break
                await asyncio.sleep(0.05)
            final = svc.get_job(job_id)
            assert final["status"] == "success"
            assert final["work_id"] == "w_ok_1"
            assert [c.action for c in adapter.calls] == [
                "publish_video",
                "seed_browser_profile",
                "check_account",
                "publish_video",
            ]
        finally:
            await scheduler.stop()
            db.close()

    asyncio.run(_run())


def test_scheduler_pre_commit_auth_recover_failed_does_not_retry_publish(tmp_path: Path) -> None:
    async def _run() -> None:
        async def _handler(req: RunnerRequest, on_event: EventCallback, _idx: int) -> RunnerResult:
            if req.action == "publish_video":
                await on_event(make_error_event("auth_required", "cookie 失效"))
                return RunnerResult(exit_code=1, saw_error=True, saw_commit_point=False)
            if req.action == "seed_browser_profile":
                await on_event(make_receipt_event("success", message="seeded"))
                return RunnerResult(exit_code=0, saw_receipt=True)
            if req.action == "check_account":
                await on_event(make_error_event("auth_required", "仍未登录"))
                return RunnerResult(exit_code=1, saw_error=True)
            raise AssertionError(f"Unexpected action: {req.action}")

        video = tmp_path / "v.mp4"
        video.write_bytes(b"mp4")
        db = Database(tmp_path / "state.db")
        db.init_schema()
        svc = ControlPlaneService(db, tmp_path / "profiles")
        acc = svc.create_account("baijiahao", "BJH", account_id="acc_bjh_rec")
        _write_storage_state(Path(acc["profile_dir"]), domain=".baidu.com")
        batch = svc.create_batch_with_jobs(
            title_hint="Recover Fail",
            video_path=str(video),
            video_sha256="b" * 64,
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Test"}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        adapter = _ScriptedAdapter(_handler)
        scheduler = JobScheduler(
            service=svc,
            adapter=adapter,
            event_bus=EventBus(),
            poll_interval=0.05,
            check_media_exists=False,
        )
        scheduler.start()
        try:
            for _ in range(80):
                if svc.get_job(job_id)["status"] == "failed":
                    break
                await asyncio.sleep(0.05)
            final = svc.get_job(job_id)
            assert final["status"] == "failed"
            assert final["error_code"] == "auth_required"
            assert "重新扫码" in (final["error_detail"] or "")
            assert svc.get_account(acc["id"])["health_status"] == "auth_required"
            assert [c.action for c in adapter.calls] == [
                "publish_video",
                "seed_browser_profile",
                "check_account",
            ]
        finally:
            await scheduler.stop()
            db.close()

    asyncio.run(_run())


def test_scheduler_post_commit_auth_required_never_recovers_or_retries(tmp_path: Path) -> None:
    async def _run() -> None:
        async def _handler(req: RunnerRequest, on_event: EventCallback, _idx: int) -> RunnerResult:
            await on_event(make_commit_point_event("clicked publish"))
            await on_event(make_error_event("auth_required", "提交后掉线"))
            return RunnerResult(exit_code=1, saw_error=True, saw_commit_point=True)

        video = tmp_path / "v.mp4"
        video.write_bytes(b"mp4")
        db = Database(tmp_path / "state.db")
        db.init_schema()
        svc = ControlPlaneService(db, tmp_path / "profiles")
        acc = svc.create_account("douyin", "DY", account_id="acc_dy_post")
        _write_storage_state(Path(acc["profile_dir"]))
        batch = svc.create_batch_with_jobs(
            title_hint="Post Commit",
            video_path=str(video),
            video_sha256="c" * 64,
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Test"}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        adapter = _ScriptedAdapter(_handler)
        scheduler = JobScheduler(
            service=svc,
            adapter=adapter,
            event_bus=EventBus(),
            poll_interval=0.05,
            check_media_exists=False,
        )
        scheduler.start()
        try:
            for _ in range(80):
                if svc.get_job(job_id)["status"] == "unknown":
                    break
                await asyncio.sleep(0.05)
            final = svc.get_job(job_id)
            assert final["status"] == "unknown"
            assert [c.action for c in adapter.calls] == ["publish_video"]
        finally:
            await scheduler.stop()
            db.close()

    asyncio.run(_run())


def test_has_syncable_local_cookies_and_browser_hook_resync(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine_runtime"))
    valid_dir = tmp_path / "valid"
    _write_storage_state(valid_dir, domain=".douyin.com", expires_offset=3600.0)
    assert has_syncable_local_cookies("douyin", valid_dir) is True

    expired_dir = tmp_path / "expired"
    _write_storage_state(expired_dir, domain=".douyin.com", expires_offset=-100.0)
    assert has_syncable_local_cookies("douyin", expired_dir) is False

    assert has_syncable_local_cookies("bilibili", valid_dir) is False
    assert is_account_mismatch_error("当前账号与账号绑定平台 UID 不一致") is True
    assert is_account_mismatch_error("cookie 失效") is False

    # Verify browser_hook refreshes overlapping cookies when seed_state is newer than marker (async & sync)
    vendored = str(Path(__file__).resolve().parents[1] / "src" / "sadou" / "vendor" / "upstream_sau")
    if vendored not in sys.path:
        sys.path.insert(0, vendored)
    from utils.browser_hook import _PersistentBrowserProxy, _SyncPersistentBrowserProxy

    class _FakeAsyncCtx:
        def __init__(self) -> None:
            self.added: list[dict[str, Any]] = []

        async def cookies(self) -> list[dict[str, Any]]:
            return [{"name": "sessionid", "value": "old", "domain": ".douyin.com", "path": "/"}]

        async def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
            self.added.extend(cookies)

    class _FakeSyncCtx:
        def __init__(self) -> None:
            self.added: list[dict[str, Any]] = []

        def cookies(self) -> list[dict[str, Any]]:
            return [{"name": "sessionid", "value": "old", "domain": ".douyin.com", "path": "/"}]

        def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
            self.added.extend(cookies)

    for is_async in (True, False):
        norm_dir = tmp_path / ("bp_async" if is_async else "bp_sync")
        norm_dir.mkdir(parents=True)
        marker = norm_dir / ".sau_cookie_migrated.json"
        marker.write_text(json.dumps({"status": "migrated", "count": 1}), encoding="utf-8")
        seed = _write_storage_state(tmp_path / ("seed_a" if is_async else "seed_s"))
        now = time.time()
        os.utime(marker, (now - 100, now - 100))
        os.utime(seed, (now, now))
        if is_async:
            proxy = _PersistentBrowserProxy(
                browser_type=None,
                orig_launch=None,
                orig_launch_persistent=None,
                norm_dir=str(norm_dir),
                launch_kwargs={},
            )
            fake_ctx = _FakeAsyncCtx()
            asyncio.run(proxy._maybe_migrate_seed_cookies(fake_ctx, str(seed)))
            assert len(fake_ctx.added) == 1
        else:
            proxy_s = _SyncPersistentBrowserProxy(
                browser_type=None,
                orig_launch=None,
                orig_launch_persistent=None,
                norm_dir=str(norm_dir),
                launch_kwargs={},
            )
            fake_ctx_s = _FakeSyncCtx()
            proxy_s._maybe_migrate_seed_cookies(fake_ctx_s, str(seed))
            assert len(fake_ctx_s.added) == 1
