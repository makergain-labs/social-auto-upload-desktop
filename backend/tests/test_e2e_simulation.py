"""In-process full-flow E2E simulation test guard (runs without loopback sockets)."""

from __future__ import annotations

import io
import json
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from sadou.app import create_app
from sadou.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
SIM_RUNNER = REPO_ROOT / "scripts" / "sim_runner.py"
SCRIPTS_DIR = REPO_ROOT / "scripts"
BEIJING = timezone(timedelta(hours=8))


def _wait_batch(
    client: TestClient,
    headers: dict[str, str],
    batch_id: str,
    target_statuses: set[str],
    timeout: float = 15.0,
) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/batches/{batch_id}", headers=headers)
        assert r.status_code == 200, r.text
        last = r.json()
        if all(j["status"] in target_statuses for j in last["jobs"]):
            return last
        time.sleep(0.05)
    raise AssertionError(
        f"Batch {batch_id} did not reach {target_statuses}: "
        f"{[(j['platform'], j['status']) for j in last.get('jobs', [])]}"
    )


def test_full_flow_simulation_in_process(tmp_path: Path) -> None:
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    from simulate_e2e import generate_fixtures

    fixtures = generate_fixtures(tmp_path / "fixtures")
    home_dir = tmp_path / "home"
    rules_path = tmp_path / "rules.json"
    state_path = tmp_path / "state.json"

    rules_path.write_text(
        json.dumps(
            {
                "rules": [
                    {
                        "platform": "tencent",
                        "title_contains": "PARTIAL_RETRY",
                        "mode": "fail_once",
                        "key": "tencent_partial",
                    },
                    {
                        "platform": "toutiao",
                        "title_contains": "CRASH_UNKNOWN",
                        "mode": "crash_after_commit",
                        "key": "toutiao_crash",
                    },
                    {
                        "platform": "youtube",
                        "title_contains": "WAIT_HUMAN",
                        "mode": "waiting_human",
                        "hold_seconds": 30,
                        "key": "yt_wait",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    token = "sim_inproc_token"
    headers = {"Authorization": f"Bearer {token}"}
    runner_cmd = [
        sys.executable,
        str(SIM_RUNNER),
        "--rules",
        str(rules_path),
        "--state",
        str(state_path),
    ]
    settings = Settings(home_dir=home_dir, port=17865)
    app = create_app(
        settings,
        token=token,
        enable_scheduler=True,
        runner_command=runner_cmd,
        max_transient_retries=0,
    )

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        # 1. Health & security baseline
        r = client.get("/health", headers=headers)
        assert r.status_code == 200
        assert r.json()["db_journal_mode"] == "wal"
        assert client.get("/health").status_code == 401
        assert client.get("/health", headers={**headers, "Origin": "https://evil.example"}).status_code == 403
        assert len(client.get("/api/v1/system/manifest", headers=headers).json()["platforms"]) == 23
        assert client.get("/api/v1/system/policies", headers=headers).json()["xiaohongshu"]["auto_publish_enabled"] is False

        # 2. Groups, accounts, M2M & proxy masking
        g1 = client.post(
            "/api/v1/account-groups",
            headers=headers,
            json={"name": "主号组", "default_tags": ["AI"]},
        ).json()
        accounts: dict[str, dict] = {}
        for p in ("douyin", "bilibili", "tencent", "toutiao", "wechat", "zhihu", "youtube", "xiaohongshu"):
            res = client.post(
                "/api/v1/accounts",
                headers=headers,
                json={"platform": p, "display_name": f"Sim {p}", "group_ids": [g1["id"]]},
            )
            assert res.status_code == 201, res.text
            accounts[p] = res.json()

        patched = client.patch(
            f"/api/v1/accounts/{accounts['douyin']['id']}",
            headers=headers,
            json={"proxy_url": "http://u:my_secret_pw@127.0.0.1:7890"},
        ).json()
        assert patched["has_proxy"] is True
        assert "my_secret_pw" not in json.dumps(patched)

        # 3. Media intake, cover extract & spreadsheet parsing (CSV + XLSX)
        r_intake = client.post(
            "/api/v1/media/intake",
            headers={**headers, "x-file-name": "demo.mp4", "Content-Type": "application/octet-stream"},
            content=fixtures["video"].read_bytes(),
        )
        assert r_intake.status_code == 200, r_intake.text
        video_path = r_intake.json()["path"]
        video_sha256 = r_intake.json()["sha256"]

        import shutil

        if shutil.which("ffmpeg"):
            r_cov = client.post(
                "/api/v1/media/extract-covers",
                headers=headers,
                json={"video_path": video_path, "at": 0.2, "ratios": ["16:9", "4:3", "3:4"]},
            )
            assert r_cov.status_code == 200, r_cov.text
            assert set(r_cov.json()["covers"].keys()) == {"16:9", "4:3", "3:4"}

        for key in ("csv", "xlsx"):
            r_sp = client.post(
                "/api/v1/batch/parse-spreadsheet",
                headers={**headers, "x-file-name": fixtures[key].name, "Content-Type": "application/octet-stream"},
                content=fixtures[key].read_bytes(),
            )
            assert r_sp.status_code == 200 and r_sp.json()["row_count"] == 2, r_sp.text

        # 4. Draft versioning & restore
        d = client.post(
            "/api/v1/drafts",
            headers=headers,
            json={"title": "V1", "content_type": "video", "data": {"title": "V1"}},
        ).json()
        client.put(
            f"/api/v1/drafts/{d['id']}",
            headers=headers,
            json={"title": "V2", "content_type": "video", "data": {"title": "V2"}},
        )
        client.put(
            f"/api/v1/drafts/{d['id']}",
            headers=headers,
            json={"title": "V3", "content_type": "video", "data": {"title": "V3"}},
        )
        vers = client.get(f"/api/v1/drafts/{d['id']}/versions", headers=headers).json()
        assert len(vers) >= 2
        restored = client.post(
            f"/api/v1/drafts/{d['id']}/versions/{vers[-1]['id']}/restore", headers=headers
        )
        assert restored.status_code == 200

        # 5. XHS high-risk guard + dry-run across video/image_note/article
        r_xhs = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "XHS_BLOCK",
                "content_type": "image_note",
                "media_paths": [str(fixtures["note_img"])],
                "dry_run": False,
                "jobs": [
                    {
                        "account_id": accounts["xiaohongshu"]["id"],
                        "payload": {"title": "XHS", "content_type": "image_note", "media_paths": [str(fixtures["note_img"])]},
                    }
                ],
            },
        )
        assert r_xhs.status_code in (400, 403, 409)

        b_dry = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "DRY_VIDEO",
                "content_type": "video",
                "video_path": video_path,
                "video_sha256": video_sha256,
                "dry_run": True,
                "jobs": [
                    {"account_id": accounts["douyin"]["id"], "payload": {"title": "DRY_VIDEO", "dry_run": True}},
                    {"account_id": accounts["bilibili"]["id"], "payload": {"title": "DRY_VIDEO", "dry_run": True}},
                ],
            },
        ).json()
        s_dry = _wait_batch(client, headers, b_dry["id"], {"success", "failed"})
        assert all(j["status"] == "success" and (j["work_id"] or "").startswith("dryrun_") for j in s_dry["jobs"])

        # 6. Anti-double-post: idempotency, retry-failed, unknown safety, waiting_human cancel
        idem_payload = {"title": "IDEM", "dry_run": False}
        b_ok = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "IDEM",
                "content_type": "video",
                "video_path": video_path,
                "video_sha256": video_sha256,
                "jobs": [{"account_id": accounts["douyin"]["id"], "payload": idem_payload}],
            },
        ).json()
        assert _wait_batch(client, headers, b_ok["id"], {"success", "failed", "unknown"})["jobs"][0]["status"] == "success"
        r_dup = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "IDEM",
                "content_type": "video",
                "video_path": video_path,
                "video_sha256": video_sha256,
                "jobs": [{"account_id": accounts["douyin"]["id"], "payload": idem_payload}],
            },
        )
        assert r_dup.status_code == 409

        b_part = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "PARTIAL_RETRY",
                "content_type": "video",
                "video_path": video_path,
                "video_sha256": video_sha256,
                "jobs": [
                    {"account_id": accounts["bilibili"]["id"], "payload": {"title": "PARTIAL_RETRY", "dry_run": False}},
                    {"account_id": accounts["tencent"]["id"], "payload": {"title": "PARTIAL_RETRY", "dry_run": False}},
                ],
            },
        ).json()
        s_part = _wait_batch(client, headers, b_part["id"], {"success", "failed", "unknown"})
        by_p = {j["platform"]: j for j in s_part["jobs"]}
        assert by_p["bilibili"]["status"] == "success"
        assert by_p["tencent"]["status"] == "failed"

        retried = client.post(f"/api/v1/batches/{b_part['id']}/retry-failed", headers=headers).json()
        assert retried["retried_job_ids"] == [by_p["tencent"]["id"]]
        s_part2 = _wait_batch(client, headers, b_part["id"], {"success", "failed", "unknown"})
        assert all(j["status"] == "success" for j in s_part2["jobs"])

        b_unk = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "CRASH_UNKNOWN",
                "content_type": "video",
                "video_path": video_path,
                "video_sha256": video_sha256,
                "jobs": [{"account_id": accounts["toutiao"]["id"], "payload": {"title": "CRASH_UNKNOWN", "dry_run": False}}],
            },
        ).json()
        unk_job = _wait_batch(client, headers, b_unk["id"], {"success", "failed", "unknown"})["jobs"][0]
        assert unk_job["status"] == "unknown" and unk_job["clicked_publish"] is True
        assert client.post(f"/api/v1/batches/{b_unk['id']}/retry-failed", headers=headers).json()["retried_job_ids"] == []
        res_unk = client.post(
            f"/api/v1/jobs/{unk_job['id']}/resolve-unknown",
            headers=headers,
            json={"resolution": "success", "work_url": "https://mp.toutiao.com/sim/1", "note": "ok"},
        )
        assert res_unk.status_code == 200 and res_unk.json()["status"] == "success"

        b_wh = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "WAIT_HUMAN",
                "content_type": "video",
                "video_path": video_path,
                "video_sha256": video_sha256,
                "jobs": [{"account_id": accounts["youtube"]["id"], "payload": {"title": "WAIT_HUMAN", "dry_run": False}}],
            },
        ).json()
        wh_job = _wait_batch(client, headers, b_wh["id"], {"waiting_human"})["jobs"][0]
        cancelled = client.post(
            f"/api/v1/jobs/{wh_job['id']}/cancel", headers=headers, json={"reason": "sim"}
        )
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"

        # 7. Scheduled lifecycle
        future = (datetime.now(BEIJING) + timedelta(hours=2)).isoformat()
        b_sch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "SCH",
                "content_type": "video",
                "video_path": video_path,
                "video_sha256": video_sha256,
                "scheduled_at": future,
                "jobs": [
                    {
                        "account_id": accounts["douyin"]["id"],
                        "payload": {"title": "SCH", "scheduled_at": future, "publish_mode": "scheduled", "schedule_strategy": "local"},
                    }
                ],
            },
        ).json()
        sch_id = b_sch["jobs"][0]["id"]
        assert client.post(f"/api/v1/jobs/{sch_id}/pause", headers=headers, json={}).json()["paused"] is True
        assert client.post(f"/api/v1/jobs/{sch_id}/resume", headers=headers).json()["paused"] is False
        assert client.post(f"/api/v1/jobs/{sch_id}/cancel", headers=headers, json={}).json()["status"] == "cancelled"

        # 8. Log export redaction check
        r_zip = client.get("/api/v1/logs/export", headers=headers)
        assert r_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
            for name in zf.namelist():
                text = zf.read(name).decode("utf-8", errors="ignore")
                assert token not in text
                assert "my_secret_pw" not in text
