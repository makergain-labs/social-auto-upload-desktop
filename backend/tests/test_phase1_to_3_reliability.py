from __future__ import annotations

import asyncio
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from sau_desktop.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.db import Database
from sau_desktop.events import EventBus
from sau_desktop.policies import resolve_cover_for_platform, resolve_schedule_strategy, validate_publish_payload
from sau_desktop.protocol import RunnerEvent, RunnerRequest
from sau_desktop.scheduler import JobScheduler
from sau_desktop.security import generate_token
from sau_desktop.service import ControlPlaneService
from sau_desktop.state_machine import JobStatus
from sau_desktop.upstream_bridge import build_upstream_command


class _RecordingAdapter(EngineAdapter):
    name = "recording"
    supported_platforms = frozenset({"douyin", "tencent", "bilibili", "wechat", "weibo"})

    def __init__(self) -> None:
        self.requests: list[RunnerRequest] = []

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        self.requests.append(request)
        await on_event(RunnerEvent(event="receipt", status="success", work_id=f"real_{request.job_id}"))
        return RunnerResult(exit_code=0, saw_receipt=True)


class _SpyNotifier:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def notify(self, event: str, *, title: str, **kwargs) -> dict:
        self.calls.append((event, title))
        return {"desktop_sent": True}


def test_dry_run_excluded_from_analytics_health_notifier_and_cooldown(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    notifier = _SpyNotifier()
    acc = svc.create_account("tencent", "视频号测试", account_id="acc_wx_ch")

    # Dry-run batch executes and succeeds
    batch = svc.create_batch_with_jobs(
        title_hint="模拟演练",
        video_path=str(tmp_path / "v.mp4"),
        video_sha256="sha_dry_only",
        jobs_spec=[{"account_id": acc["id"], "payload": {"title": "模拟演练", "dry_run": True}}],
    )
    job_id = batch["jobs"][0]["id"]

    async def _run() -> None:
        scheduler = JobScheduler(
            service=svc,
            adapter=_RecordingAdapter(),
            event_bus=EventBus(),
            notifier=notifier,
            poll_interval=0.03,
        )
        scheduler.start()
        try:
            for _ in range(50):
                if svc.get_job(job_id)["status"] == "success":
                    break
                await asyncio.sleep(0.03)
        finally:
            await scheduler.stop()

    asyncio.run(_run())

    assert svc.get_account(acc["id"])["health_status"] == "unknown"
    assert notifier.calls == []

    ov = svc.analytics_overview()
    assert ov["kpi"]["total_works"] == 0
    assert ov["kpi"]["total_jobs"] == 0
    assert ov["kpi"]["has_terminal_jobs"] is False
    assert ov["kpi"]["dry_run_works"] == 1
    assert ov["kpi"]["dry_run_jobs"] == 1

    # Explicit include_dry_run=True still returns it
    ov_inc = svc.analytics_overview(include_dry_run=True)
    assert ov_inc["kpi"]["total_works"] == 1

    # Preflight cooldown ignores dry-run successes
    pf = svc.validate_batch_preflight(
        content_type="video",
        video_path="/tmp/a.mp4",
        title="合法的测试标题",
        dry_run=True,
        account_ids=[acc["id"]],
    )
    warnings = pf["accounts"][0]["warnings"]
    assert not any("24 小时内" in w or "建议间隔" in w for w in warnings)
    db.close()


def test_cover_resolution_parity_across_reversed_cover_map_order(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc = svc.create_account("tencent", "视频号", account_id="acc_tx")

    # Put landscape 16:9 FIRST in dict insertion order; tencent requires portrait 3:4
    cover_map = {
        "16:9": "/covers/wide_16_9.png",
        "4:3": "/covers/std_4_3.png",
        "3:4": "/covers/tall_3_4.png",
    }

    pf = svc.validate_batch_preflight(
        content_type="video",
        video_path="/tmp/demo.mp4",
        title="环湖骑行路线",
        cover_map=cover_map,
        dry_run=True,
        account_ids=[acc["id"]],
    )
    preflight_cover = pf["accounts"][0]["resolved_cover"]
    assert preflight_cover["path"] == "/covers/tall_3_4.png"
    assert preflight_cover["slot_label"] == "3:4 竖版封面"

    # Explicit per-account custom cover wins over cover_map
    custom = resolve_cover_for_platform("tencent", cover_map, explicit_cover_path="/covers/custom.png")
    assert custom["path"] == "/covers/custom.png"
    assert custom["slot"] == "custom"

    adapter = _RecordingAdapter()
    batch = svc.create_batch_with_jobs(
        title_hint="封面一致性测试",
        video_path="/tmp/demo.mp4",
        video_sha256="sha_cover_test",
        cover_map=cover_map,
        jobs_spec=[{"account_id": acc["id"], "payload": {"title": "环湖骑行路线", "dry_run": True}}],
    )
    job_id = batch["jobs"][0]["id"]

    async def _run() -> None:
        scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus(), poll_interval=0.03)
        scheduler.start()
        try:
            for _ in range(50):
                if svc.get_job(job_id)["status"] == "success":
                    break
                await asyncio.sleep(0.03)
        finally:
            await scheduler.stop()

    asyncio.run(_run())
    assert len(adapter.requests) == 1
    assert adapter.requests[0].cover_path == preflight_cover["path"] == "/covers/tall_3_4.png"
    db.close()


def test_preflight_blocks_missing_video_and_unlogged_in_accounts(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc = svc.create_account("douyin", "抖音主号", account_id="acc_dy_pf")

    # Missing video + unlogged-in account in live mode -> blocked
    pf = svc.validate_batch_preflight(
        content_type="video",
        video_path="",
        title="测试视频",
        dry_run=False,
        account_ids=[acc["id"]],
    )
    assert pf["ok"] is False
    errs = pf["accounts"][0]["errors"]
    assert any("视频文件" in e for e in errs)
    assert any("尚未登录" in e for e in errs)

    # Human-readable cover warning (no raw portrait_3_4 key leaked)
    res = validate_publish_payload("tencent", content_type="video", video_path="/tmp/v.mp4", title="合法的标题")
    assert all("portrait_3_4" not in w and "landscape_4_3" not in w for w in res["warnings"])
    assert any("3:4 竖版封面" in w for w in res["warnings"])
    db.close()


def test_split_schedule_strategy_with_fake_clock(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc_bili = svc.create_account("bilibili", "B站", account_id="acc_bili")
    acc_weibo = svc.create_account("weibo", "微博", account_id="acc_weibo")

    assert resolve_schedule_strategy("bilibili") == "platform"
    assert resolve_schedule_strategy("weibo") == "local"

    base_now = (datetime.now(timezone.utc) + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    future_time = (base_now + timedelta(hours=3)).isoformat()
    expired_time = (base_now - timedelta(hours=1)).isoformat()

    # Upstream CLI omits --schedule when schedule_strategy == "local"
    local_req = RunnerRequest(
        action="publish_video",
        platform="weibo",
        profile_dir=str(tmp_path),
        video_path="/tmp/v.mp4",
        publish_mode="scheduled",
        schedule_strategy="local",
        scheduled_at=future_time,
    )
    cmd_local, _ = build_upstream_command(local_req, work_dir=tmp_path, sau_bin=["sau"])
    assert "--schedule" not in cmd_local

    plat_req = RunnerRequest(
        action="publish_video",
        platform="bilibili",
        profile_dir=str(tmp_path),
        video_path="/tmp/v.mp4",
        publish_mode="scheduled",
        schedule_strategy="platform",
        scheduled_at=future_time,
    )
    cmd_plat, _ = build_upstream_command(plat_req, work_dir=tmp_path, sau_bin=["sau"])
    assert "--schedule" in cmd_plat

    batch = svc.create_batch_with_jobs(
        title_hint="混合排期",
        video_path="/tmp/v.mp4",
        video_sha256="sha_sched_split",
        jobs_spec=[
            {
                "account_id": acc_bili["id"],
                "payload": {"publish_mode": "scheduled", "schedule_strategy": "platform", "scheduled_at": future_time},
            },
            {
                "account_id": acc_weibo["id"],
                "payload": {"publish_mode": "scheduled", "schedule_strategy": "local", "scheduled_at": future_time},
            },
        ],
    )
    bili_job_id = next(j["id"] for j in batch["jobs"] if j["platform"] == "bilibili")
    weibo_job_id = next(j["id"] for j in batch["jobs"] if j["platform"] == "weibo")

    # Expired platform job fails cleanly
    exp_batch = svc.create_batch_with_jobs(
        title_hint="已过期排期",
        video_path="/tmp/v2.mp4",
        video_sha256="sha_sched_exp",
        allow_past_schedule=True,
        jobs_spec=[
            {
                "account_id": acc_bili["id"],
                "payload": {"publish_mode": "scheduled", "schedule_strategy": "platform", "scheduled_at": expired_time},
            },
        ],
    )
    exp_job_id = exp_batch["jobs"][0]["id"]

    adapter = _RecordingAdapter()
    scheduler = JobScheduler(
        service=svc,
        adapter=adapter,
        event_bus=EventBus(),
        missed_schedule_grace_seconds=600,
        clock=lambda: base_now,
    )

    async def _step() -> None:
        scheduler._dispatch_due_jobs()
        await asyncio.sleep(0.1)

    asyncio.run(_step())

    # Bilibili (platform) dispatches immediately; Weibo (local) waits!
    assert svc.get_job(bili_job_id)["status"] == "success"
    assert svc.get_job(weibo_job_id)["status"] == "queued"
    assert svc.get_job(exp_job_id)["status"] == "failed"
    assert "已过" in (svc.get_job(exp_job_id)["error_detail"] or "")

    # Advance clock past missed grace window -> local job fails safely instead of silently posting late
    late_now = base_now + timedelta(hours=5)
    scheduler_late = JobScheduler(
        service=svc,
        adapter=adapter,
        event_bus=EventBus(),
        missed_schedule_grace_seconds=600,
        clock=lambda: late_now,
    )

    async def _step_late() -> None:
        scheduler_late._dispatch_due_jobs()
        await asyncio.sleep(0.05)

    asyncio.run(_step_late())
    assert svc.get_job(weibo_job_id)["status"] == "failed"
    assert "错过" in (svc.get_job(weibo_job_id)["error_detail"] or "")
    db.close()


def test_templates_drafts_media_dims_reschedule_and_relink(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17875)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17875)
    headers = {"Authorization": f"Bearer {token}"}

    # Build a minimal valid PNG header with 1080x1440 (3:4 portrait)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">IIBBBBB", 1080, 1440, 8, 2, 0, 0, 0)
        + b"\x00\x00\x00\x00"
    )
    img_path = tmp_path / "portrait.png"
    img_path.write_bytes(png_bytes)

    with TestClient(app, base_url="http://127.0.0.1:17875") as client:
        insp = client.post("/api/v1/media/inspect", headers=headers, json={"path": str(img_path)})
        assert insp.status_code == 200
        assert insp.json()["width"] == 1080
        assert insp.json()["height"] == 1440
        assert insp.json()["cover_ratio"] == "3:4"

        # /api/v1/media/file preview endpoint
        media_resp = client.get("/api/v1/media/file", headers=headers, params={"path": str(img_path)})
        assert media_resp.status_code == 200
        assert media_resp.headers["content-type"] == "image/png"

        # Templates CRUD
        tpl = client.post(
            "/api/v1/templates",
            headers=headers,
            json={"name": "财经短视频", "content_type": "video", "category": "财经", "tags": ["财经", "复盘"]},
        )
        assert tpl.status_code == 201
        tid = tpl.json()["id"]
        assert len(client.get("/api/v1/templates", headers=headers).json()) == 1
        upd = client.patch(f"/api/v1/templates/{tid}", headers=headers, json={"category": "商业"})
        assert upd.json()["category"] == "商业"
        assert client.delete(f"/api/v1/templates/{tid}", headers=headers).status_code == 200

        # Drafts CRUD + duplicate
        dft = client.post(
            "/api/v1/drafts",
            headers=headers,
            json={"title": "环湖骑行草稿", "content_type": "video", "data": {"title": "环湖骑行草稿"}},
        )
        assert dft.status_code == 201
        did = dft.json()["id"]
        dup = client.post(f"/api/v1/drafts/{did}/duplicate", headers=headers)
        assert dup.status_code == 201
        assert "副本" in dup.json()["title"]
        assert len(client.get("/api/v1/drafts", headers=headers).json()) == 2
        assert client.delete(f"/api/v1/drafts/{did}", headers=headers).status_code == 200

        # Reschedule & Relink Media
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "bilibili", "display_name": "B站号"},
        ).json()
        initial_sched = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "待改期稿件",
                "video_path": "/old/missing.mp4",
                "video_sha256": "sha_rs_1",
                "jobs": [
                    {
                        "account_id": acc["id"],
                        "payload": {"publish_mode": "scheduled", "scheduled_at": initial_sched},
                    }
                ],
            },
        ).json()
        jid = batch["jobs"][0]["id"]
        dt_future = (datetime.now(timezone.utc) + timedelta(days=2)).replace(second=0, microsecond=0)
        new_time = dt_future.replace(minute=(dt_future.minute // 5) * 5).isoformat()
        rs = client.post(
            f"/api/v1/jobs/{jid}/reschedule",
            headers=headers,
            json={"scheduled_at": new_time, "publish_mode": "scheduled"},
        )
        assert rs.status_code == 200
        assert rs.json()["payload"]["scheduled_at"] == new_time

        new_video = tmp_path / "found.mp4"
        new_video.write_bytes(b"real-relink-video-bytes")
        rl = client.post(
            f"/api/v1/batches/{batch['id']}/relink-media",
            headers=headers,
            json={"video_path": str(new_video)},
        )
        assert rl.status_code == 200
        assert rl.json()["video_path"] == str(new_video)
