"""Regression tests covering V2 review P0 and P1 findings."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sau_desktop.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.db import Database
from sau_desktop.events import EventBus
from sau_desktop.protocol import RunnerEvent, RunnerRequest
from sau_desktop.scheduler import JobScheduler
from sau_desktop.security import generate_token
from sau_desktop.service import ControlPlaneService
from sau_desktop.state_machine import JobStatus
from sau_desktop.upstream_bridge import build_upstream_command


class _RecordingAdapter(EngineAdapter):
    name = "recording_v2"
    supported_platforms = frozenset({"douyin", "tencent", "bilibili", "weibo", "dayu"})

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
        await on_event(RunnerEvent(event="receipt", status="success", work_id=f"w_{request.job_id}"))
        return RunnerResult(exit_code=0, saw_receipt=True)


def test_p0_2_scheduled_missing_time_blocked_across_all_layers(tmp_path: Path) -> None:
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4data")

    settings = Settings(home_dir=tmp_path / "sau", port=17891)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17891)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17891") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "bilibili", "display_name": "B站号"},
        ).json()

        # Layer 1: Preflight blocks scheduled with missing scheduled_at
        pf = client.post(
            "/api/v1/batches/validate",
            headers=headers,
            json={
                "content_type": "video",
                "video_path": str(video),
                "title": "定时缺失时间测试",
                "publish_mode": "scheduled",
                "scheduled_at": None,
                "dry_run": True,
                "account_ids": [acc["id"]],
            },
        ).json()
        assert pf["ok"] is False
        assert any("定时发布" in e for e in pf["accounts"][0]["errors"])

        # Layer 2: Create batch rejects scheduled with empty or invalid time
        r_empty = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "缺时间批次",
                "video_path": str(video),
                "video_sha256": "sha_no_sched",
                "jobs": [{"account_id": acc["id"], "payload": {"publish_mode": "scheduled"}}],
            },
        )
        assert r_empty.status_code == 400

        r_bad = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "非法时间批次",
                "video_path": str(video),
                "video_sha256": "sha_bad_sched",
                "jobs": [
                    {
                        "account_id": acc["id"],
                        "payload": {"publish_mode": "scheduled", "scheduled_at": "not-a-date"},
                    }
                ],
            },
        )
        assert r_bad.status_code == 400

        # Layer 3: Reschedule rejects empty or past scheduled_at
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        created = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "合法定时批次",
                "video_path": str(video),
                "video_sha256": "sha_ok_sched",
                "jobs": [
                    {
                        "account_id": acc["id"],
                        "payload": {"publish_mode": "scheduled", "scheduled_at": future},
                    }
                ],
            },
        ).json()
        jid = created["jobs"][0]["id"]

        r_rs_empty = client.post(
            f"/api/v1/jobs/{jid}/reschedule",
            headers=headers,
            json={"publish_mode": "scheduled", "scheduled_at": None},
        )
        assert r_rs_empty.status_code == 400

        past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        r_rs_past = client.post(
            f"/api/v1/jobs/{jid}/reschedule",
            headers=headers,
            json={"publish_mode": "scheduled", "scheduled_at": past},
        )
        assert r_rs_past.status_code == 400

    # Layer 4: upstream_bridge refuses to emit command without --schedule for platform schedule
    with pytest.raises(ValueError, match="scheduled_at"):
        build_upstream_command(
            RunnerRequest(
                action="publish_video",
                platform="bilibili",
                profile_dir=str(tmp_path),
                video_path=str(video),
                publish_mode="scheduled",
                schedule_strategy="platform",
                scheduled_at=None,
            ),
            work_dir=tmp_path,
            sau_bin=["sau"],
        )

    # Layer 5: Scheduler refuses to dispatch corrupted queued scheduled job lacking scheduled_at
    db = Database(tmp_path / "sched.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc2 = svc.create_account("bilibili", "B站兜底")
    future2 = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()
    b = svc.create_batch_with_jobs(
        title_hint="兜底测试",
        video_path=str(video),
        video_sha256="sha_fallback",
        jobs_spec=[{"account_id": acc2["id"], "payload": {"publish_mode": "scheduled", "scheduled_at": future2}}],
    )
    corrupt_jid = b["jobs"][0]["id"]
    with db.transaction() as conn:
        conn.execute(
            'UPDATE publish_jobs SET payload_json = ? WHERE id = ?',
            ('{"publish_mode": "scheduled"}', corrupt_jid),
        )
    adapter = _RecordingAdapter()
    scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus())
    asyncio.run(asyncio.sleep(0))
    scheduler._dispatch_due_jobs()
    assert len(adapter.requests) == 0
    assert svc.get_job(corrupt_jid)["status"] == JobStatus.FAILED.value
    assert "缺少有效" in (svc.get_job(corrupt_jid)["error_detail"] or "")
    db.close()


def test_p0_3_preflight_validates_file_existence(tmp_path: Path) -> None:
    db = Database(tmp_path / "files.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc = svc.create_account("douyin", "抖音号")

    missing = svc.validate_batch_preflight(
        content_type="video",
        video_path=str(tmp_path / "nonexistent.mp4"),
        title="缺失文件测试",
        dry_run=True,
        check_file_exists=True,
        account_ids=[acc["id"]],
    )
    assert missing["ok"] is False
    assert any("不存在" in e for e in missing["accounts"][0]["errors"])

    real_video = tmp_path / "exists.mp4"
    real_video.write_bytes(b"ok")
    ok_res = svc.validate_batch_preflight(
        content_type="video",
        video_path=str(real_video),
        title="真实文件测试",
        dry_run=True,
        check_file_exists=True,
        account_ids=[acc["id"]],
    )
    assert ok_res["ok"] is True
    db.close()


def test_p0_4_composer_snapshot_roundtrip_and_p1_draft_promote(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17892)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17892)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17892") as client:
        acc_dy = client.post("/api/v1/accounts", headers=headers, json={"platform": "douyin", "display_name": "抖音"}).json()
        acc_bili = client.post("/api/v1/accounts", headers=headers, json={"platform": "bilibili", "display_name": "B站"}).json()
        snap = {
            "title": "环湖骑行路线",
            "description": "通用简介",
            "selectedIds": [acc_dy["id"], acc_bili["id"]],
            "accountOverrides": {
                acc_dy["id"]: {"title": "抖音专属骑行攻略"},
                acc_bili["id"]: {"title": "哔站骑行路线详解"},
            },
        }
        batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "环湖骑行路线",
                "video_path": "/tmp/lake.mp4",
                "video_sha256": "sha_snap_1",
                "dry_run": True,
                "composer_snapshot": snap,
                "jobs": [
                    {"account_id": acc_dy["id"], "payload": {"title": "抖音专属骑行攻略", "dry_run": True}},
                    {"account_id": acc_bili["id"], "payload": {"title": "哔站骑行路线详解", "dry_run": True}},
                ],
            },
        )
        assert batch.status_code == 201
        got = client.get(f"/api/v1/batches/{batch.json()['id']}", headers=headers).json()
        assert got["composer_snapshot"]["accountOverrides"][acc_dy["id"]]["title"] == "抖音专属骑行攻略"
        assert got["composer_snapshot"]["accountOverrides"][acc_bili["id"]]["title"] == "哔站骑行路线详解"

        # P1 draft deduplication: promote_autosave removes autosave_current atomically
        auto = client.post(
            "/api/v1/drafts",
            headers=headers,
            json={"id": "autosave_current", "title": "雨天装备", "content_type": "video", "is_autosave": True, "data": {"title": "雨天装备"}},
        )
        assert auto.status_code == 201
        manual = client.post(
            "/api/v1/drafts",
            headers=headers,
            json={"title": "雨天装备", "content_type": "video", "is_autosave": False, "promote_autosave": True, "data": {"title": "雨天装备"}},
        )
        assert manual.status_code == 201
        all_drafts = client.get("/api/v1/drafts", headers=headers).json()
        assert len(all_drafts) == 1
        assert all_drafts[0]["id"] == manual.json()["id"]
        assert all_drafts[0]["is_autosave"] is False


def test_p1_pause_resume_platform_draft_gates_and_analytics_split(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17893)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17893)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17893") as client:
        svc: ControlPlaneService = app.state.service
        acc = client.post("/api/v1/accounts", headers=headers, json={"platform": "dayu", "display_name": "大鱼号"}).json()

        # 1. Pause & Resume
        future = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
        sched_batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "可暂停排期",
                "video_path": "/tmp/p.mp4",
                "video_sha256": "sha_pause_1",
                "jobs": [{"account_id": acc["id"], "payload": {"publish_mode": "scheduled", "scheduled_at": future}}],
            },
        ).json()
        sched_jid = sched_batch["jobs"][0]["id"]

        p_res = client.post(f"/api/v1/jobs/{sched_jid}/pause", headers=headers)
        assert p_res.status_code == 200
        assert p_res.json()["paused"] is True

        # Scheduler must skip paused job
        adapter = _RecordingAdapter()
        scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus())
        scheduler._dispatch_due_jobs()
        assert len(adapter.requests) == 0

        # Resume succeeds while still in future
        r_res = client.post(f"/api/v1/jobs/{sched_jid}/resume", headers=headers)
        assert r_res.status_code == 200
        assert r_res.json()["paused"] is False

        # Cancel it so it becomes a cancelled real job
        assert client.post(f"/api/v1/jobs/{sched_jid}/cancel", headers=headers).status_code == 200

        # 2. Platform draft gates & receipt transition
        draft_batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "content_type": "article",
                "title_hint": "大鱼平台草稿测试文章",
                "content_body": "# 正文\n\n内容",
                "jobs": [{"account_id": acc["id"], "payload": {"title": "大鱼平台草稿测试文章", "save_draft": True}}],
            },
        ).json()
        draft_jid = draft_batch["jobs"][0]["id"]

        # Queued draft cannot be published yet (409)
        r_blocked = client.post(f"/api/v1/jobs/{draft_jid}/publish-draft", headers=headers)
        assert r_blocked.status_code == 409

        # Mark as successfully saved to platform draft
        svc.transition_job(draft_jid, JobStatus.RUNNING)
        svc.transition_job(draft_jid, JobStatus.SUCCESS, work_id="draft_1")

        # 3. Analytics split BEFORE publishing draft:
        # 1 cancelled + 1 saved-as-draft -> 0 published, has_terminal_jobs False!
        ov_before = client.get("/api/v1/analytics/overview", headers=headers).json()
        assert ov_before["kpi"]["published_works"] == 0
        assert ov_before["kpi"]["published_jobs"] == 0
        assert ov_before["kpi"]["has_terminal_jobs"] is False
        assert ov_before["kpi"]["platform_draft_jobs"] == 1
        assert ov_before["kpi"]["cancelled_jobs"] == 1

        # Confirm draft publish -> flips save_draft=False, draft_published=True
        updated = svc.apply_publish_draft_result(draft_jid, ok=True, work_url="https://example.com/post/1", message="ok")
        assert updated["payload"]["draft_published"] is True
        assert updated["payload"]["save_draft"] is False

        # Second publish-draft call must be rejected (409)
        r_dup = client.post(f"/api/v1/jobs/{draft_jid}/publish-draft", headers=headers)
        assert r_dup.status_code == 409

        # Analytics AFTER publishing draft: 1 published, 100.0% success rate (cancelled excluded)
        ov_after = client.get("/api/v1/analytics/overview", headers=headers).json()
        assert ov_after["kpi"]["published_works"] == 1
        assert ov_after["kpi"]["published_jobs"] == 1
        assert ov_after["kpi"]["platform_draft_jobs"] == 0
        assert ov_after["kpi"]["has_terminal_jobs"] is True
        assert ov_after["kpi"]["success_rate"] == 100.0


def test_codex_r1_invalid_mode_atomic_claim_and_reschedule_idempotency(tmp_path: Path) -> None:
    db = Database(tmp_path / "codex_r1.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc_dy = svc.create_account("douyin", "抖音")
    acc_bili = svc.create_account("bilibili", "B站")

    # 1. Reject invalid publish_mode at batch creation
    with pytest.raises(ValueError, match="无效的发布模式"):
        svc.create_batch_with_jobs(
            title_hint="非法模式",
            video_path="/tmp/v.mp4",
            video_sha256="sha_bad_mode",
            jobs_spec=[{"account_id": acc_dy["id"], "payload": {"publish_mode": "schedule"}}],
        )

    # 2. Scheduler fails closed if a corrupted DB row has invalid publish_mode
    b_corrupt = svc.create_batch_with_jobs(
        title_hint="损坏模式",
        video_path="/tmp/v.mp4",
        video_sha256="sha_corrupt_mode",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"publish_mode": "automatic"}}],
    )
    corrupt_jid = b_corrupt["jobs"][0]["id"]
    with db.transaction() as conn:
        conn.execute(
            "UPDATE publish_jobs SET payload_json = ? WHERE id = ?",
            ('{"publish_mode": "schedule"}', corrupt_jid),
        )
    adapter = _RecordingAdapter()
    scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus())
    scheduler._dispatch_due_jobs()
    assert len(adapter.requests) == 0
    assert svc.get_job(corrupt_jid)["status"] == JobStatus.FAILED.value

    # 3. Atomic claim skips job paused between snapshot and execution
    b_claim = svc.create_batch_with_jobs(
        title_hint="并发暂停",
        video_path="/tmp/v2.mp4",
        video_sha256="sha_claim_race",
        jobs_spec=[{"account_id": acc_bili["id"], "payload": {"publish_mode": "automatic"}}],
    )
    claim_jid = b_claim["jobs"][0]["id"]
    svc.pause_job(claim_jid)
    assert (
        svc.claim_queued_job(
            claim_jid,
            lease_until="2099-01-01T00:00:00+00:00",
            expected_scheduled_at=None,
            expected_publish_mode="automatic",
            log_message="dispatch",
        )
        is None
    )

    # 4. Reschedule refreshes idempotency key & enforces platform lead-time & blocks duplicates
    base_future = (datetime.now(timezone.utc) + timedelta(hours=5)).replace(second=0, microsecond=0)
    base_future = base_future.replace(minute=(base_future.minute // 5) * 5)
    t1 = base_future.isoformat()
    t2 = (base_future + timedelta(hours=1)).isoformat()
    too_soon = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()

    b1 = svc.create_batch_with_jobs(
        title_hint="排期重算",
        video_path="/tmp/rs.mp4",
        video_sha256="sha_rs_idem",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "同一标题", "publish_mode": "scheduled", "scheduled_at": t1}}],
    )
    b2 = svc.create_batch_with_jobs(
        title_hint="排期重算",
        video_path="/tmp/rs.mp4",
        video_sha256="sha_rs_idem",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "同一标题", "publish_mode": "scheduled", "scheduled_at": t2}}],
    )
    j1 = b1["jobs"][0]
    j2 = b2["jobs"][0]

    # Moving douyin job to 10 minutes from now violates 2-hour lead time
    with pytest.raises(ValueError, match="提前"):
        svc.reschedule_job(j1["id"], scheduled_at=too_soon, publish_mode="scheduled")

    # Rescheduling j1 onto j2's exact time must raise DuplicateJobError
    from sau_desktop.state_machine import DuplicateJobError

    with pytest.raises(DuplicateJobError):
        svc.reschedule_job(j1["id"], scheduled_at=t2, publish_mode="scheduled")

    # Moving j1 to a free future slot updates its idempotency key
    t3 = (base_future + timedelta(hours=2)).isoformat()
    moved = svc.reschedule_job(j1["id"], scheduled_at=t3, publish_mode="scheduled")
    assert moved["idempotency_key"] != j1["idempotency_key"]

    # 5. Relink media on a multi-job batch isolates the replacement to target_job_id
    b_multi = svc.create_batch_with_jobs(
        title_hint="多账号素材隔离",
        video_path="/tmp/orig.mp4",
        video_sha256="sha_orig_multi",
        jobs_spec=[
            {"account_id": acc_dy["id"], "payload": {"publish_mode": "automatic"}},
            {"account_id": acc_bili["id"], "payload": {"publish_mode": "automatic"}},
        ],
    )
    j_dy = next(j for j in b_multi["jobs"] if j["platform"] == "douyin")
    j_bili = next(j for j in b_multi["jobs"] if j["platform"] == "bilibili")
    new_dy_video = tmp_path / "new_only_dy.mp4"
    new_dy_video.write_bytes(b"dy-replacement-bytes")
    split_batch = svc.relink_batch_media(
        b_multi["id"],
        video_path=str(new_dy_video),
        target_job_id=j_dy["id"],
    )
    assert split_batch["id"] != b_multi["id"]
    assert split_batch["video_path"] == str(new_dy_video)
    assert svc.get_batch(b_multi["id"])["video_path"] == "/tmp/orig.mp4"
    assert svc.get_job(j_bili["id"])["batch_id"] == b_multi["id"]
    assert svc.get_job(j_dy["id"])["batch_id"] == split_batch["id"]

    # 6. Pending native schedule excluded from public success_rate (fresh DB)
    db_rate = Database(tmp_path / "rate.db")
    db_rate.init_schema()
    svc_rate = ControlPlaneService(db_rate, tmp_path / "profiles_rate")
    acc_rate = svc_rate.create_account("douyin", "抖音统计")
    b_future = svc_rate.create_batch_with_jobs(
        title_hint="未来平台排期",
        video_path="/tmp/fut.mp4",
        video_sha256="sha_fut_rate",
        jobs_spec=[{"account_id": acc_rate["id"], "payload": {"publish_mode": "scheduled", "scheduled_at": t3}}],
    )
    fj = b_future["jobs"][0]["id"]
    svc_rate.transition_job(fj, JobStatus.RUNNING)
    svc_rate.transition_job(fj, JobStatus.SUCCESS, work_id="native_sched_1")
    ov = svc_rate.analytics_overview()
    assert ov["kpi"]["scheduled_jobs"] == 1
    assert ov["kpi"]["published_jobs"] == 0
    assert ov["kpi"]["has_terminal_jobs"] is False
    db_rate.close()

    # 7. Preflight infers scheduled mode when publish_mode is omitted and scheduled_at is supplied
    pf = svc.validate_batch_preflight(
        content_type="video",
        video_path="/tmp/missing.mp4",
        title="兼容旧客户端",
        publish_mode=None,
        scheduled_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        dry_run=True,
        check_file_exists=False,
        account_ids=[acc_dy["id"]],
    )
    assert pf["ok"] is False
    assert any("晚于当前时间" in e for e in pf["accounts"][0]["errors"])

    # 8. Post-commit failure when publishing platform draft transitions job to unknown
    acc_tc = svc.create_account("tencent", "视频号草稿")
    b_draft = svc.create_batch_with_jobs(
        title_hint="草稿不确定结果",
        video_path="/tmp/d.mp4",
        video_sha256="sha_draft_uncertain",
        jobs_spec=[{"account_id": acc_tc["id"], "payload": {"save_draft": True}}],
    )
    dj = b_draft["jobs"][0]["id"]
    svc.transition_job(dj, JobStatus.RUNNING)
    svc.transition_job(dj, JobStatus.SUCCESS, work_id="draft_unc")
    unc = svc.apply_publish_draft_result(dj, ok=False, message="disconnect after commit", saw_commit_point=True)
    assert unc["status"] == JobStatus.UNKNOWN.value
    assert unc["payload"]["draft_publish_uncertain"] is True

    # 9. Only check cover actually resolved for the target platform
    wide_cover = tmp_path / "wide.png"
    wide_cover.write_bytes(b"png")
    pf_cover = svc.validate_batch_preflight(
        content_type="video",
        video_path=str(wide_cover),
        title="封面按平台校验",
        cover_map={"16:9": str(wide_cover), "3:4": str(tmp_path / "missing_portrait.png")},
        dry_run=True,
        check_file_exists=True,
        account_ids=[acc_bili["id"]],
    )
    assert pf_cover["ok"] is True
    db.close()


def test_codex_r2_legacy_idempotency_draft_claim_reconcile_and_exists(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17894)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17894)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17894") as client:
        svc: ControlPlaneService = app.state.service
        acc_dy = client.post("/api/v1/accounts", headers=headers, json={"platform": "douyin", "display_name": "抖音R2"}).json()
        acc_bili = client.post("/api/v1/accounts", headers=headers, json={"platform": "bilibili", "display_name": "B站R2"}).json()

        # 1. Legacy payload omitting publish_mode keeps original idempotency key (no injected publish_mode)
        b_legacy = svc.create_batch_with_jobs(
            title_hint="旧客户端幂等",
            video_path="/tmp/legacy.mp4",
            video_sha256="sha_legacy_idem",
            jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "旧标题"}}],
        )
        assert "publish_mode" not in b_legacy["jobs"][0]["payload"]

        # 2. relink_batch_media without hash computes real SHA-256 from file and isolates multi-job batch
        v_new = tmp_path / "replacement.mp4"
        v_new.write_bytes(b"new-video-content")
        b_shared = svc.create_batch_with_jobs(
            title_hint="共享批次",
            video_path="/tmp/old_shared.mp4",
            video_sha256="sha_old_shared",
            jobs_spec=[
                {"account_id": acc_dy["id"], "payload": {"title": "共享"}},
                {"account_id": acc_bili["id"], "payload": {"title": "共享"}},
            ],
        )
        j_dy_s = next(j for j in b_shared["jobs"] if j["platform"] == "douyin")
        j_bili_s = next(j for j in b_shared["jobs"] if j["platform"] == "bilibili")
        split_res = svc.relink_batch_media(
            b_shared["id"],
            video_path=str(v_new),
            target_job_id=j_dy_s["id"],
        )
        assert split_res["id"] != b_shared["id"]
        assert svc.get_batch(b_shared["id"])["video_path"] == "/tmp/old_shared.mp4"
        assert svc.get_job(j_bili_s["id"])["batch_id"] == b_shared["id"]

        # 3. Persistent draft claim + commit point + resolve_unknown_job convergence
        acc_tc_r2 = client.post("/api/v1/accounts", headers=headers, json={"platform": "tencent", "display_name": "视频号R2"}).json()
        b_dr = svc.create_batch_with_jobs(
            title_hint="草稿持久化锁定",
            video_path="/tmp/d2.mp4",
            video_sha256="sha_draft_r2",
            jobs_spec=[{"account_id": acc_tc_r2["id"], "payload": {"publish_mode": "manual"}}],
        )
        dr_jid = b_dr["jobs"][0]["id"]
        assert b_dr["jobs"][0]["payload"]["save_draft"] is True
        svc.transition_job(dr_jid, JobStatus.RUNNING)
        svc.transition_job(dr_jid, JobStatus.SUCCESS, work_id="dr_saved")

        claimed = svc.claim_draft_publish(dr_jid)
        assert claimed["payload"]["draft_publishing_in_progress"] is True
        attempt_id = claimed["payload"]["draft_publish_attempt_id"]
        from sau_desktop.state_machine import InvalidTransitionError

        with pytest.raises(InvalidTransitionError):
            svc.claim_draft_publish(dr_jid)

        cp = svc.mark_draft_publish_commit_point(dr_jid, "clicking publish", attempt_id=attempt_id)
        assert cp["status"] == JobStatus.UNKNOWN.value
        assert cp["payload"]["draft_publish_uncertain"] is True

        # While the adapter call is still running, manual resolution is blocked.
        with pytest.raises(InvalidTransitionError):
            svc.resolve_unknown_job(dr_jid, JobStatus.FAILED)

        # Once the adapter returns without confirmation after commit point, lock clears and manual resolution works.
        settled = svc.apply_publish_draft_result(
            dr_jid,
            ok=False,
            message="interrupted after commit",
            saw_commit_point=True,
            attempt_id=attempt_id,
        )
        assert "draft_publishing_in_progress" not in settled["payload"]
        assert settled["payload"]["draft_publish_uncertain"] is True

        # Resolving unknown -> success clears uncertain flags & marks draft_published=True
        resolved = svc.resolve_unknown_job(dr_jid, JobStatus.SUCCESS, work_url="https://example.com/ok")
        assert resolved["status"] == JobStatus.SUCCESS.value
        assert resolved["payload"]["draft_published"] is True
        assert resolved["payload"]["save_draft"] is False
        assert "draft_publish_uncertain" not in resolved["payload"]
        assert "draft_publishing_in_progress" not in resolved["payload"]

        # 4. Lightweight /api/v1/media/exists endpoint
        r_yes = client.post("/api/v1/media/exists", headers=headers, json={"path": str(v_new)})
        assert r_yes.status_code == 200 and r_yes.json()["exists"] is True
        r_no = client.post("/api/v1/media/exists", headers=headers, json={"path": str(tmp_path / "nope.mp4")})
        assert r_no.status_code == 200 and r_no.json()["exists"] is False

        # 5. Template rename collision returns 400 instead of 500
        client.post("/api/v1/templates", headers=headers, json={"name": "模板A"})
        t_b = client.post("/api/v1/templates", headers=headers, json={"name": "模板B"}).json()
        r_dup = client.patch(f"/api/v1/templates/{t_b['id']}", headers=headers, json={"name": "模板A"})
        assert r_dup.status_code == 400

        # 6. Atomic fail_queued_job_if_matches does not clobber paused/rescheduled jobs
        soon = (datetime.now(timezone.utc) + timedelta(hours=3)).replace(second=0, microsecond=0)
        soon = soon.replace(minute=(soon.minute // 5) * 5).isoformat()
        b_race = svc.create_batch_with_jobs(
            title_hint="过期竞态",
            video_path="/tmp/race.mp4",
            video_sha256="sha_race_fail",
            jobs_spec=[{"account_id": acc_dy["id"], "payload": {"publish_mode": "scheduled", "scheduled_at": soon}}],
        )
        race_jid = b_race["jobs"][0]["id"]
        svc.pause_job(race_jid)
        assert (
            svc.fail_queued_job_if_matches(
                race_jid,
                expected_scheduled_at=soon,
                expected_publish_mode="scheduled",
                detail="should skip",
            )
            is None
        )
        assert svc.get_job(race_jid)["status"] == JobStatus.QUEUED.value


def test_codex_r3_draft_attempt_relink_legacy_sched_and_scheduler_isolation(tmp_path: Path) -> None:
    import json
    from sau_desktop.state_machine import DuplicateJobError, InvalidTransitionError, compute_idempotency_key

    db = Database(tmp_path / "r3.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")

    acc_dy = svc.create_account(platform="douyin", display_name="抖音R3")
    acc_bili = svc.create_account(platform="bilibili", display_name="B站R3")

    # 1. Draft recovery ignores original upload clicked_publish=1 when draft publish never hit commit point
    acc_tc_r3 = svc.create_account(platform="tencent", display_name="视频号R3")
    b_dr = svc.create_batch_with_jobs(
        title_hint="草稿恢复",
        video_path="/tmp/dr3.mp4",
        video_sha256="sha_dr3",
        jobs_spec=[{"account_id": acc_tc_r3["id"], "payload": {"publish_mode": "manual"}}],
    )
    dr_jid = b_dr["jobs"][0]["id"]
    svc.transition_job(dr_jid, JobStatus.RUNNING)
    svc.mark_commit_point(dr_jid, "original draft upload click")
    svc.transition_job(dr_jid, JobStatus.SUCCESS, work_id="dr_saved_3")
    claimed = svc.claim_draft_publish(dr_jid)
    attempt_id = claimed["payload"]["draft_publish_attempt_id"]
    # Stale receipt from another attempt is ignored
    svc.apply_publish_draft_result(dr_jid, ok=True, attempt_id="dpa_wrong")
    assert svc.get_job(dr_jid)["payload"]["draft_publishing_in_progress"] is True
    # Clean pre-commit exit clears lock and preserves SUCCESS
    svc.apply_publish_draft_result(dr_jid, ok=False, saw_commit_point=False, attempt_id=attempt_id)
    after_clean = svc.get_job(dr_jid)
    assert after_clean["status"] == JobStatus.SUCCESS.value
    assert "draft_publishing_in_progress" not in after_clean["payload"]
    assert "draft_publish_attempt_id" not in after_clean["payload"]
    # Daemon restart while draft publish is claimed conservatively transitions to UNKNOWN
    claimed_crash = svc.claim_draft_publish(dr_jid)
    assert claimed_crash["payload"]["draft_publishing_in_progress"] is True
    svc.recover_stale_jobs()
    after_rec = svc.get_job(dr_jid)
    assert after_rec["status"] == JobStatus.UNKNOWN.value
    assert after_rec["payload"]["draft_publish_uncertain"] is True
    assert "draft_publishing_in_progress" not in after_rec["payload"]
    assert "draft_publish_attempt_id" not in after_rec["payload"]
    # Resolving unknown -> success marks draft published and blocks retry
    svc.resolve_unknown_job(dr_jid, JobStatus.SUCCESS, work_url="https://example.com/r3")
    with pytest.raises(InvalidTransitionError):
        svc.retry_job(dr_jid)

    # 2. relink_batch_media blocks modifying success/unknown/running jobs and syncs composer_snapshot_json
    v_old = tmp_path / "old3.mp4"
    v_new = tmp_path / "new3.mp4"
    v_old.write_bytes(b"old-r3")
    v_new.write_bytes(b"new-r3")
    b_done = svc.create_batch_with_jobs(
        title_hint="已完成不可换素材",
        video_path=str(v_old),
        video_sha256="sha_old_done",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "完成"}}],
    )
    done_jid = b_done["jobs"][0]["id"]
    svc.transition_job(done_jid, JobStatus.RUNNING)
    svc.transition_job(done_jid, JobStatus.SUCCESS, work_id="w_done")
    with pytest.raises(InvalidTransitionError):
        svc.relink_batch_media(b_done["id"], video_path=str(v_new), video_sha256="sha_new_done", target_job_id=done_jid)

    b_snap = svc.create_batch_with_jobs(
        title_hint="快照同步拆分",
        video_path=str(v_old),
        video_sha256="sha_snap_orig",
        composer_snapshot={
            "videoPath": str(v_old),
            "videoSha": "sha_snap_orig",
            "videoFilename": "old3.mp4",
            "selectedIds": [acc_dy["id"], acc_bili["id"]],
            "accountOverrides": {acc_dy["id"]: {"title": "DY"}, acc_bili["id"]: {"title": "BILI"}},
        },
        jobs_spec=[
            {"account_id": acc_dy["id"], "payload": {"title": "DY"}},
            {"account_id": acc_bili["id"], "payload": {"title": "BILI"}},
        ],
    )
    j_dy = next(j for j in b_snap["jobs"] if j["platform"] == "douyin")
    svc.transition_job(j_dy["id"], JobStatus.RUNNING)
    svc.transition_job(j_dy["id"], JobStatus.FAILED, error_detail="missing file")
    split = svc.relink_batch_media(b_snap["id"], video_path=str(v_new), target_job_id=j_dy["id"])
    assert split["composer_snapshot"]["videoPath"] == str(v_new)
    assert split["composer_snapshot"]["selectedIds"] == [acc_dy["id"]]
    assert list(split["composer_snapshot"]["accountOverrides"].keys()) == [acc_dy["id"]]
    orig_after = svc.get_batch(b_snap["id"])
    assert orig_after["composer_snapshot"]["selectedIds"] == [acc_bili["id"]]
    assert list(orig_after["composer_snapshot"]["accountOverrides"].keys()) == [acc_bili["id"]]

    # 3. Legacy scheduled job idempotency blocks duplicate even without injected schedule_strategy/scheduled_at
    future_dt = (datetime.now(timezone.utc) + timedelta(days=2)).replace(second=0, microsecond=0)
    future_dt = future_dt.replace(minute=(future_dt.minute // 5) * 5)
    future_iso = future_dt.isoformat()
    legacy_payload = {"title": "升级前定时"}
    legacy_key = compute_idempotency_key("sha_legacy_sched", acc_dy["id"], "douyin", legacy_payload)
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO publish_batches (
                id, title_hint, content_type, video_path, video_sha256,
                media_paths_json, content_body, article_theme, group_ids_json,
                cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
            ) VALUES (?, ?, 'video', '/tmp/l.mp4', 'sha_legacy_sched', '[]', '', 'modern', '[]', '{}', ?, 0, '{}', ?)
            """,
            ("bat_leg_sched", "升级前定时", future_iso, datetime.now(timezone.utc).isoformat()),
        )
        conn.execute(
            """
            INSERT INTO publish_jobs (
                id, batch_id, account_id, platform, payload_json, status,
                idempotency_key, clicked_publish, created_at, updated_at
            ) VALUES (?, ?, ?, 'douyin', ?, 'queued', ?, 0, ?, ?)
            """,
            (
                "job_leg_sched",
                "bat_leg_sched",
                acc_dy["id"],
                json.dumps(legacy_payload, sort_keys=True, ensure_ascii=False),
                legacy_key,
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
    with pytest.raises(DuplicateJobError):
        svc.create_batch_with_jobs(
            title_hint="升级前定时",
            video_path="/tmp/l.mp4",
            video_sha256="sha_legacy_sched",
            scheduled_at=future_iso,
            jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "升级前定时"}}],
        )

    # 4. Contradictory automatic + future scheduled_at rejected on create and not dispatched early by scheduler
    with pytest.raises(ValueError, match="automatic"):
        svc.create_batch_with_jobs(
            title_hint="矛盾模式",
            video_path="/tmp/c.mp4",
            video_sha256="sha_contra",
            scheduled_at=future_iso,
            jobs_spec=[{"account_id": acc_dy["id"], "payload": {"publish_mode": "automatic"}}],
        )

    # Inject legacy automatic+future scheduled_at row and malformed tags=[123] row; verify queue isolation
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO publish_batches (
                id, title_hint, content_type, video_path, video_sha256,
                media_paths_json, content_body, article_theme, group_ids_json,
                cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
            ) VALUES (?, ?, 'video', '/tmp/a.mp4', 'sha_auto_fut', '[]', '', 'modern', '[]', '{}', ?, 0, '{}', ?)
            """,
            ("bat_auto_fut", "旧自动带未来时间", future_iso, datetime.now(timezone.utc).isoformat()),
        )
        conn.execute(
            """
            INSERT INTO publish_jobs (
                id, batch_id, account_id, platform, payload_json, status,
                idempotency_key, clicked_publish, created_at, updated_at
            ) VALUES (?, ?, ?, 'douyin', ?, 'queued', ?, 0, ?, ?)
            """,
            (
                "job_auto_fut",
                "bat_auto_fut",
                acc_dy["id"],
                json.dumps({"publish_mode": "automatic"}, sort_keys=True),
                "idem_auto_fut",
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.execute(
            """
            INSERT INTO publish_batches (
                id, title_hint, content_type, video_path, video_sha256,
                media_paths_json, content_body, article_theme, group_ids_json,
                cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
            ) VALUES (?, ?, 'video', '/tmp/m.mp4', 'sha_malformed', '[]', '', 'modern', '[]', '{}', ?, 0, '{}', ?)
            """,
            ("bat_malformed", "坏标签任务", future_iso, datetime.now(timezone.utc).isoformat()),
        )
        conn.execute(
            """
            INSERT INTO publish_jobs (
                id, batch_id, account_id, platform, payload_json, status,
                idempotency_key, clicked_publish, created_at, updated_at
            ) VALUES (?, ?, ?, 'douyin', ?, 'queued', ?, 0, ?, ?)
            """,
            (
                "job_malformed",
                "bat_malformed",
                acc_dy["id"],
                json.dumps({"publish_mode": "scheduled", "scheduled_at": future_iso, "tags": [123]}, sort_keys=True),
                "idem_malformed",
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    b_good = svc.create_batch_with_jobs(
        title_hint="正常排期任务",
        video_path="/tmp/good3.mp4",
        video_sha256="sha_good3",
        jobs_spec=[{"account_id": acc_bili["id"], "payload": {"publish_mode": "scheduled", "scheduled_at": future_iso}}],
    )
    good_jid = b_good["jobs"][0]["id"]

    # 5. Analytics treats omitted publish_mode + batch scheduled_at as scheduled (not published)
    before_ov = svc.analytics_overview(days=30)
    svc.transition_job("job_leg_sched", JobStatus.RUNNING)
    svc.transition_job("job_leg_sched", JobStatus.SUCCESS, work_id="w_sched_leg")
    overview = svc.analytics_overview(days=30)
    assert overview["kpi"]["published_jobs"] == before_ov["kpi"]["published_jobs"]
    assert overview["kpi"]["scheduled_jobs"] == before_ov["kpi"]["scheduled_jobs"]
    assert overview["kpi"]["scheduled_jobs"] >= 1
    leg_cal_job = next(
        j
        for day in svc.analytics_overview(
            days=30,
            month=future_dt.strftime("%Y-%m"),
        )["calendar"]["days"]
        for item in day["items"]
        for j in item["jobs"]
        if j["id"] == "job_leg_sched"
    )
    assert leg_cal_job["publish_mode"] == "scheduled"

    adapter = _RecordingAdapter()
    scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus())

    async def _run_once() -> None:
        for _ in range(3):
            scheduler._dispatch_due_jobs()
            if not scheduler._active_tasks:
                break
            await asyncio.gather(*list(scheduler._active_tasks.values()))

    asyncio.run(_run_once())
    assert svc.get_job("job_auto_fut")["status"] == JobStatus.QUEUED.value
    assert svc.get_job("job_malformed")["status"] == JobStatus.FAILED.value
    assert svc.get_job(good_jid)["status"] == JobStatus.SUCCESS.value

    db.close()


def test_codex_r4_canonical_idem_cancel_guard_cover_precedence_and_mixed_notify(tmp_path: Path) -> None:
    import json
    from sau_desktop.policies import resolve_cover_for_platform
    from sau_desktop.state_machine import DuplicateJobError, InvalidTransitionError, compute_idempotency_key

    db = Database(tmp_path / "r4.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")

    acc_dy = svc.create_account(platform="douyin", display_name="抖音R4")
    acc_bili = svc.create_account(platform="bilibili", display_name="B站R4")

    # 1. Canonical duplicate detection blocks old-vs-new composer payloads differing only by null optional fields
    old_payload = {"title": "同款视频", "publish_mode": "automatic"}
    old_key = compute_idempotency_key("sha_r4_nulls", acc_dy["id"], "douyin", old_payload)
    now_iso = datetime.now(timezone.utc).isoformat()
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO publish_batches (
                id, title_hint, content_type, video_path, video_sha256,
                media_paths_json, content_body, article_theme, group_ids_json,
                cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
            ) VALUES (?, ?, 'video', '/tmp/n.mp4', 'sha_r4_nulls', '[]', '', 'modern', '[]', '{}', NULL, 0, '{}', ?)
            """,
            ("bat_r4_old", "同款视频", now_iso),
        )
        conn.execute(
            """
            INSERT INTO publish_jobs (
                id, batch_id, account_id, platform, payload_json, status,
                idempotency_key, clicked_publish, created_at, updated_at
            ) VALUES (?, ?, ?, 'douyin', ?, 'unknown', ?, 1, ?, ?)
            """,
            ("job_r4_old", "bat_r4_old", acc_dy["id"], json.dumps(old_payload), old_key, now_iso, now_iso),
        )
    with pytest.raises(DuplicateJobError):
        svc.create_batch_with_jobs(
            title_hint="同款视频",
            video_path="/tmp/n.mp4",
            video_sha256="sha_r4_nulls",
            jobs_spec=[
                {
                    "account_id": acc_dy["id"],
                    "payload": {
                        "title": "同款视频",
                        "publish_mode": "automatic",
                        "cover_path": None,
                        "schedule_strategy": None,
                        "tags": [],
                        "dry_run": False,
                    },
                }
            ],
        )

    # 2. Rescheduling two jobs (omitted vs explicit publish_mode) onto same timestamp raises DuplicateJobError
    t1 = (datetime.now(timezone.utc) + timedelta(days=2)).replace(second=0, microsecond=0)
    t1 = t1.replace(minute=(t1.minute // 5) * 5)
    t2 = t1 + timedelta(hours=2)
    b_imp = svc.create_batch_with_jobs(
        title_hint="隐式定时",
        video_path="/tmp/rs.mp4",
        video_sha256="sha_rs_dup",
        scheduled_at=t1.isoformat(),
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "隐式定时"}}],
    )
    b_exp = svc.create_batch_with_jobs(
        title_hint="显式定时",
        video_path="/tmp/rs.mp4",
        video_sha256="sha_rs_dup",
        jobs_spec=[
            {
                "account_id": acc_dy["id"],
                "payload": {"title": "隐式定时", "publish_mode": "scheduled", "scheduled_at": t2.isoformat()},
            }
        ],
    )
    assert b_imp["jobs"][0]["id"] != b_exp["jobs"][0]["id"]
    with pytest.raises(DuplicateJobError):
        svc.reschedule_job(b_exp["jobs"][0]["id"], scheduled_at=t1.isoformat(), publish_mode="scheduled")

    # 3. cancel_job rejects running job after clicked_publish=True
    b_cp = svc.create_batch_with_jobs(
        title_hint="提交点防取消",
        video_path="/tmp/cp.mp4",
        video_sha256="sha_cp_cancel",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "提交点"}}],
    )
    cp_jid = b_cp["jobs"][0]["id"]
    svc.transition_job(cp_jid, JobStatus.RUNNING)
    svc.mark_commit_point(cp_jid, "clicking publish")
    with pytest.raises(InvalidTransitionError):
        svc.cancel_job(cp_jid, reason="should fail")

    # 4. reschedule_job rejects draft-only jobs
    acc_tc_r4 = svc.create_account(platform="tencent", display_name="视频号R4")
    b_dr = svc.create_batch_with_jobs(
        title_hint="草稿禁改期",
        video_path="/tmp/dr.mp4",
        video_sha256="sha_dr_rs",
        jobs_spec=[{"account_id": acc_tc_r4["id"], "payload": {"publish_mode": "manual"}}],
    )
    with pytest.raises(InvalidTransitionError):
        svc.reschedule_job(b_dr["jobs"][0]["id"], scheduled_at=t2.isoformat(), publish_mode="scheduled")
    svc.cancel_job(b_dr["jobs"][0]["id"], reason="cleanup before next dispatch check")

    # 5. Rescheduling batch-scheduled job to automatic clears inherited schedule & dispatches immediately
    b_clr = svc.create_batch_with_jobs(
        title_hint="切立即发布清除继承时间",
        video_path="/tmp/clr.mp4",
        video_sha256="sha_clr",
        scheduled_at=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat(),
        jobs_spec=[{"account_id": acc_bili["id"], "payload": {"title": "清除时间"}}],
    )
    clr_jid = b_clr["jobs"][0]["id"]
    rs_auto = svc.reschedule_job(clr_jid, scheduled_at=None, publish_mode="automatic")
    assert rs_auto["payload"]["schedule_cleared"] is True
    adapter = _RecordingAdapter()
    scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus())

    async def _run_dispatch() -> None:
        scheduler._dispatch_due_jobs()
        if scheduler._active_tasks:
            await asyncio.gather(*list(scheduler._active_tasks.values()))

    asyncio.run(_run_dispatch())
    assert svc.get_job(clr_jid)["status"] == JobStatus.SUCCESS.value

    # 6. relink_batch_media rejects same-hash relink on unknown job and rejects nonexistent replacement path
    with pytest.raises(InvalidTransitionError):
        svc.relink_batch_media("bat_r4_old", video_path="/tmp/n.mp4", target_job_id="job_r4_old")
    b_miss = svc.create_batch_with_jobs(
        title_hint="缺失替换路径",
        video_path="/tmp/old_m.mp4",
        video_sha256="sha_miss_m",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "缺失"}}],
    )
    with pytest.raises(ValueError, match="不存在"):
        svc.relink_batch_media(b_miss["id"], video_path=str(tmp_path / "does_not_exist.mp4"))

    # 7. resolve_cover_for_platform prefers explicit cover_map[platform] over generic ratio slots
    cov = resolve_cover_for_platform("tencent", {"tencent": "/custom.jpg", "3:4": "/shared.jpg"})
    assert cov["path"] == "/custom.jpg"
    assert cov["slot"] == "custom"

    # 8. Mixed batch notification excludes dry_run siblings regardless of completion order
    notifications: list[dict[str, object]] = []

    class _CapNotifier:
        def notify(self, kind: str, **kwargs: object) -> None:
            notifications.append({"kind": kind, **kwargs})

    sched_n = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus(), notifier=_CapNotifier())
    b_mix = svc.create_batch_with_jobs(
        title_hint="混合批次通知",
        video_path="/tmp/mix.mp4",
        video_sha256="sha_mix_notify",
        jobs_spec=[
            {"account_id": acc_dy["id"], "payload": {"title": "真", "dry_run": False}},
            {"account_id": acc_bili["id"], "payload": {"title": "假", "dry_run": True}},
        ],
    )
    j_real = next(j for j in b_mix["jobs"] if not j["payload"].get("dry_run"))
    svc.transition_job(j_real["id"], JobStatus.RUNNING)
    svc.transition_job(j_real["id"], JobStatus.SUCCESS, work_id="w_mix_real")
    # Even though dry_run sibling is still queued, real job finishing triggers notification counting only real job.
    sched_n._maybe_notify_batch_complete(b_mix["id"])
    assert len(notifications) == 1
    assert notifications[0]["extra"]["success"] == 1  # type: ignore[index]

    # 9. Monthly calendar places published draft on its draft_published_at Beijing date
    dec_pub_iso = "2026-12-15T04:00:00+00:00"
    nov_create_iso = "2026-11-10T04:00:00+00:00"
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO publish_batches (
                id, title_hint, content_type, video_path, video_sha256,
                media_paths_json, content_body, article_theme, group_ids_json,
                cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
            ) VALUES (?, ?, 'video', '/tmp/nov.mp4', 'sha_nov_dec', '[]', '', 'modern', '[]', '{}', NULL, 0, '{}', ?)
            """,
            ("bat_nov_dec", "跨月草稿发布", nov_create_iso),
        )
        conn.execute(
            """
            INSERT INTO publish_jobs (
                id, batch_id, account_id, platform, payload_json, status,
                idempotency_key, clicked_publish, created_at, updated_at
            ) VALUES (?, ?, ?, 'douyin', ?, 'success', 'idem_nov_dec', 1, ?, ?)
            """,
            (
                "job_nov_dec",
                "bat_nov_dec",
                acc_dy["id"],
                json.dumps(
                    {
                        "publish_mode": "manual",
                        "origin_save_draft": True,
                        "save_draft": False,
                        "draft_published": True,
                        "draft_published_at": dec_pub_iso,
                    }
                ),
                nov_create_iso,
                dec_pub_iso,
            ),
        )
    dec_cal = svc.analytics_overview(days=30, month="2026-12")["calendar"]["days"]
    dec_15 = next(d for d in dec_cal if d["date"] == "2026-12-15")
    assert any(j["id"] == "job_nov_dec" for item in dec_15["items"] for j in item["jobs"])
    nov_cal = svc.analytics_overview(days=30, month="2026-11")["calendar"]["days"]
    nov_10 = next(d for d in nov_cal if d["date"] == "2026-11-10")
    assert not any(j["id"] == "job_nov_dec" for item in nov_10["items"] for j in item["jobs"])

    db.close()


def test_codex_r5_article_assets_utc_batch_retry_draft_reserve_relink_and_trends(tmp_path: Path) -> None:
    import json
    from sau_desktop.state_machine import DuplicateJobError, compute_idempotency_key

    db = Database(tmp_path / "r5.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")

    acc_dy = svc.create_account(platform="douyin", display_name="抖音R5")
    acc_bili = svc.create_account(platform="bilibili", display_name="B站R5")

    # 1. Empty article_assets: [] matches omitted article_assets in duplicate detection
    svc.create_batch_with_jobs(
        title_hint="空附件去重",
        video_path="/tmp/aa.mp4",
        video_sha256="sha_aa_r5",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "同款", "article_assets": []}}],
    )
    with pytest.raises(DuplicateJobError):
        svc.create_batch_with_jobs(
            title_hint="空附件去重",
            video_path="/tmp/aa.mp4",
            video_sha256="sha_aa_r5",
            jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "同款"}}],
        )

    # 2. Equivalent UTC vs +08:00 scheduled timestamps produce identical canonical idempotency key
    tz_base = (datetime.now(timezone.utc) + timedelta(days=5)).replace(minute=0, second=0, microsecond=0)
    t_utc = tz_base.isoformat()
    t_bj = tz_base.astimezone(timezone(timedelta(hours=8))).isoformat()
    svc.create_batch_with_jobs(
        title_hint="时区等价去重",
        video_path="/tmp/tz.mp4",
        video_sha256="sha_tz_r5",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"publish_mode": "scheduled", "scheduled_at": t_utc}}],
    )
    with pytest.raises(DuplicateJobError):
        svc.create_batch_with_jobs(
            title_hint="时区等价去重",
            video_path="/tmp/tz.mp4",
            video_sha256="sha_tz_r5",
            jobs_spec=[{"account_id": acc_dy["id"], "payload": {"publish_mode": "scheduled", "scheduled_at": t_bj}}],
        )

    # 3. retry_failed_in_batch enforces canonical duplicate check against legacy stored keys
    now_iso = datetime.now(timezone.utc).isoformat()
    legacy_raw = {"title": "批次重试防重"}
    legacy_key = compute_idempotency_key("sha_bretry", acc_dy["id"], "douyin", legacy_raw)
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO publish_batches (
                id, title_hint, content_type, video_path, video_sha256,
                media_paths_json, content_body, article_theme, group_ids_json,
                cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
            ) VALUES (?, ?, 'video', '/tmp/br.mp4', 'sha_bretry', '[]', '', 'modern', '[]', '{}', NULL, 0, '{}', ?)
            """,
            ("bat_br_failed", "旧失败", now_iso),
        )
        conn.execute(
            """
            INSERT INTO publish_jobs (
                id, batch_id, account_id, platform, payload_json, status,
                idempotency_key, clicked_publish, created_at, updated_at
            ) VALUES (?, ?, ?, 'douyin', ?, 'failed', ?, 0, ?, ?)
            """,
            ("job_br_failed", "bat_br_failed", acc_dy["id"], json.dumps(legacy_raw), legacy_key, now_iso, now_iso),
        )
        conn.execute(
            """
            INSERT INTO publish_batches (
                id, title_hint, content_type, video_path, video_sha256,
                media_paths_json, content_body, article_theme, group_ids_json,
                cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
            ) VALUES (?, ?, 'video', '/tmp/br.mp4', 'sha_bretry', '[]', '', 'modern', '[]', '{}', NULL, 0, '{}', ?)
            """,
            ("bat_br_unk", "新待核对", now_iso),
        )
        conn.execute(
            """
            INSERT INTO publish_jobs (
                id, batch_id, account_id, platform, payload_json, status,
                idempotency_key, clicked_publish, created_at, updated_at
            ) VALUES (?, ?, ?, 'douyin', ?, 'unknown', ?, 1, ?, ?)
            """,
            (
                "job_br_unk",
                "bat_br_unk",
                acc_dy["id"],
                json.dumps({"title": "批次重试防重", "publish_mode": "automatic", "cover_path": None}),
                "different_stored_key_br",
                now_iso,
                now_iso,
            ),
        )
    res_retry = svc.retry_failed_in_batch("bat_br_failed")
    assert res_retry["retried_job_ids"] == []
    assert any(s["job_id"] == "job_br_failed" for s in res_retry["skipped"])

    # 4. Draft publish in progress/uncertain reserves equivalent public automatic submission key
    acc_tc_r5 = svc.create_account(platform="tencent", display_name="视频号R5")
    b_dr = svc.create_batch_with_jobs(
        title_hint="草稿预留公开键",
        video_path="/tmp/dr5.mp4",
        video_sha256="sha_dr5_pub",
        jobs_spec=[{"account_id": acc_tc_r5["id"], "payload": {"title": "同名草稿", "publish_mode": "manual"}}],
    )
    dr_jid = b_dr["jobs"][0]["id"]
    svc.transition_job(dr_jid, JobStatus.RUNNING)
    svc.transition_job(dr_jid, JobStatus.SUCCESS, work_id="dr_saved_5")
    claimed = svc.claim_draft_publish(dr_jid)
    svc.mark_draft_publish_commit_point(dr_jid, "click publish", attempt_id=claimed["payload"]["draft_publish_attempt_id"])
    svc.apply_publish_draft_result(dr_jid, ok=False, saw_commit_point=True, attempt_id=claimed["payload"]["draft_publish_attempt_id"])
    with pytest.raises(DuplicateJobError):
        svc.create_batch_with_jobs(
            title_hint="草稿预留公开键",
            video_path="/tmp/dr5.mp4",
            video_sha256="sha_dr5_pub",
            jobs_spec=[{"account_id": acc_tc_r5["id"], "payload": {"title": "同名草稿", "publish_mode": "automatic"}}],
        )

    # 5. relink_batch_media rejects nonexistent file & spoofed SHA even when video_sha256 is supplied
    real_v = tmp_path / "real_r5.mp4"
    real_v.write_bytes(b"actual-bytes-r5")
    b_rl = svc.create_batch_with_jobs(
        title_hint="校验真实字节",
        video_path=str(real_v),
        video_sha256="sha_orig_r5",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"title": "字节校验"}}],
    )
    with pytest.raises(ValueError, match="不存在"):
        svc.relink_batch_media(b_rl["id"], video_path=str(tmp_path / "missing_r5.mp4"), video_sha256="sha_orig_r5")
    with pytest.raises(ValueError, match="不一致"):
        svc.relink_batch_media(b_rl["id"], video_path=str(real_v), video_sha256="sha_spoofed_r5")

    # 6. Whitespace-only publish_mode is normalized on create & dispatched cleanly by scheduler
    b_ws = svc.create_batch_with_jobs(
        title_hint="空白模式",
        video_path=str(real_v),
        video_sha256="sha_ws_r5",
        jobs_spec=[{"account_id": acc_bili["id"], "payload": {"publish_mode": "   "}}],
    )
    ws_jid = b_ws["jobs"][0]["id"]
    assert "publish_mode" not in b_ws["jobs"][0]["payload"]
    adapter = _RecordingAdapter()
    scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus())

    async def _run_ws() -> None:
        for _ in range(3):
            scheduler._dispatch_due_jobs()
            if not scheduler._active_tasks:
                break
            await asyncio.gather(*list(scheduler._active_tasks.values()))

    asyncio.run(_run_ws())
    assert svc.get_job(ws_jid)["status"] == JobStatus.SUCCESS.value

    # 7. Trend buckets use effective per-job date (draft_published_at) and confirmed published predicate
    from sau_desktop.policies import BEIJING

    bj_now = datetime.now(BEIJING)
    curr_month_key = bj_now.strftime("%Y-%m")
    prev_month_dt = bj_now.replace(day=1) - timedelta(days=15)
    prev_month_key = prev_month_dt.strftime("%Y-%m")
    dec_pub_iso = bj_now.replace(hour=12, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    nov_create_iso = prev_month_dt.replace(hour=12, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    db_t = Database(tmp_path / "trend_r5.db")
    db_t.init_schema()
    svc_t = ControlPlaneService(db_t, tmp_path / "profiles_t")
    acc_t = svc_t.create_account(platform="douyin", display_name="趋势号")
    with db_t.transaction() as conn:
        conn.execute(
            """
            INSERT INTO publish_batches (
                id, title_hint, content_type, video_path, video_sha256,
                media_paths_json, content_body, article_theme, group_ids_json,
                cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
            ) VALUES (?, ?, 'video', '/tmp/tr.mp4', 'sha_tr_r5', '[]', '', 'modern', '[]', '{}', NULL, 0, '{}', ?)
            """,
            ("bat_tr_r5", "跨月趋势草稿", nov_create_iso),
        )
        conn.execute(
            """
            INSERT INTO publish_jobs (
                id, batch_id, account_id, platform, payload_json, status,
                idempotency_key, clicked_publish, created_at, updated_at
            ) VALUES (?, ?, ?, 'douyin', ?, 'success', 'idem_tr_r5', 1, ?, ?)
            """,
            (
                "job_tr_r5",
                "bat_tr_r5",
                acc_t["id"],
                json.dumps(
                    {
                        "publish_mode": "manual",
                        "origin_save_draft": True,
                        "save_draft": False,
                        "draft_published": True,
                        "draft_published_at": dec_pub_iso,
                    }
                ),
                nov_create_iso,
                dec_pub_iso,
            ),
        )
    ov_trend = svc_t.analytics_overview(trend_range="365d")["trend"]
    prev_bucket = next(b for b in ov_trend if b["date"] == prev_month_key)
    curr_bucket = next(b for b in ov_trend if b["date"] == curr_month_key)
    assert prev_bucket["success_jobs"] == 0
    assert curr_bucket["success_jobs"] == 1
    db_t.close()

    # 8. image_note preflight reports first image as resolved_cover instead of custom override
    img1 = tmp_path / "img1.png"
    img1.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    pf_note = svc.validate_batch_preflight(
        content_type="image_note",
        media_paths=[str(img1)],
        title="图文封面",
        description="描述",
        dry_run=True,
        account_ids=[acc_dy["id"]],
        per_account_overrides={acc_dy["id"]: {"cover_path": "/ignored_cover.jpg"}},
    )
    assert pf_note["accounts"][0]["resolved_cover"]["slot"] == "first_image"
    assert pf_note["accounts"][0]["resolved_cover"]["path"] == str(img1)

    db.close()


def test_codex_r6_strategy_dedupe_draft_crash_and_partial_trend_works(tmp_path: Path) -> None:
    from sau_desktop.state_machine import DuplicateJobError

    db = Database(tmp_path / "r6.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc_dy = svc.create_account(platform="douyin", display_name="抖音R6")
    acc_bili = svc.create_account(platform="bilibili", display_name="B站R6")

    # 1. Same video/account/platform/time with local vs platform strategy is deduplicated
    sched_iso = (datetime.now(timezone.utc) + timedelta(days=3)).replace(minute=0, second=0, microsecond=0).isoformat()
    svc.create_batch_with_jobs(
        title_hint="策略去重",
        video_path="/tmp/st.mp4",
        video_sha256="sha_strat_r6",
        jobs_spec=[
            {
                "account_id": acc_dy["id"],
                "payload": {
                    "publish_mode": "scheduled",
                    "scheduled_at": sched_iso,
                    "schedule_strategy": "platform",
                },
            }
        ],
    )
    with pytest.raises(DuplicateJobError):
        svc.create_batch_with_jobs(
            title_hint="策略去重",
            video_path="/tmp/st.mp4",
            video_sha256="sha_strat_r6",
            jobs_spec=[
                {
                    "account_id": acc_dy["id"],
                    "payload": {
                        "publish_mode": "scheduled",
                        "scheduled_at": sched_iso,
                        "schedule_strategy": "local",
                    },
                }
            ],
        )

    # 2. Interrupted draft publish handoff recovers conservatively as UNKNOWN even without commit event
    acc_tc_r6 = svc.create_account(platform="tencent", display_name="视频号R6")
    b_dr = svc.create_batch_with_jobs(
        title_hint="草稿崩溃保守恢复",
        video_path="/tmp/d6.mp4",
        video_sha256="sha_d6",
        jobs_spec=[{"account_id": acc_tc_r6["id"], "payload": {"publish_mode": "manual"}}],
    )
    dr_jid = b_dr["jobs"][0]["id"]
    svc.transition_job(dr_jid, JobStatus.RUNNING)
    svc.transition_job(dr_jid, JobStatus.SUCCESS, work_id="dr_saved_6")
    svc.claim_draft_publish(dr_jid)
    svc.recover_stale_jobs()
    after = svc.get_job(dr_jid)
    assert after["status"] == JobStatus.UNKNOWN.value
    assert after["payload"]["draft_publish_uncertain"] is True

    # 3. Partially successful work (1 success + 1 failed) is NOT counted as success_works in trend
    db_p = Database(tmp_path / "partial_r6.db")
    db_p.init_schema()
    svc_p = ControlPlaneService(db_p, tmp_path / "profiles_p")
    p_dy = svc_p.create_account(platform="douyin", display_name="部分DY")
    p_bili = svc_p.create_account(platform="bilibili", display_name="部分BILI")
    b_part = svc_p.create_batch_with_jobs(
        title_hint="部分成功作品",
        video_path="/tmp/part.mp4",
        video_sha256="sha_part_r6",
        jobs_spec=[
            {"account_id": p_dy["id"], "payload": {"title": "部分"}},
            {"account_id": p_bili["id"], "payload": {"title": "部分"}},
        ],
    )
    j1, j2 = b_part["jobs"][0]["id"], b_part["jobs"][1]["id"]
    svc_p.transition_job(j1, JobStatus.RUNNING)
    svc_p.transition_job(j1, JobStatus.SUCCESS, work_id="w_p1")
    svc_p.transition_job(j2, JobStatus.RUNNING)
    svc_p.transition_job(j2, JobStatus.FAILED, error_detail="boom")
    ov = svc_p.analytics_overview(trend_range="7d")
    today_bucket = next(b for b in ov["trend"] if b["date"] == ov["today"])
    assert today_bucket["total_works"] == 1
    assert today_bucket["total_jobs"] == 2
    assert today_bucket["success_jobs"] == 1
    assert today_bucket["success_works"] == 0
    db_p.close()

    db.close()


def test_codex_r7_minute_dedupe_draft_modes_cooldown_fail_notify_and_retry_date(tmp_path: Path) -> None:
    import json
    from sau_desktop.policies import BEIJING
    from sau_desktop.state_machine import DuplicateJobError

    db = Database(tmp_path / "r7.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc_dy = svc.create_account(platform="douyin", display_name="抖音R7")

    # 1. Minute-precision schedule deduplication: two times 23s apart in same minute collide
    t_min = (datetime.now(timezone.utc) + timedelta(days=4)).replace(second=5, microsecond=0)
    t_min_23 = t_min + timedelta(seconds=23)
    svc.create_batch_with_jobs(
        title_hint="分钟去重",
        video_path="/tmp/min.mp4",
        video_sha256="sha_min_r7",
        jobs_spec=[{"account_id": acc_dy["id"], "payload": {"publish_mode": "scheduled", "scheduled_at": t_min.isoformat()}}],
    )
    with pytest.raises(DuplicateJobError):
        svc.create_batch_with_jobs(
            title_hint="分钟去重",
            video_path="/tmp/min.mp4",
            video_sha256="sha_min_r7",
            jobs_spec=[{"account_id": acc_dy["id"], "payload": {"publish_mode": "scheduled", "scheduled_at": t_min_23.isoformat()}}],
        )

    # 2. Equivalent platform draft modes unify under one key, distinct from public automatic publish
    acc_tc_r7 = svc.create_account(platform="tencent", display_name="视频号R7")
    svc.create_batch_with_jobs(
        title_hint="草稿模式统一",
        video_path="/tmp/dm.mp4",
        video_sha256="sha_dm_r7",
        jobs_spec=[{"account_id": acc_tc_r7["id"], "payload": {"title": "草稿", "publish_mode": "manual"}}],
    )
    with pytest.raises(DuplicateJobError):
        svc.create_batch_with_jobs(
            title_hint="草稿模式统一",
            video_path="/tmp/dm.mp4",
            video_sha256="sha_dm_r7",
            jobs_spec=[
                {
                    "account_id": acc_tc_r7["id"],
                    "payload": {"title": "草稿", "publish_mode": "automatic", "save_draft": True},
                }
            ],
        )
    # Public immediate submission remains distinct from draft-only upload
    pub_b = svc.create_batch_with_jobs(
        title_hint="公开投稿",
        video_path="/tmp/dm.mp4",
        video_sha256="sha_dm_r7",
        jobs_spec=[{"account_id": acc_tc_r7["id"], "payload": {"title": "草稿", "publish_mode": "automatic"}}],
    )
    assert pub_b["jobs"][0]["status"] == JobStatus.QUEUED.value

    # 3. Preflight cooldown excludes unpublished drafts and future native scheduled receipts
    db_cd = Database(tmp_path / "cd_r7.db")
    db_cd.init_schema()
    svc_cd = ControlPlaneService(db_cd, tmp_path / "profiles_cd")
    acc_cd = svc_cd.create_account(platform="tencent", display_name="冷却测试")
    svc_cd.update_account_health(acc_cd["id"], "ok", mark_ok=True)
    # Create 1 unpublished draft (success) + 1 future native schedule (success)
    bd1 = svc_cd.create_batch_with_jobs(
        title_hint="未发草稿",
        video_path="/tmp/cd1.mp4",
        video_sha256="sha_cd1",
        jobs_spec=[{"account_id": acc_cd["id"], "payload": {"publish_mode": "manual"}}],
    )
    svc_cd.transition_job(bd1["jobs"][0]["id"], JobStatus.RUNNING)
    svc_cd.transition_job(bd1["jobs"][0]["id"], JobStatus.SUCCESS, work_id="w_cd_dr")
    fut_sched = (datetime.now(timezone.utc) + timedelta(days=3)).replace(minute=0, second=0, microsecond=0).isoformat()
    bs1 = svc_cd.create_batch_with_jobs(
        title_hint="未来排期",
        video_path="/tmp/cd2.mp4",
        video_sha256="sha_cd2",
        jobs_spec=[
            {
                "account_id": acc_cd["id"],
                "payload": {"publish_mode": "scheduled", "scheduled_at": fut_sched, "schedule_strategy": "platform"},
            }
        ],
    )
    svc_cd.transition_job(bs1["jobs"][0]["id"], JobStatus.RUNNING)
    svc_cd.transition_job(bs1["jobs"][0]["id"], JobStatus.SUCCESS, work_id="w_cd_sch")
    pf_cd = svc_cd.validate_batch_preflight(
        content_type="video",
        video_path="/tmp/cd3.mp4",
        title="新作品",
        dry_run=True,
        account_ids=[acc_cd["id"]],
    )
    assert not any("建议间隔" in w or "24 小时内" in w for w in pf_cd["accounts"][0]["warnings"])
    db_cd.close()

    # 4. _fail_queued_job on last real job triggers batch completion notification
    notes: list[dict[str, object]] = []

    class _CapNotifier:
        def notify(self, kind: str, **kwargs: object) -> None:
            notes.append({"kind": kind, **kwargs})

    sched_n = JobScheduler(
        service=svc,
        adapter=_RecordingAdapter(),
        event_bus=EventBus(),
        notifier=_CapNotifier(),
    )
    b_fail = svc.create_batch_with_jobs(
        title_hint="预派发失败通知",
        video_path="/tmp/fn.mp4",
        video_sha256="sha_fn_r7",
        jobs_spec=[
            {
                "account_id": acc_dy["id"],
                "payload": {"publish_mode": "scheduled", "scheduled_at": fut_sched},
            }
        ],
    )
    sched_n._fail_queued_job(
        b_fail["jobs"][0]["id"],
        "missed lead time",
        expected_scheduled_at=fut_sched,
        expected_publish_mode="scheduled",
    )
    assert len(notes) == 1
    assert notes[0]["extra"]["failed"] == 1  # type: ignore[index]

    # 5. Immediate job created last month and retried to SUCCESS today uses today's published_at date
    db_rt = Database(tmp_path / "retry_date_r7.db")
    db_rt.init_schema()
    svc_rt = ControlPlaneService(db_rt, tmp_path / "profiles_rt")
    acc_rt = svc_rt.create_account(platform="douyin", display_name="跨月重试号")
    bj_now = datetime.now(BEIJING)
    prev_month_dt = bj_now.replace(day=1) - timedelta(days=10)
    prev_month_iso = prev_month_dt.astimezone(timezone.utc).isoformat()
    with db_rt.transaction() as conn:
        conn.execute(
            """
            INSERT INTO publish_batches (
                id, title_hint, content_type, video_path, video_sha256,
                media_paths_json, content_body, article_theme, group_ids_json,
                cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
            ) VALUES (?, ?, 'video', '/tmp/rt.mp4', 'sha_rt_r7', '[]', '', 'modern', '[]', '{}', NULL, 0, '{}', ?)
            """,
            ("bat_rt_r7", "跨月重试", prev_month_iso),
        )
        conn.execute(
            """
            INSERT INTO publish_jobs (
                id, batch_id, account_id, platform, payload_json, status,
                idempotency_key, clicked_publish, created_at, updated_at
            ) VALUES (?, ?, ?, 'douyin', ?, 'failed', 'idem_rt_r7', 0, ?, ?)
            """,
            (
                "job_rt_r7",
                "bat_rt_r7",
                acc_rt["id"],
                json.dumps({"publish_mode": "automatic"}),
                prev_month_iso,
                prev_month_iso,
            ),
        )
    svc_rt.retry_job("job_rt_r7")
    svc_rt.transition_job("job_rt_r7", JobStatus.RUNNING)
    ok_rt = svc_rt.transition_job("job_rt_r7", JobStatus.SUCCESS, work_id="w_rt_ok")
    assert ok_rt["payload"]["published_at"]
    ov_rt = svc_rt.analytics_overview(trend_range="7d")
    today_cell = next(d for d in ov_rt["calendar"]["days"] if d["date"] == ov_rt["today"])
    assert any(j["id"] == "job_rt_r7" for item in today_cell["items"] for j in item["jobs"])
    today_bucket = next(b for b in ov_rt["trend"] if b["date"] == ov_rt["today"])
    assert today_bucket["success_jobs"] == 1
    assert today_bucket["success_works"] == 1
    db_rt.close()

    db.close()


