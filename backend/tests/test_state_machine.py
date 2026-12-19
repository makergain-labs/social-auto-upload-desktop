from __future__ import annotations

from pathlib import Path

import pytest

from sau_desktop.db import Database
from sau_desktop.service import ControlPlaneService
from sau_desktop.state_machine import ErrorCode, InvalidTransitionError, JobStatus


def _setup_service(tmp_path: Path) -> tuple[Database, ControlPlaneService, str]:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    acc = svc.create_account("douyin", "Test Account", account_id="acc_main")
    return db, svc, acc["id"]


def _new_job(
    svc: ControlPlaneService,
    account_id: str,
    *,
    video_sha: str = "sha_v1",
    initial_status: JobStatus = JobStatus.DRAFT,
) -> dict:
    batch = svc.create_batch_with_jobs(
        title_hint="Demo",
        video_path="/tmp/demo.mp4",
        video_sha256=video_sha,
        jobs_spec=[{"account_id": account_id, "platform": "douyin", "payload": {"title": video_sha}}],
        initial_status=initial_status,
    )
    return batch["jobs"][0]


def test_happy_path_draft_to_success(tmp_path: Path) -> None:
    db, svc, acc_id = _setup_service(tmp_path)
    try:
        job = _new_job(svc, acc_id, initial_status=JobStatus.DRAFT)
        job = svc.transition_job(job["id"], JobStatus.VALIDATING)
        job = svc.transition_job(job["id"], JobStatus.QUEUED)
        job = svc.transition_job(job["id"], JobStatus.RUNNING, lease_until="2099-01-01T00:00:00Z")
        job = svc.mark_commit_point(job["id"])
        assert job["clicked_publish"] is True
        job = svc.transition_job(
            job["id"],
            JobStatus.SUCCESS,
            work_id="vid_123",
            work_url="https://example.com/v/123",
        )
        assert job["status"] == "success"
        assert job["work_id"] == "vid_123"
        assert job["lease_until"] is None
    finally:
        db.close()


def test_waiting_human_resume_and_timeout(tmp_path: Path) -> None:
    db, svc, acc_id = _setup_service(tmp_path)
    try:
        # Resume path
        j1 = _new_job(svc, acc_id, video_sha="sha_resume", initial_status=JobStatus.QUEUED)
        svc.transition_job(j1["id"], JobStatus.RUNNING)
        j1 = svc.enter_waiting_human(j1["id"], "captcha", "Please solve slider")
        assert j1["status"] == "waiting_human"
        j1 = svc.resume_from_waiting_human(j1["id"])
        assert j1["status"] == "running"
        j1 = svc.transition_job(j1["id"], JobStatus.SUCCESS, work_id="w1")
        assert j1["status"] == "success"

        # Timeout path -> failed:auth_required
        j2 = _new_job(svc, acc_id, video_sha="sha_timeout", initial_status=JobStatus.QUEUED)
        svc.transition_job(j2["id"], JobStatus.RUNNING)
        svc.enter_waiting_human(j2["id"], "qr_login", "Scan QR code")
        j2 = svc.timeout_waiting_human(j2["id"], "QR expired")
        assert j2["status"] == "failed"
        assert j2["error_code"] == ErrorCode.AUTH_REQUIRED.value
    finally:
        db.close()


def test_commit_point_blocks_direct_running_to_failed(tmp_path: Path) -> None:
    db, svc, acc_id = _setup_service(tmp_path)
    try:
        job = _new_job(svc, acc_id, initial_status=JobStatus.QUEUED)
        svc.transition_job(job["id"], JobStatus.RUNNING)
        svc.mark_commit_point(job["id"])

        with pytest.raises(InvalidTransitionError):
            svc.transition_job(job["id"], JobStatus.FAILED, error_code=ErrorCode.NETWORK)

        crashed = svc.handle_runner_crash(job["id"], "Lost connection after clicking publish")
        assert crashed["status"] == "unknown"
        assert crashed["clicked_publish"] is True
    finally:
        db.close()


def test_unknown_never_auto_retries_and_only_resolves_manually(tmp_path: Path) -> None:
    db, svc, acc_id = _setup_service(tmp_path)
    try:
        job = _new_job(svc, acc_id, initial_status=JobStatus.QUEUED)
        svc.transition_job(job["id"], JobStatus.RUNNING)
        svc.mark_commit_point(job["id"])
        svc.transition_job(job["id"], JobStatus.UNKNOWN, error_detail="timeout")

        for disallowed in (
            JobStatus.QUEUED,
            JobStatus.RUNNING,
            JobStatus.CANCELLED,
            JobStatus.DRAFT,
            JobStatus.SUCCESS,
            JobStatus.FAILED,
        ):
            with pytest.raises(InvalidTransitionError):
                svc.transition_job(job["id"], disallowed)

        with pytest.raises(InvalidTransitionError):
            svc.retry_job(job["id"])

        resolved = svc.resolve_unknown_job(
            job["id"],
            JobStatus.SUCCESS,
            work_id="vid_ok",
            work_url="https://example.com/v/ok",
            note="Confirmed on creator dashboard",
        )
        assert resolved["status"] == "success"
        assert resolved["work_id"] == "vid_ok"
    finally:
        db.close()


def test_cancel_rules_for_active_and_terminal_states(tmp_path: Path) -> None:
    db, svc, acc_id = _setup_service(tmp_path)
    try:
        # Cancellable states
        for idx, start_status in enumerate(
            (
                JobStatus.DRAFT,
                JobStatus.VALIDATING,
                JobStatus.QUEUED,
                JobStatus.RUNNING,
                JobStatus.WAITING_HUMAN,
            )
        ):
            job = _new_job(
                svc,
                acc_id,
                video_sha=f"sha_cancel_{idx}",
                initial_status=(
                    start_status
                    if start_status in (JobStatus.DRAFT, JobStatus.VALIDATING, JobStatus.QUEUED)
                    else JobStatus.QUEUED
                ),
            )
            if start_status is JobStatus.RUNNING:
                svc.transition_job(job["id"], JobStatus.RUNNING)
            elif start_status is JobStatus.WAITING_HUMAN:
                svc.transition_job(job["id"], JobStatus.RUNNING)
                svc.enter_waiting_human(job["id"], "captcha", "need user")
            cancelled = svc.cancel_job(job["id"])
            assert cancelled["status"] == "cancelled"
            # Cannot cancel twice
            with pytest.raises(InvalidTransitionError):
                svc.cancel_job(job["id"])

        # Cannot cancel success or unknown
        j_ok = _new_job(svc, acc_id, video_sha="sha_ok", initial_status=JobStatus.QUEUED)
        svc.transition_job(j_ok["id"], JobStatus.RUNNING)
        svc.transition_job(j_ok["id"], JobStatus.SUCCESS)
        with pytest.raises(InvalidTransitionError):
            svc.cancel_job(j_ok["id"])

        j_unk = _new_job(svc, acc_id, video_sha="sha_unk", initial_status=JobStatus.QUEUED)
        svc.transition_job(j_unk["id"], JobStatus.RUNNING)
        svc.transition_job(j_unk["id"], JobStatus.UNKNOWN)
        with pytest.raises(InvalidTransitionError):
            svc.cancel_job(j_unk["id"])
    finally:
        db.close()
