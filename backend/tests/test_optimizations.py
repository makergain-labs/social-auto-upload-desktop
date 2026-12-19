from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.logging_store import export_logs_zip, prune_old_logs
from sau_desktop.policies import mask_proxy_url, normalize_proxy_url, validate_publish_payload
from sau_desktop.security import generate_token


def test_seven_day_log_retention_and_sanitized_zip_export(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17865)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "Main", "account_id": "acc_log"},
        ).json()
        batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "Log Test",
                "video_path": "/tmp/v.mp4",
                "video_sha256": "sha_log",
                "jobs": [{"account_id": acc["id"], "payload": {"title": "T"}}],
            },
        ).json()
        job_id = batch["jobs"][0]["id"]

        now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
        old_ts = (now - timedelta(days=10)).isoformat()
        new_ts = (now - timedelta(days=1)).isoformat()

        with app.state.db.transaction() as conn:
            conn.execute(
                "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, 'info', ?)",
                (job_id, old_ts, "old log entry should be pruned"),
            )
            conn.execute(
                "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, 'error', ?)",
                (job_id, new_ts, f"recent Bearer topsecret999 http://user:pass@127.0.0.1:7890 {Path.home()}/x"),
            )

        old_file = settings.logs_dir / "daemon-2026-12-01.log"
        new_file = settings.logs_dir / "daemon-2026-12-19.log"
        old_file.write_text("old daemon log\n", encoding="utf-8")
        new_file.write_text("fresh cookie=mycookieval\n", encoding="utf-8")

        res = prune_old_logs(settings.logs_dir, app.state.db, retention_days=7, now=now)
        assert res["deleted_log_files"] == 1
        assert res["deleted_job_log_rows"] == 1
        assert not old_file.exists()
        assert new_file.exists()
        # Publish job ledger record itself is NEVER pruned.
        assert client.get(f"/api/v1/jobs/{job_id}", headers=headers).status_code == 200

        # Export sanitized zip via API
        zip_bytes = export_logs_zip(settings.logs_dir, app.state.db, retention_days=7, now=now)
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = set(zf.namelist())
            assert {"summary.json", "job_logs.json", "file_logs/daemon-2026-12-19.log"}.issubset(names)
            job_logs_txt = zf.read("job_logs.json").decode("utf-8")
            file_log_txt = zf.read("file_logs/daemon-2026-12-19.log").decode("utf-8")
            assert "topsecret999" not in job_logs_txt
            assert ":pass@" not in job_logs_txt
            assert str(Path.home()) not in job_logs_txt
            assert "mycookieval" not in file_log_txt
            assert "<REDACTED>" in job_logs_txt
            assert "<USER_HOME>" in job_logs_txt

        # Verify storage summary endpoint
        storage = client.get("/api/v1/system/storage", headers=headers)
        assert storage.status_code == 200
        s = storage.json()
        assert s["log_retention_days"] == 7
        assert s["db_path"] == str(settings.db_path)
        assert s["logs_dir"] == str(settings.logs_dir)
        assert s["profiles_dir"] == str(settings.profiles_dir)

        export_resp = client.get("/api/v1/logs/export", headers=headers)
        assert export_resp.status_code == 200
        assert export_resp.headers["content-type"] == "application/zip"


def test_platform_policy_preflight_validation_and_proxy_masking(tmp_path: Path) -> None:
    now = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
    # Douyin title > 30 chars blocked
    dy = validate_publish_payload("douyin", title="字" * 35, tags=["1", "2", "3", "4", "5", "6"], now=now)
    assert any("标题过长" in e for e in dy["errors"])
    assert any("标签数量" in e for e in dy["errors"])

    # YouTube bare URL warning + Bilibili 5-min step check
    yt = validate_publish_payload("youtube", title="Demo", description="See https://example.com", now=now)
    assert any("外链" in w for w in yt["warnings"])
    bili = validate_publish_payload(
        "bilibili",
        title="Demo",
        scheduled_at="2026-12-20T02:03:00+00:00",
        now=now,
    )
    assert any("5 的倍数" in e for e in bili["errors"])

    # Xiaohongshu high risk warning
    xhs = validate_publish_payload("xiaohongshu", title="标题", now=now)
    assert any("高风控" in w for w in xhs["warnings"])

    # Proxy validation and masking
    assert normalize_proxy_url("http://user:s3cr3t@127.0.0.1:7890/") == "http://user:s3cr3t@127.0.0.1:7890"
    assert mask_proxy_url("http://user:s3cr3t@127.0.0.1:7890") == "http://user:***@127.0.0.1:7890"

    settings = Settings(home_dir=tmp_path / "sau", port=17865)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17865)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        grp = client.post(
            "/api/v1/account-groups",
            headers=headers,
            json={"name": "CaiJing", "default_tags": ["财经"], "excluded_platforms": ["xiaohongshu"]},
        ).json()
        assert grp["excluded_platforms"] == ["xiaohongshu"]

        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={
                "platform": "douyin",
                "display_name": "Proxy DY",
                "group_id": grp["id"],
                "proxy_url": "http://u:superpass@127.0.0.1:7890",
                "notes": "主号测试",
            },
        ).json()
        assert acc["has_proxy"] is True
        assert acc["proxy_url_masked"] == "http://u:***@127.0.0.1:7890"
        assert "superpass" not in json.dumps(acc)

        # Preflight API
        pf = client.post(
            "/api/v1/batches/validate",
            headers=headers,
            json={"title": "字" * 40, "account_ids": [acc["id"]]},
        ).json()
        assert pf["ok"] is False

        # Notification settings persistence
        saved = client.put(
            "/api/v1/notifications/settings",
            headers=headers,
            json={
                "desktop_enabled": True,
                "webhook_url": "https://example.com/hook",
                "webhook_kind": "feishu",
                "notify_on_complete": True,
                "notify_on_waiting_human": True,
                "notify_on_unknown": True,
            },
        ).json()
        assert saved["webhook_kind"] == "feishu"
        assert client.get("/api/v1/notifications/settings", headers=headers).json()["webhook_url"] == "https://example.com/hook"
