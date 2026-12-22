from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.protocol import RunnerRequest
from sau_desktop.sau_runner import execute_request
from sau_desktop.security import generate_token


def test_multi_content_types_validation_and_idempotency(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17867)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17867)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17867") as client:
        g1 = client.post(
            "/api/v1/account-groups",
            headers=headers,
            json={"name": "MakerGain", "default_tags": ["AI"]},
        ).json()
        acc_dy = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "抖音号", "group_ids": [g1["id"]]},
        ).json()
        acc_yt = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "youtube", "display_name": "YouTube号", "group_ids": [g1["id"]]},
        ).json()
        acc_wx = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "wechat", "display_name": "公众号", "group_ids": [g1["id"]]},
        ).json()

        # Upload markdown article file via /media/intake
        md_bytes = "# 测试文章\n\n这是**Markdown**正文。".encode("utf-8")
        intake_md = client.post(
            "/api/v1/media/intake",
            headers={**headers, "X-File-Name": "test-article.md"},
            content=md_bytes,
        )
        assert intake_md.status_code == 200
        md_info = intake_md.json()
        assert md_info["kind"] == "article"
        assert "测试文章" in md_info["text_content"]

        # Preflight rejects article -> youtube
        pf_bad = client.post(
            "/api/v1/batches/validate",
            headers=headers,
            json={
                "content_type": "article",
                "title": "长文标题",
                "content_body": md_info["text_content"],
                "account_ids": [acc_yt["id"]],
                "dry_run": True,
            },
        )
        assert pf_bad.status_code == 200
        assert pf_bad.json()["ok"] is False
        assert any("暂不支持" in e for e in pf_bad.json()["accounts"][0]["errors"])

        # Creating article batch for YouTube is blocked (400)
        bad_create = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "content_type": "article",
                "title_hint": "不支持平台测试",
                "content_body": md_info["text_content"],
                "dry_run": True,
                "jobs": [{"account_id": acc_yt["id"], "payload": {"dry_run": True}}],
            },
        )
        assert bad_create.status_code == 400
        assert "暂不支持" in bad_create.json()["detail"]

        # Creating article batch for WeChat succeeds with auto-generated fingerprint
        art_batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "content_type": "article",
                "title_hint": "深度复盘",
                "content_body": md_info["text_content"],
                "article_theme": "grace",
                "group_ids": [g1["id"]],
                "dry_run": False,
                "jobs": [{"account_id": acc_wx["id"], "payload": {"title": "深度复盘", "dry_run": False}}],
            },
        )
        assert art_batch.status_code == 201
        art_data = art_batch.json()
        assert art_data["content_type"] == "article"
        assert art_data["article_theme"] == "grace"
        assert art_data["group_ids"] == [g1["id"]]
        assert len(art_data["video_sha256"]) == 64

        # Duplicate article blocked by idempotency (409)
        art_dup = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "content_type": "article",
                "title_hint": "深度复盘",
                "content_body": md_info["text_content"],
                "article_theme": "grace",
                "dry_run": False,
                "jobs": [{"account_id": acc_wx["id"], "payload": {"title": "深度复盘", "dry_run": False}}],
            },
        )
        assert art_dup.status_code == 409

        # Creating image_note batch succeeds
        img_file = tmp_path / "p1.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        note_batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "content_type": "image_note",
                "title_hint": "图文心得",
                "media_paths": [str(img_file)],
                "content_body": "配图文案",
                "group_ids": [g1["id"]],
                "dry_run": False,
                "jobs": [{"account_id": acc_dy["id"], "payload": {"title": "图文心得", "dry_run": False}}],
            },
        )
        assert note_batch.status_code == 201
        note_data = note_batch.json()
        assert note_data["content_type"] == "image_note"
        assert note_data["media_paths"] == [str(img_file)]

        # Analytics overview aggregates works, jobs, trend, and calendar by group
        ov = client.get("/api/v1/analytics/overview?days=14", headers=headers)
        assert ov.status_code == 200
        data = ov.json()
        assert data["kpi"]["total_works"] == 2
        assert data["kpi"]["total_jobs"] == 2
        assert len(data["trend"]) == 14
        today_str = data["today"]
        today_cell = next(d for d in data["calendar"]["days"] if d["date"] == today_str)
        assert today_cell["total_works"] == 2
        assert today_cell["by_content_type"]["article"] == 1
        assert today_cell["by_content_type"]["image_note"] == 1
        assert today_cell["by_group"][0]["group_name"] == "MakerGain"
        assert today_cell["by_group"][0]["works"] == 2

        # Filter by content_type=article
        ov_art = client.get("/api/v1/analytics/overview?content_type=article", headers=headers).json()
        assert ov_art["kpi"]["total_works"] == 1

        # Filter by unknown group returns 0
        ov_empty = client.get("/api/v1/analytics/overview?group_id=grp_nope", headers=headers).json()
        assert ov_empty["kpi"]["total_works"] == 0


def test_dry_run_runner_note_and_article(tmp_path: Path, capsys) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    img = tmp_path / "shot.jpg"
    img.write_bytes(b"img")

    rc_note = execute_request(
        RunnerRequest(
            action="publish_note",
            content_type="image_note",
            platform="douyin",
            profile_dir=str(profile),
            media_paths=[str(img)],
            title="图文演练",
            dry_run=True,
        )
    )
    assert rc_note == 0
    out_note = capsys.readouterr().out
    assert "图文模拟投稿成功" in out_note

    rc_art = execute_request(
        RunnerRequest(
            action="publish_article",
            content_type="article",
            platform="wechat",
            profile_dir=str(profile),
            content_body="# 标题\n\n正文",
            article_theme="modern",
            title="文章演练",
            dry_run=True,
        )
    )
    assert rc_art == 0
    out_art = capsys.readouterr().out
    assert "文章模拟投稿成功" in out_art


def test_analytics_respects_scheduled_date(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau2", port=17868)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17868)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17868") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "bilibili", "display_name": "B站主号"},
        ).json()
        target_dt = (datetime.now(timezone(timedelta(hours=8))) + timedelta(days=2)).replace(
            hour=18, minute=0, second=0, microsecond=0
        )
        b = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "content_type": "video",
                "title_hint": "定时稿件",
                "video_path": "/tmp/v.mp4",
                "video_sha256": "abc123",
                "scheduled_at": target_dt.astimezone(timezone.utc).isoformat(),
                "dry_run": False,
                "jobs": [{"account_id": acc["id"], "payload": {"dry_run": False}}],
            },
        )
        assert b.status_code == 201
        target_month = target_dt.strftime("%Y-%m")
        target_date = target_dt.date().isoformat()
        ov = client.get(
            f"/api/v1/analytics/overview?month={target_month}",
            headers=headers,
        ).json()
        cell = next(d for d in ov["calendar"]["days"] if d["date"] == target_date)
        assert cell["total_works"] == 1
        assert cell["items"][0]["title_hint"] == "定时稿件"
