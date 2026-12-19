from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.db import Database
from sau_desktop.security import generate_token
from sau_desktop.service import ControlPlaneService
from sau_desktop.state_machine import ErrorCode, JobStatus


def test_daemon_startup_recovers_all_running_to_unknown(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau-home", port=17865)
    db = Database(settings.db_path)
    db.init_schema()
    svc = ControlPlaneService(db, settings.profiles_dir)
    acc = svc.create_account("bilibili", "Bili Main", account_id="acc_bili")

    batch = svc.create_batch_with_jobs(
        title_hint="Crash Recovery Test",
        video_path="/tmp/video.mp4",
        video_sha256="sha_crash_test",
        jobs_spec=[
            {"account_id": acc["id"], "platform": "bilibili", "payload": {"part": "running_pre"}},
            {"account_id": acc["id"], "platform": "bilibili", "payload": {"part": "running_post"}},
            {"account_id": acc["id"], "platform": "bilibili", "payload": {"part": "queued"}},
            {"account_id": acc["id"], "platform": "bilibili", "payload": {"part": "success"}},
            {"account_id": acc["id"], "platform": "bilibili", "payload": {"part": "failed"}},
            {"account_id": acc["id"], "platform": "bilibili", "payload": {"part": "wait_pre"}},
            {"account_id": acc["id"], "platform": "bilibili", "payload": {"part": "wait_post"}},
        ],
        initial_status=JobStatus.QUEUED,
    )
    by_part = {job["payload"]["part"]: job["id"] for job in batch["jobs"]}

    # running_pre (clicked_publish=0)
    svc.transition_job(by_part["running_pre"], JobStatus.RUNNING, lease_until="2099-01-01T00:00:00Z")
    # running_post (clicked_publish=1)
    svc.transition_job(by_part["running_post"], JobStatus.RUNNING, lease_until="2099-01-01T00:00:00Z")
    svc.mark_commit_point(by_part["running_post"])
    # success
    svc.transition_job(by_part["success"], JobStatus.RUNNING)
    svc.transition_job(by_part["success"], JobStatus.SUCCESS, work_id="bv_1")
    # failed
    svc.transition_job(by_part["failed"], JobStatus.RUNNING)
    svc.transition_job(by_part["failed"], JobStatus.FAILED, error_code=ErrorCode.NETWORK)
    # waiting_human pre-commit
    svc.transition_job(by_part["wait_pre"], JobStatus.RUNNING)
    svc.enter_waiting_human(by_part["wait_pre"], "captcha", "slider")
    # waiting_human post-commit
    svc.transition_job(by_part["wait_post"], JobStatus.RUNNING)
    svc.mark_commit_point(by_part["wait_post"])
    svc.enter_waiting_human(by_part["wait_post"], "captcha", "post-commit check")
    db.close()

    # Boot a fresh FastAPI daemon app — lifespan MUST run crash recovery
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865)
    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        headers = {"Authorization": f"Bearer {token}"}
        health = client.get("/health", headers=headers)
        assert health.status_code == 200
        recovery = health.json()["recovery_summary"]
        assert recovery == {
            "running_to_unknown": 2,
            "waiting_human_to_unknown": 1,
            "waiting_human_to_failed": 1,
        }

        jobs = {
            j["payload"]["part"]: j
            for j in client.get("/api/v1/jobs", headers=headers).json()
        }
        assert jobs["running_pre"]["status"] == "unknown"
        assert jobs["running_pre"]["lease_until"] is None
        assert jobs["running_post"]["status"] == "unknown"
        assert jobs["running_post"]["lease_until"] is None
        assert jobs["queued"]["status"] == "queued"
        assert jobs["success"]["status"] == "success"
        assert jobs["failed"]["status"] == "failed"
        assert jobs["wait_pre"]["status"] == "failed"
        assert jobs["wait_pre"]["error_code"] == "auth_required"
        assert jobs["wait_post"]["status"] == "unknown"

        logs = client.get(f"/api/v1/jobs/{by_part['running_pre']}/logs", headers=headers).json()
        assert any("unknown" in entry["message"] and "restart" in entry["message"] for entry in logs)
