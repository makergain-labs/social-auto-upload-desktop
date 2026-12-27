from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from sadou.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sadou.adapters.sau_adapter import SauAdapter
from sadou.app import create_app
from sadou.config import Settings
from sadou.db import Database
from sadou.events import EventBus
from sadou.protocol import RunnerEvent, RunnerRequest, make_commit_point_event
from sadou.scheduler import JobScheduler
from sadou.security import generate_token
from sadou.service import ControlPlaneService
from sadou.state_machine import JobStatus


class _CrashAfterCommitAdapter(EngineAdapter):
    name = "crash_after_commit"
    supported_platforms = frozenset({"douyin"})

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        await on_event(make_commit_point_event("clicked publish"))
        return RunnerResult(exit_code=137, saw_commit_point=True, stderr_tail="SIGKILL")


class _TimingAdapter(EngineAdapter):
    name = "timing"
    supported_platforms = frozenset({"douyin", "bilibili"})

    def __init__(self) -> None:
        self.events: list[tuple[str, str, float]] = []

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        self.events.append((request.job_id, "start", time.monotonic()))
        await asyncio.sleep(0.08)
        self.events.append((request.job_id, "end", time.monotonic()))
        await on_event(
            RunnerEvent(event="receipt", status="success", work_id=f"w_{request.job_id}")
        )
        return RunnerResult(exit_code=0, saw_receipt=True)


def test_real_sau_runner_dry_run_end_to_end(tmp_path: Path) -> None:
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"fake-video-bytes")

    async def _run() -> None:
        db = Database(tmp_path / "state.db")
        db.init_schema()
        svc = ControlPlaneService(db, tmp_path / "profiles")
        acc = svc.create_account("douyin", "DY Test", account_id="acc_dy")
        batch = svc.create_batch_with_jobs(
            title_hint="Dry Run Test",
            video_path=str(video),
            video_sha256="sha_dry_1",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Test", "dry_run": True}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        bus = EventBus()
        scheduler = JobScheduler(
            service=svc,
            adapter=SauAdapter(),
            event_bus=bus,
            poll_interval=0.05,
        )
        scheduler.start()
        try:
            for _ in range(80):
                job = svc.get_job(job_id)
                if job["status"] == "success":
                    break
                await asyncio.sleep(0.05)
            final = svc.get_job(job_id)
            assert final["status"] == "success"
            assert final["clicked_publish"] is True
            assert final["work_id"].startswith("dryrun_douyin_")
            # P0 fix: dry-run simulations MUST NOT mark accounts as logged-in ("ok").
            assert svc.get_account(acc["id"])["health_status"] == "unknown"
            logs = svc.get_job_logs(job_id)
            assert any("commit_point" in l["message"] for l in logs)
        finally:
            await scheduler.stop()
            db.close()

    asyncio.run(_run())


def test_crash_after_commit_point_moves_job_to_unknown(tmp_path: Path) -> None:
    async def _run() -> None:
        db = Database(tmp_path / "state.db")
        db.init_schema()
        svc = ControlPlaneService(db, tmp_path / "profiles")
        acc = svc.create_account("douyin", "DY", account_id="acc_dy")
        batch = svc.create_batch_with_jobs(
            title_hint="Crash Test",
            video_path="/tmp/v.mp4",
            video_sha256="sha_crash_2",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Boom"}}],
        )
        job_id = batch["jobs"][0]["id"]
        scheduler = JobScheduler(
            service=svc,
            adapter=_CrashAfterCommitAdapter(),
            event_bus=EventBus(),
            poll_interval=0.05,
        )
        scheduler.start()
        try:
            for _ in range(50):
                if svc.get_job(job_id)["status"] == "unknown":
                    break
                await asyncio.sleep(0.04)
            final = svc.get_job(job_id)
            assert final["status"] == "unknown"
            assert final["clicked_publish"] is True
        finally:
            await scheduler.stop()
            db.close()

    asyncio.run(_run())


def test_same_platform_jobs_are_serialized(tmp_path: Path) -> None:
    async def _run() -> None:
        db = Database(tmp_path / "state.db")
        db.init_schema()
        svc = ControlPlaneService(db, tmp_path / "profiles")
        a1 = svc.create_account("douyin", "DY 1", account_id="acc_1")
        a2 = svc.create_account("douyin", "DY 2", account_id="acc_2")
        batch = svc.create_batch_with_jobs(
            title_hint="Serial Test",
            video_path="/tmp/v.mp4",
            video_sha256="sha_serial",
            jobs_spec=[
                {"account_id": a1["id"], "payload": {"title": "One"}},
                {"account_id": a2["id"], "payload": {"title": "Two"}},
            ],
        )
        ids = [j["id"] for j in batch["jobs"]]
        adapter = _TimingAdapter()
        scheduler = JobScheduler(
            service=svc,
            adapter=adapter,
            event_bus=EventBus(),
            max_concurrency=2,
            poll_interval=0.03,
        )
        scheduler.start()
        try:
            for _ in range(80):
                if all(svc.get_job(jid)["status"] == "success" for jid in ids):
                    break
                await asyncio.sleep(0.03)
            assert len(adapter.events) == 4
            # First job must end before second job starts.
            assert adapter.events[0][1] == "start"
            assert adapter.events[1][1] == "end"
            assert adapter.events[1][0] == adapter.events[0][0]
            assert adapter.events[2][1] == "start"
            assert adapter.events[2][2] >= adapter.events[1][2]
        finally:
            await scheduler.stop()
            db.close()

    asyncio.run(_run())


def test_queued_job_of_closed_platform_is_refused_without_running(tmp_path: Path) -> None:
    """A Xiaohongshu job left in the queue by an older version must never reach the engine."""

    async def _run() -> None:
        db = Database(tmp_path / "state.db")
        db.init_schema()
        svc = ControlPlaneService(db, tmp_path / "profiles")
        acc = svc.create_account("douyin", "DY", account_id="acc_1")
        batch = svc.create_batch_with_jobs(
            title_hint="Old job",
            video_path="/tmp/v.mp4",
            video_sha256="sha_closed",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Old"}}],
        )
        job_id = batch["jobs"][0]["id"]
        with db.transaction() as conn:
            conn.execute("UPDATE accounts SET platform = 'xiaohongshu' WHERE id = ?", (acc["id"],))
            conn.execute("UPDATE publish_jobs SET platform = 'xiaohongshu' WHERE id = ?", (job_id,))
        adapter = _TimingAdapter()
        scheduler = JobScheduler(
            service=svc, adapter=adapter, event_bus=EventBus(), max_concurrency=1, poll_interval=0.03
        )
        scheduler.start()
        try:
            for _ in range(80):
                if svc.get_job(job_id)["status"] == "failed":
                    break
                await asyncio.sleep(0.03)
            job = svc.get_job(job_id)
            assert job["status"] == "failed"
            assert "暂不支持自动投稿" in job["error_detail"]
            assert adapter.events == []
        finally:
            await scheduler.stop()
            db.close()

    asyncio.run(_run())


def test_check_account_and_diagnostic_bundle_redaction(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17865)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865, enable_scheduler=False)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "Main", "account_id": "acc_chk"},
        ).json()

        # No storage_state.json -> auth_required
        check_fail = client.post("/api/v1/accounts/acc_chk/check", headers=headers)
        assert check_fail.status_code == 200
        assert check_fail.json()["ok"] is False
        assert check_fail.json()["health_status"] == "auth_required"

        # Seed storage_state.json on quarantined account -> local check MUST stay auth_required (R3-B01)
        state_file = Path(acc["profile_dir"]) / "storage_state.json"
        state_file.write_text(
            json.dumps({"cookies": [{"name": "sid", "value": "123", "domain": ".douyin.com"}]})
        )
        check_quarantined = client.post("/api/v1/accounts/acc_chk/check", headers=headers)
        assert check_quarantined.status_code == 200
        assert check_quarantined.json()["ok"] is False
        assert check_quarantined.json()["health_status"] == "auth_required"

        # Fresh (non-quarantined) account with valid domain cookie -> local check ok
        acc_fresh = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "Fresh", "account_id": "acc_chk_fresh"},
        ).json()
        (Path(acc_fresh["profile_dir"]) / "storage_state.json").write_text(
            json.dumps({"cookies": [{"name": "sid", "value": "123", "domain": ".douyin.com"}]})
        )
        check_ok = client.post("/api/v1/accounts/acc_chk_fresh/check", headers=headers)
        assert check_ok.status_code == 200
        assert check_ok.json()["ok"] is True
        assert check_ok.json()["health_status"] == "ok"

        # Diagnostic bundle redacts secrets and home dir
        batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "Redact",
                "video_path": str(Path.home() / "movie.mp4"),
                "video_sha256": "sha_redact",
                "jobs": [{"account_id": "acc_chk_fresh", "payload": {"title": "R"}}],
            },
        ).json()
        job_id = batch["jobs"][0]["id"]
        app.state.service.append_job_log(
            job_id,
            "error",
            f"failed reading {Path.home()}/secret with Bearer supersecret123 cookie=abcxyz",
        )
        bundle = client.post(f"/api/v1/jobs/{job_id}/diagnostic-bundle", headers=headers)
        assert bundle.status_code == 200
        blob = json.dumps(bundle.json())
        assert "supersecret123" not in blob
        assert "abcxyz" not in blob
        assert str(Path.home()) not in blob
        assert "<REDACTED>" in blob
        assert "<USER_HOME>" in blob


def test_sse_events_route_requires_auth_and_streams(tmp_path: Path) -> None:
    import asyncio
    from sadou.events import EventBus

    async def _run() -> None:
        bus = EventBus()
        gen = bus.subscribe()
        first = await anext(gen)
        assert first.startswith(": connected")
        bus.publish("job_updated", {"id": "job_1", "status": "running"})
        second = await anext(gen)
        assert "event: job_updated" in second
        assert '"job_1"' in second
        await gen.aclose()

    asyncio.run(_run())

    settings = Settings(home_dir=tmp_path / "sau", port=17865)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865)
    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        assert client.get("/api/v1/events").status_code == 401
        assert "/api/v1/events" in app.openapi()["paths"]
