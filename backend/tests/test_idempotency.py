from __future__ import annotations

from pathlib import Path

import pytest

from sau_desktop.db import Database
from sau_desktop.service import ControlPlaneService
from sau_desktop.state_machine import (
    DuplicateJobError,
    ErrorCode,
    JobStatus,
    compute_idempotency_key,
)


def test_idempotency_key_is_canonical_across_dict_order() -> None:
    k1 = compute_idempotency_key(
        "deadbeef", "acc_1", "douyin", {"title": "hello", "tags": ["a", "b"], "ai": False}
    )
    k2 = compute_idempotency_key(
        "deadbeef", "acc_1", "douyin", {"ai": False, "tags": ["a", "b"], "title": "hello"}
    )
    k3 = compute_idempotency_key(
        "deadbeef", "acc_1", "bilibili", {"title": "hello", "tags": ["a", "b"], "ai": False}
    )
    assert k1 == k2
    assert k1 != k3


@pytest.mark.parametrize(
    "blocking_status",
    [
        JobStatus.QUEUED,
        JobStatus.RUNNING,
        JobStatus.WAITING_HUMAN,
        JobStatus.SUCCESS,
        JobStatus.UNKNOWN,
    ],
)
def test_duplicate_job_blocked_for_non_failed_statuses(
    tmp_path: Path, blocking_status: JobStatus
) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    try:
        acc = svc.create_account("douyin", "Main", account_id="acc_dup")
        batch = svc.create_batch_with_jobs(
            title_hint="First",
            video_path="/tmp/v.mp4",
            video_sha256="sha_dup_test",
            jobs_spec=[{"account_id": acc["id"], "platform": "douyin", "payload": {"t": "1", "a": 2}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        if blocking_status is JobStatus.RUNNING:
            svc.transition_job(job_id, JobStatus.RUNNING)
        elif blocking_status is JobStatus.WAITING_HUMAN:
            svc.transition_job(job_id, JobStatus.RUNNING)
            svc.enter_waiting_human(job_id, "captcha", "slider")
        elif blocking_status is JobStatus.SUCCESS:
            svc.transition_job(job_id, JobStatus.RUNNING)
            svc.transition_job(job_id, JobStatus.SUCCESS)
        elif blocking_status is JobStatus.UNKNOWN:
            svc.transition_job(job_id, JobStatus.RUNNING)
            svc.transition_job(job_id, JobStatus.UNKNOWN)

        # Re-submitting same payload with different key ordering must raise DuplicateJobError
        with pytest.raises(DuplicateJobError) as exc_info:
            svc.create_batch_with_jobs(
                title_hint="Duplicate",
                video_path="/tmp/v.mp4",
                video_sha256="sha_dup_test",
                jobs_spec=[
                    {"account_id": acc["id"], "platform": "douyin", "payload": {"a": 2, "t": "1"}}
                ],
                initial_status=JobStatus.QUEUED,
            )
        assert exc_info.value.existing_job_id == job_id
        assert exc_info.value.existing_status == blocking_status.value
    finally:
        db.close()


def test_retry_failed_in_batch_only_retries_failed_and_skips_success_unknown(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    try:
        acc_dy = svc.create_account("douyin", "DY", account_id="acc_dy")
        acc_bili = svc.create_account("bilibili", "Bili", account_id="acc_bili")
        acc_xhs = svc.create_account("xiaohongshu", "XHS", account_id="acc_xhs")

        batch = svc.create_batch_with_jobs(
            title_hint="Multi Platform",
            video_path="/tmp/multi.mp4",
            video_sha256="sha_multi",
            jobs_spec=[
                {"account_id": acc_dy["id"], "platform": "douyin", "payload": {"title": "T"}},
                {"account_id": acc_bili["id"], "platform": "bilibili", "payload": {"title": "T"}},
                {"account_id": acc_xhs["id"], "platform": "xiaohongshu", "payload": {"title": "T"}},
            ],
            allow_high_risk_auto_publish=True,
            initial_status=JobStatus.QUEUED,
        )
        by_plat = {j["platform"]: j["id"] for j in batch["jobs"]}

        # douyin -> success
        svc.transition_job(by_plat["douyin"], JobStatus.RUNNING)
        svc.transition_job(by_plat["douyin"], JobStatus.SUCCESS, work_id="dy_1")
        # bilibili -> unknown (post-commit)
        svc.transition_job(by_plat["bilibili"], JobStatus.RUNNING)
        svc.mark_commit_point(by_plat["bilibili"])
        svc.transition_job(by_plat["bilibili"], JobStatus.UNKNOWN, error_detail="disconnect")
        # xiaohongshu -> failed
        svc.transition_job(by_plat["xiaohongshu"], JobStatus.RUNNING)
        svc.transition_job(by_plat["xiaohongshu"], JobStatus.FAILED, error_code=ErrorCode.NETWORK)

        res = svc.retry_failed_in_batch(batch["id"])
        assert res["retried_job_ids"] == [by_plat["xiaohongshu"]]
        skipped_by_id = {s["job_id"]: s["status"] for s in res["skipped"]}
        assert skipped_by_id == {
            by_plat["douyin"]: "success",
            by_plat["bilibili"]: "unknown",
        }

        assert svc.get_job(by_plat["xiaohongshu"])["status"] == "queued"
        assert svc.get_job(by_plat["douyin"])["status"] == "success"
        assert svc.get_job(by_plat["bilibili"])["status"] == "unknown"

        # After manually resolving unknown -> failed, retry succeeds and clears clicked_publish
        resolved = svc.resolve_unknown_job(
            by_plat["bilibili"],
            JobStatus.FAILED,
            error_code=ErrorCode.NETWORK,
            note="Verified not published",
        )
        assert resolved["status"] == "failed"
        assert resolved["clicked_publish"] is False

        retried_bili = svc.retry_job(by_plat["bilibili"])
        assert retried_bili["status"] == "queued"
        assert retried_bili["clicked_publish"] is False
    finally:
        db.close()
