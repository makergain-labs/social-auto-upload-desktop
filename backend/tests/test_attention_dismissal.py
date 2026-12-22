from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.security import generate_token
from sadou.state_machine import ErrorCode, JobStatus


def _setup_app(tmp_path: Path, port: int = 17899):
    settings = Settings(home_dir=tmp_path / "sau-home", port=port)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=port)
    headers = {"Authorization": f"Bearer {token}"}
    return app, headers


def _create_account(client: TestClient, headers: dict[str, str], account_id: str, platform: str = "douyin") -> None:
    resp = client.post(
        "/api/v1/accounts",
        headers=headers,
        json={
            "platform": platform,
            "display_name": f"Acct {account_id}",
            "account_id": account_id,
        },
    )
    assert resp.status_code == 201


def _create_batch(
    client: TestClient,
    headers: dict[str, str],
    *,
    title: str,
    sha: str,
    jobs: list[dict],
) -> dict:
    resp = client.post(
        "/api/v1/batches",
        headers=headers,
        json={
            "title_hint": title,
            "video_path": f"/tmp/{sha}.mp4",
            "video_sha256": sha,
            "jobs": jobs,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_single_job_dismiss_restore_and_rejections(tmp_path: Path) -> None:
    app, headers = _setup_app(tmp_path, 17891)
    with TestClient(app, base_url="http://127.0.0.1:17891") as client:
        svc = app.state.service
        _create_account(client, headers, "acc_a")
        _create_account(client, headers, "acc_b")
        _create_account(client, headers, "acc_c")
        _create_account(client, headers, "acc_d")
        _create_account(client, headers, "acc_e")
        _create_account(client, headers, "acc_f")

        batch = _create_batch(
            client,
            headers,
            title="Dismiss Scenarios",
            sha="sha_dismiss_1",
            jobs=[
                {"account_id": "acc_a", "platform": "douyin", "payload": {"title": "Fail"}},
                {"account_id": "acc_b", "platform": "douyin", "payload": {"title": "Unknown"}},
                {"account_id": "acc_c", "platform": "douyin", "payload": {"title": "Unconfirmed"}},
                {"account_id": "acc_d", "platform": "douyin", "payload": {"title": "Waiting"}},
                {"account_id": "acc_e", "platform": "douyin", "payload": {"title": "Queued"}},
                {"account_id": "acc_f", "platform": "douyin", "payload": {"title": "Success"}},
            ],
        )
        jobs = {j["payload"]["title"]: j["id"] for j in batch["jobs"]}
        id_fail = jobs["Fail"]
        id_unknown = jobs["Unknown"]
        id_unconfirmed = jobs["Unconfirmed"]
        id_waiting = jobs["Waiting"]
        id_queued = jobs["Queued"]
        id_success = jobs["Success"]

        # Move jobs into desired statuses
        svc.transition_job(id_fail, JobStatus.RUNNING)
        svc.transition_job(id_fail, JobStatus.FAILED, error_code=ErrorCode.PLATFORM_RISK, error_detail="blocked")

        svc.transition_job(id_unknown, JobStatus.RUNNING)
        svc.mark_commit_point(id_unknown)
        svc.transition_job(id_unknown, JobStatus.UNKNOWN, error_detail="lost receipt")

        svc.transition_job(id_unconfirmed, JobStatus.RUNNING)
        svc.transition_job(id_unconfirmed, JobStatus.SUCCESS, work_id="w_unc")
        svc.apply_verify_result(id_unconfirmed, ok=False, message="未找到")

        svc.transition_job(id_waiting, JobStatus.RUNNING)
        svc.enter_waiting_human(id_waiting, reason="qr", message="scan qr")

        svc.transition_job(id_success, JobStatus.RUNNING)
        svc.transition_job(id_success, JobStatus.SUCCESS, work_id="w_ok")

        # Cancelled job & dry_run job
        _create_account(client, headers, "acc_g")
        batch_extra = _create_batch(
            client,
            headers,
            title="Extra",
            sha="sha_dismiss_extra",
            jobs=[
                {"account_id": "acc_g", "platform": "douyin", "payload": {"title": "Cancelled"}},
                {"account_id": "acc_a", "platform": "douyin", "payload": {"title": "DryRun", "dry_run": True}},
            ],
        )
        extra_jobs = {j["payload"]["title"]: j["id"] for j in batch_extra["jobs"]}
        id_cancelled = extra_jobs["Cancelled"]
        id_dry = extra_jobs["DryRun"]
        svc.cancel_job(id_cancelled, reason="manual cancel")
        svc.transition_job(id_dry, JobStatus.RUNNING)
        svc.transition_job(id_dry, JobStatus.FAILED, error_code=ErrorCode.ENGINE_BUG, error_detail="dry fail")

        # Before dismissal: analytics counts fail + unknown + unconfirmed + waiting_human = 4
        ov_before = client.get("/api/v1/analytics/overview", headers=headers).json()
        assert ov_before["kpi"]["attention_jobs"] == 4
        assert ov_before["kpi"]["failed_jobs"] == 1
        assert ov_before["kpi"]["unknown_jobs"] == 1
        rate_before = ov_before["kpi"]["success_rate"]

        # Rejections for ineligible statuses
        for ineligible_id in (id_waiting, id_queued, id_success, id_cancelled, id_dry):
            resp = client.post(
                f"/api/v1/jobs/{ineligible_id}/dismiss-attention",
                headers=headers,
                json={"reason": "should fail"},
            )
            assert resp.status_code == 409, f"Expected 409 for {ineligible_id}, got {resp.status_code}"

        # Dismiss running job rejected
        svc.transition_job(id_queued, JobStatus.RUNNING)
        assert client.post(f"/api/v1/jobs/{id_queued}/dismiss-attention", headers=headers).status_code == 409

        # Dismiss failed, unknown, and unconfirmed
        r_fail = client.post(
            f"/api/v1/jobs/{id_fail}/dismiss-attention",
            headers=headers,
            json={"reason": "won't fix"},
        )
        assert r_fail.status_code == 200
        assert r_fail.json()["attention_dismissed"] is True
        assert r_fail.json()["attention_dismissed_at"] is not None

        # Idempotent repeat call
        r_fail_2 = client.post(f"/api/v1/jobs/{id_fail}/dismiss-attention", headers=headers, json={})
        assert r_fail_2.status_code == 200
        assert r_fail_2.json()["attention_dismissed"] is True

        r_unk = client.post(f"/api/v1/jobs/{id_unknown}/dismiss-attention", headers=headers, json={})
        assert r_unk.status_code == 200
        assert r_unk.json()["attention_dismissed"] is True
        assert r_unk.json()["status"] == "unknown"

        r_unc = client.post(f"/api/v1/jobs/{id_unconfirmed}/dismiss-attention", headers=headers, json={})
        assert r_unc.status_code == 200
        assert r_unc.json()["attention_dismissed"] is True

        # Analytics KPI drops to only waiting_human = 1, while historical metrics stay intact
        ov_after = client.get("/api/v1/analytics/overview", headers=headers).json()
        assert ov_after["kpi"]["attention_jobs"] == 1
        assert ov_after["kpi"]["failed_jobs"] == 1
        assert ov_after["kpi"]["unknown_jobs"] == 1
        assert ov_after["kpi"]["success_rate"] == rate_before

        # Calendar cell reflects dismissed status and excludes dismissed from attention_jobs
        cal_days = ov_after["calendar"]["days"]
        day_with_items = [d for d in cal_days if d["items"]]
        assert day_with_items
        total_cal_att = sum(d["attention_jobs"] for d in day_with_items)
        assert total_cal_att == 1
        cal_jobs = [j for d in day_with_items for it in d["items"] for j in it["jobs"]]
        cal_by_id = {j["id"]: j for j in cal_jobs}
        assert cal_by_id[id_fail]["attention_dismissed"] is True
        assert cal_by_id[id_unknown]["attention_dismissed"] is True
        assert cal_by_id[id_waiting]["attention_dismissed"] is False

        # Anti-double-post protection preserved for dismissed unknown job
        assert client.post(f"/api/v1/jobs/{id_unknown}/retry", headers=headers).status_code == 409
        dup_resp = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "Dup Unknown",
                "video_path": "/tmp/sha_dismiss_1.mp4",
                "video_sha256": "sha_dismiss_1",
                "jobs": [{"account_id": "acc_b", "platform": "douyin", "payload": {"title": "Unknown"}}],
            },
        )
        assert dup_resp.status_code == 409
        assert dup_resp.json()["existing_job_id"] == id_unknown

        # Restore reminder brings attention_jobs back up
        restored = client.post(f"/api/v1/jobs/{id_fail}/restore-attention", headers=headers)
        assert restored.status_code == 200
        assert restored.json()["attention_dismissed"] is False
        assert restored.json()["attention_dismissed_at"] is None
        ov_restored = client.get("/api/v1/analytics/overview", headers=headers).json()
        assert ov_restored["kpi"]["attention_jobs"] == 2


def test_retry_resolve_and_bulk_dismiss(tmp_path: Path) -> None:
    app, headers = _setup_app(tmp_path, 17892)
    with TestClient(app, base_url="http://127.0.0.1:17892") as client:
        svc = app.state.service
        _create_account(client, headers, "acc_1")
        _create_account(client, headers, "acc_2")
        _create_account(client, headers, "acc_3")
        _create_account(client, headers, "acc_4")

        b1 = _create_batch(
            client,
            headers,
            title="Retry & Resolve",
            sha="sha_rr_1",
            jobs=[
                {"account_id": "acc_1", "platform": "douyin", "payload": {"title": "F1"}},
                {"account_id": "acc_2", "platform": "douyin", "payload": {"title": "F2"}},
                {"account_id": "acc_3", "platform": "douyin", "payload": {"title": "U1"}},
                {"account_id": "acc_4", "platform": "douyin", "payload": {"title": "W1"}},
            ],
        )
        jm = {j["payload"]["title"]: j for j in b1["jobs"]}
        f1_id, f1_key = jm["F1"]["id"], jm["F1"]["idempotency_key"]
        f2_id = jm["F2"]["id"]
        u1_id = jm["U1"]["id"]
        w1_id = jm["W1"]["id"]

        svc.transition_job(f1_id, JobStatus.RUNNING)
        svc.transition_job(f1_id, JobStatus.FAILED, error_code=ErrorCode.NETWORK, error_detail="timeout")

        svc.transition_job(f2_id, JobStatus.RUNNING)
        svc.transition_job(f2_id, JobStatus.FAILED, error_code=ErrorCode.NETWORK, error_detail="timeout")

        svc.transition_job(u1_id, JobStatus.RUNNING)
        svc.mark_commit_point(u1_id)
        svc.transition_job(u1_id, JobStatus.UNKNOWN, error_detail="unknown")

        svc.transition_job(w1_id, JobStatus.RUNNING)
        svc.enter_waiting_human(w1_id, reason="qr", message="scan")

        # Dismiss F1 -> batch retry-failed skips F1 and retries only F2
        d_f1 = client.post(f"/api/v1/jobs/{f1_id}/dismiss-attention", headers=headers, json={})
        assert d_f1.status_code == 200
        assert d_f1.json()["idempotency_key"] == f1_key

        rf = client.post(f"/api/v1/batches/{b1['id']}/retry-failed", headers=headers)
        assert rf.status_code == 200
        assert rf.json()["retried_job_ids"] == [f2_id]
        skipped_f1 = [s for s in rf.json()["skipped"] if s["job_id"] == f1_id]
        assert len(skipped_f1) == 1
        assert "已忽略" in skipped_f1[0]["reason"]

        # Manual single-job retry on dismissed F1 clears attention_dismissed and keeps idempotency key
        r_f1 = client.post(f"/api/v1/jobs/{f1_id}/retry", headers=headers)
        assert r_f1.status_code == 200
        assert r_f1.json()["status"] == "queued"
        assert r_f1.json()["attention_dismissed"] is False
        assert r_f1.json()["idempotency_key"] == f1_key

        # Dismiss U1, then resolve U1 -> clears attention_dismissed
        assert client.post(f"/api/v1/jobs/{u1_id}/dismiss-attention", headers=headers, json={}).status_code == 200
        res_u1 = client.post(
            f"/api/v1/jobs/{u1_id}/resolve-unknown",
            headers=headers,
            json={"resolution": "success", "work_url": "https://example.com/1"},
        )
        assert res_u1.status_code == 200
        assert res_u1.json()["attention_dismissed"] is False

        # Bulk dismiss by job_ids, batch_ids, and all_attention
        svc.transition_job(f1_id, JobStatus.RUNNING)
        svc.transition_job(f1_id, JobStatus.FAILED, error_code=ErrorCode.NETWORK, error_detail="fail again")
        svc.transition_job(f2_id, JobStatus.RUNNING)
        svc.transition_job(f2_id, JobStatus.FAILED, error_code=ErrorCode.NETWORK, error_detail="fail again")

        # Bulk by job_ids
        bulk_j = client.post(
            "/api/v1/jobs/dismiss-attention",
            headers=headers,
            json={"job_ids": [f1_id, w1_id, u1_id]},
        )
        assert bulk_j.status_code == 200
        assert bulk_j.json()["dismissed_job_ids"] == [f1_id]
        assert bulk_j.json()["skipped_waiting_human"] == 1
        assert bulk_j.json()["skipped_other"] == 1

        # Bulk by batch_ids
        bulk_b = client.post(
            "/api/v1/jobs/dismiss-attention",
            headers=headers,
            json={"batch_ids": [b1["id"]]},
        )
        assert bulk_b.status_code == 200
        assert bulk_b.json()["dismissed_job_ids"] == [f2_id]
        assert bulk_b.json()["skipped_waiting_human"] == 1

        # Add another failed batch and clear via all_attention
        b2 = _create_batch(
            client,
            headers,
            title="Second Batch",
            sha="sha_rr_2",
            jobs=[{"account_id": "acc_1", "platform": "douyin", "payload": {"title": "F3"}}],
        )
        f3_id = b2["jobs"][0]["id"]
        svc.transition_job(f3_id, JobStatus.RUNNING)
        svc.transition_job(f3_id, JobStatus.FAILED, error_code=ErrorCode.PLATFORM_RISK, error_detail="blocked")

        bulk_all = client.post(
            "/api/v1/jobs/dismiss-attention",
            headers=headers,
            json={"all_attention": True, "reason": "cleanup"},
        )
        assert bulk_all.status_code == 200
        assert bulk_all.json()["dismissed_job_ids"] == [f3_id]
        assert bulk_all.json()["skipped_waiting_human"] == 1

        # Only waiting_human remains in attention_jobs
        ov = client.get("/api/v1/analytics/overview", headers=headers).json()
        assert ov["kpi"]["attention_jobs"] == 1
