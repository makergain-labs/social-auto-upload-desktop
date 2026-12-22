from __future__ import annotations

import os
import stat
from pathlib import Path

from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings
from sadou.security import generate_token
from sadou.state_machine import ErrorCode, JobStatus


def test_end_to_end_api_flow(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau-home", port=17865)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        # Health & browsers
        h = client.get("/health", headers=headers)
        assert h.status_code == 200
        assert h.json()["db_journal_mode"] == "wal"

        b = client.get("/api/v1/system/browsers", headers=headers)
        assert b.status_code == 200
        assert "install_links" in b.json()

        # Group + account (with 0700 isolated profile dir)
        grp = client.post(
            "/api/v1/account-groups",
            headers=headers,
            json={"name": "Tech Channel", "default_tags": ["ai", "coding"]},
        )
        assert grp.status_code == 201
        group_id = grp.json()["id"]

        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={
                "platform": "douyin",
                "display_name": "Main Douyin",
                "group_id": group_id,
                "account_id": "acc_dy_main",
            },
        )
        assert acc.status_code == 201
        profile_dir = Path(acc.json()["profile_dir"])
        assert profile_dir.is_dir()
        if os.name != "nt":
            assert stat.S_IMODE(profile_dir.stat().st_mode) == 0o700

        # Invalid traversal account_id rejected
        bad_acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "Bad", "account_id": "../escape"},
        )
        assert bad_acc.status_code == 400

        # Create batch with one job
        batch_resp = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "API Flow Demo",
                "video_path": "/tmp/demo.mp4",
                "video_sha256": "sha_api_1",
                "jobs": [
                    {
                        "account_id": "acc_dy_main",
                        "platform": "douyin",
                        "payload": {"title": "Hello", "tags": ["ai"]},
                    }
                ],
            },
        )
        assert batch_resp.status_code == 201
        batch_id = batch_resp.json()["id"]
        job_id = batch_resp.json()["jobs"][0]["id"]

        # Duplicate batch blocked with 409
        dup_resp = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "Dup",
                "video_path": "/tmp/demo.mp4",
                "video_sha256": "sha_api_1",
                "jobs": [
                    {
                        "account_id": "acc_dy_main",
                        "platform": "douyin",
                        "payload": {"tags": ["ai"], "title": "Hello"},
                    }
                ],
            },
        )
        assert dup_resp.status_code == 409
        assert dup_resp.json()["existing_job_id"] == job_id

        # Simulate unknown state via service, ensure retry is 409, resolve to failed, then retry-failed works
        svc = app.state.service
        svc.transition_job(job_id, JobStatus.RUNNING)
        svc.mark_commit_point(job_id)
        svc.transition_job(job_id, JobStatus.UNKNOWN, error_detail="lost receipt")

        assert client.post(f"/api/v1/jobs/{job_id}/retry", headers=headers).status_code == 409
        rf_skip = client.post(f"/api/v1/batches/{batch_id}/retry-failed", headers=headers)
        assert rf_skip.status_code == 200
        assert rf_skip.json()["retried_job_ids"] == []
        assert rf_skip.json()["skipped"][0]["status"] == "unknown"

        res = client.post(
            f"/api/v1/jobs/{job_id}/resolve-unknown",
            headers=headers,
            json={
                "resolution": "failed",
                "error_code": ErrorCode.NETWORK.value,
                "note": "Checked platform dashboard, not published",
            },
        )
        assert res.status_code == 200
        assert res.json()["status"] == "failed"

        rf_ok = client.post(f"/api/v1/batches/{batch_id}/retry-failed", headers=headers)
        assert rf_ok.status_code == 200
        assert rf_ok.json()["retried_job_ids"] == [job_id]

        cancel = client.post(
            f"/api/v1/jobs/{job_id}/cancel",
            headers=headers,
            json={"reason": "No longer needed"},
        )
        assert cancel.status_code == 200
        assert cancel.json()["status"] == "cancelled"

        logs = client.get(f"/api/v1/jobs/{job_id}/logs", headers=headers)
        assert logs.status_code == 200
        assert len(logs.json()) >= 5
