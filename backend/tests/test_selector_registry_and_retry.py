from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from sadou.adapters.base import RunnerResult
from sadou.app import create_app
from sadou.config import Settings
from sadou.db import Database
from sadou.events import EventBus
from sadou.protocol import RunnerEvent, RunnerRequest, make_error_event, make_progress_event, make_receipt_event
from sadou.scheduler import JobScheduler
from sadou.service import ControlPlaneService
from sadou.state_machine import JobStatus
from sadou.upstream_bridge import VENDORED_SAU_DIR, _build_env


def _ensure_vendor_path() -> None:
    v = str(VENDORED_SAU_DIR)
    if v not in sys.path:
        sys.path.insert(0, v)


def test_selector_registry_validation_and_override(tmp_path: Path) -> None:
    _ensure_vendor_path()
    from utils.selector_registry import inspect_selector_registry, reload_selector_registry

    override = tmp_path / "selector_registry.json"
    override.write_text(
        json.dumps(
            {
                "baijiahao": {
                    "notice_dismiss_buttons": ["button:has-text('跳过引导')"],
                    "publish_buttons": ["button:has-text('HACK')"],
                    "unknown_key": ["div.foo"],
                    "blocking_popovers": ["javascript:alert(1)", ".ok-popover"],
                }
            }
        ),
        encoding="utf-8",
    )
    info = inspect_selector_registry(override)
    assert info["override_status"] == "active"
    assert "baijiahao.notice_dismiss_buttons" in info["overridden_keys"]
    assert "baijiahao.publish_buttons" not in info["overridden_keys"]
    assert any("受保护选择器" in w for w in info["warnings"])
    assert any("未知选择器键" in w for w in info["warnings"])
    assert any("不安全选择器" in w for w in info["warnings"])

    # Invalid JSON falls back safely
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    bad_info = inspect_selector_registry(bad)
    assert bad_info["override_status"] == "invalid"
    assert bad_info["errors"]

    reload_selector_registry()


def test_upstream_bridge_env_and_system_endpoint(tmp_path: Path, monkeypatch) -> None:
    settings = Settings(home_dir=tmp_path / "sadou-home", port=17865)
    profile_dir = settings.profiles_dir / "acc_1"
    profile_dir.mkdir(parents=True)
    req = RunnerRequest(
        action="check_account",
        job_id="j1",
        account_id="acc_1",
        platform="douyin",
        profile_dir=str(profile_dir),
    )

    # Inherited env var must be cleared when override file does not exist
    monkeypatch.setenv("SAU_SELECTOR_REGISTRY_PATH", "/tmp/stale-override.json")
    env_missing = _build_env(req, platform="douyin", headless=True)
    assert "SAU_SELECTOR_REGISTRY_PATH" not in env_missing

    # Present regular file must be injected
    override_file = settings.selector_registry_override_path
    override_file.write_text(json.dumps({"baijiahao": {"notice_dismiss_buttons": ["button.x"]}}), encoding="utf-8")
    env_present = _build_env(req, platform="douyin", headless=True)
    assert env_present["SAU_SELECTOR_REGISTRY_PATH"] == str(override_file)

    app = create_app(settings, token="test-token", bound_port=17865)
    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        res = client.get("/api/v1/system/selector-registry", headers={"Authorization": "Bearer test-token"})
        assert res.status_code == 200
        data = res.json()
        assert data["override_status"] == "active"
        assert data["effective_timing"] == "next_job"


class _FakeAdapter:
    name = "fake"

    def __init__(self, script: list[tuple[list[RunnerEvent], RunnerResult]]) -> None:
        self._script = list(script)
        self.calls = 0

    async def run(self, request: RunnerRequest, on_event, cancel_event=None) -> RunnerResult:
        _ = request
        _ = cancel_event
        events, result = self._script[self.calls]
        self.calls += 1
        for evt in events:
            await on_event(evt)
        return result


def _setup_scheduler(tmp_path: Path, platform: str, adapter: _FakeAdapter):
    db = Database(tmp_path / "sched.db")
    db.init_schema()
    svc = ControlPlaneService(db, profiles_dir=tmp_path / "profiles")
    acc = svc.create_account(platform=platform, display_name="测试")
    batch = svc.create_batch_with_jobs(
        title_hint="demo",
        video_path=str(tmp_path / "demo.mp4"),
        video_sha256="b" * 64,
        jobs_spec=[{"account_id": acc["id"], "payload": {"title": "demo"}}],
    )
    job = batch["jobs"][0]
    bus = EventBus()
    sched = JobScheduler(
        service=svc,
        adapter=adapter,  # type: ignore[arg-type]
        event_bus=bus,
        transient_retry_backoff_seconds=0.0,
        transient_retry_jitter_seconds=0.0,
    )
    return db, svc, sched, job, batch


def test_scheduler_pre_commit_transient_retry_succeeds(tmp_path: Path) -> None:
    adapter = _FakeAdapter(
        [
            (
                [make_progress_event(30, "uploading"), make_error_event("network", "reset")],
                RunnerResult(exit_code=1, saw_error=True, saw_commit_point=False),
            ),
            (
                [make_receipt_event(status="success", work_id="w1", work_url="https://example.com/1")],
                RunnerResult(exit_code=0),
            ),
        ]
    )
    db, svc, sched, job, batch = _setup_scheduler(tmp_path, "douyin", adapter)
    try:
        asyncio.run(sched._execute_job(job, batch, asyncio.Event()))
        assert adapter.calls == 2
        assert svc.get_job(job["id"])["status"] == JobStatus.SUCCESS.value
    finally:
        db.close()


def test_scheduler_never_retries_after_commit_point_or_api_timeout(tmp_path: Path) -> None:
    # 1. Post-commit error must become UNKNOWN without retry
    post_adapter = _FakeAdapter(
        [
            (
                [make_error_event("network", "dropped")],
                RunnerResult(exit_code=1, saw_error=True, saw_commit_point=True),
            ),
        ]
    )
    db1, svc1, sched1, job1, batch1 = _setup_scheduler(tmp_path / "c1", "douyin", post_adapter)
    try:
        asyncio.run(sched1._execute_job(job1, batch1, asyncio.Event()))
        assert post_adapter.calls == 1
        assert svc1.get_job(job1["id"])["status"] == JobStatus.UNKNOWN.value
    finally:
        db1.close()

    # 2. Official API platform TIMEOUT (reported under ErrorCode.NETWORK) must NOT retry
    yt_adapter = _FakeAdapter(
        [
            (
                [make_progress_event(80, "uploading"), make_error_event("network", "read timed out")],
                RunnerResult(exit_code=1, saw_error=True, saw_commit_point=False),
            ),
        ]
    )
    db2, svc2, sched2, job2, batch2 = _setup_scheduler(tmp_path / "c2", "youtube", yt_adapter)
    try:
        asyncio.run(sched2._execute_job(job2, batch2, asyncio.Event()))
        assert yt_adapter.calls == 1
        assert svc2.get_job(job2["id"])["status"] == JobStatus.FAILED.value
    finally:
        db2.close()


def test_scheduler_cancels_during_retry_backoff(tmp_path: Path) -> None:
    db = Database(tmp_path / "cancel.db")
    db.init_schema()
    svc = ControlPlaneService(db, profiles_dir=tmp_path / "profiles")
    acc = svc.create_account(platform="douyin", display_name="测试")
    batch = svc.create_batch_with_jobs(
        title_hint="demo",
        video_path=str(tmp_path / "demo.mp4"),
        video_sha256="c" * 64,
        jobs_spec=[{"account_id": acc["id"], "payload": {"title": "demo"}}],
    )
    job = batch["jobs"][0]
    cancel_evt = asyncio.Event()

    adapter = _FakeAdapter(
        [
            (
                [make_progress_event(10, "navigating"), make_error_event("network", "slow timeout")],
                RunnerResult(exit_code=1, saw_error=True, saw_commit_point=False),
            ),
        ]
    )
    sched = JobScheduler(
        service=svc,
        adapter=adapter,  # type: ignore[arg-type]
        event_bus=EventBus(),
        transient_retry_backoff_seconds=5.0,
        transient_retry_jitter_seconds=0.0,
    )

    async def _run() -> None:
        task = asyncio.create_task(sched._execute_job(job, batch, cancel_evt))
        await asyncio.sleep(0.05)
        cancel_evt.set()
        await asyncio.wait_for(task, timeout=2.0)

    try:
        asyncio.run(_run())
        assert adapter.calls == 1
        assert svc.get_job(job["id"])["status"] == JobStatus.CANCELLED.value
    finally:
        db.close()
