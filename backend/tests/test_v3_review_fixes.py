"""Regression tests covering V3 external product & code review fixes (P0/P1)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sadou.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sadou.app import create_app
from sadou.cli import main as cli_main
from sadou.config import Settings
from sadou.db import Database
from sadou.events import EventBus
from sadou.mcp_server import _dispatch_tool
from sadou.policies import (
    PLATFORM_POLICIES,
    resolve_cover_bundle_for_platform,
    validate_publish_payload,
)
from sadou.protocol import RunnerEvent, RunnerRequest
from sadou.scheduler import JobScheduler
from sadou.security import generate_token
from sadou.service import ControlPlaneService
from sadou.state_machine import JobStatus
from sadou.upstream_bridge import build_upstream_command


class _RecordingAdapter(EngineAdapter):
    name = "recording_v3"
    supported_platforms = frozenset(
        {"douyin", "tencent", "bilibili", "kuaishou", "youtube", "dayu", "zhihu", "wechat", "xueqiu", "facebook-page"}
    )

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


def _make_req(
    *,
    platform: str,
    profile_dir: Path,
    video: Path | None = None,
    content_type: str = "video",
    save_draft: bool = False,
    cover_path: str | None = None,
    cover_landscape_path: str | None = None,
    cover_portrait_path: str | None = None,
    channel_name: str | None = None,
    paid_promotion: bool = False,
    ai_declaration: bool = False,
    media_paths: list[str] | None = None,
    content_body: str = "",
) -> RunnerRequest:
    return RunnerRequest(
        job_id="job_test",
        batch_id="batch_test",
        account_id="acc_test",
        platform=platform,
        profile_dir=str(profile_dir),
        content_type=content_type,
        video_path=str(video) if video else "",
        media_paths=media_paths or [],
        content_body=content_body,
        title="测试标题",
        description="测试描述",
        tags=["测试"],
        save_draft=save_draft,
        cover_path=cover_path,
        cover_landscape_path=cover_landscape_path,
        cover_portrait_path=cover_portrait_path,
        channel_name=channel_name,
        paid_promotion=paid_promotion,
        ai_declaration=ai_declaration,
        dry_run=False,
    )


def _build_env(tmp_path: Path, port: int = 17910) -> tuple[Settings, Database, ControlPlaneService, EventBus]:
    settings = Settings(home_dir=tmp_path / "sau", port=port)
    settings.home_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.db_path)
    db.init_schema()
    bus = EventBus()
    svc = ControlPlaneService(db, settings.profiles_dir)
    return settings, db, svc, bus


def test_p0_1_draft_blocked_for_unsupported_platforms_across_all_layers(tmp_path: Path) -> None:
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")
    img = tmp_path / "pic.png"
    img.write_bytes(b"png")
    profile_dir = tmp_path / "prof"
    profile_dir.mkdir()

    settings, db, svc, bus = _build_env(tmp_path)
    try:
        # 1. Policy validation blocks unsupported draft even in dry_run
        for plat in ("douyin", "bilibili", "kuaishou", "youtube"):
            res = validate_publish_payload(
                plat,
                content_type="video",
                video_path=str(video),
                title="草稿测试",
                save_draft=True,
                dry_run=True,
            )
            assert any("草稿" in e for e in res["errors"]), f"Expected draft error for {plat}, got {res}"

            # 2. Upstream command builder hard-blocks unsupported draft
            req = _make_req(platform=plat, profile_dir=profile_dir, video=video, save_draft=True)
            with pytest.raises(ValueError, match="草稿"):
                build_upstream_command(req, work_dir=tmp_path, sau_bin=["sau"])

        # image_note draft blocked on douyin
        note_res = validate_publish_payload(
            "douyin",
            content_type="image_note",
            media_paths=[str(img)],
            title="图文草稿测试",
            save_draft=True,
            dry_run=False,
        )
        assert any("草稿" in e for e in note_res["errors"])

        # Supported draft combinations pass validation (wechat prepare-only does not save remote draft)
        for plat, ct in (
            ("tencent", "video"),
            ("dayu", "video"),
            ("dayu", "article"),
            ("zhihu", "video"),
            ("zhihu", "article"),
            ("xueqiu", "article"),
        ):
            kwargs: dict[str, Any] = {
                "content_type": ct,
                "title": "支持的草稿",
                "save_draft": True,
                "dry_run": False,
            }
            if ct == "video":
                kwargs["video_path"] = str(video)
            else:
                kwargs["content_body"] = "# 标题\n\n正文内容"
            ok_res = validate_publish_payload(plat, **kwargs)
            assert not any("草稿" in e for e in ok_res["errors"]), f"Unexpected draft error for {plat}/{ct}: {ok_res}"

        # 3. Preflight & create_batch_with_jobs block unsupported live draft
        acc_dy = svc.create_account(platform="douyin", display_name="抖音测试")
        pf = svc.validate_batch_preflight(
            content_type="video",
            video_path=str(video),
            title="抖音草稿",
            save_draft=True,
            dry_run=False,
            account_ids=[acc_dy["id"]],
        )
        assert pf["ok"] is False
        assert any("草稿" in e for e in pf["accounts"][0]["errors"])

        with pytest.raises(ValueError, match="草稿"):
            svc.create_batch_with_jobs(
                title_hint="抖音草稿",
                video_path=str(video),
                video_sha256="sha_p0_1_block",
                jobs_spec=[
                    {
                        "account_id": acc_dy["id"],
                        "payload": {
                            "title": "抖音草稿",
                            "save_draft": True,
                            "dry_run": False,
                        },
                    }
                ],
            )

        # 4. Scheduler defense-in-depth fails an already-queued unsupported live draft without invoking adapter
        batch = svc.create_batch_with_jobs(
            title_hint="正常入队后篡改",
            video_path=str(video),
            video_sha256="sha_p0_1_tamper",
            jobs_spec=[
                {
                    "account_id": acc_dy["id"],
                    "payload": {
                        "title": "篡改草稿测试",
                        "save_draft": False,
                        "dry_run": False,
                    },
                }
            ],
        )
        jid = batch["jobs"][0]["id"]
        with db.transaction() as conn:
            row = conn.execute("SELECT payload_json FROM publish_jobs WHERE id = ?", (jid,)).fetchone()
            tampered_payload = json.loads(row["payload_json"] or "{}")
            tampered_payload["save_draft"] = True
            conn.execute(
                "UPDATE publish_jobs SET payload_json = ? WHERE id = ?",
                (json.dumps(tampered_payload, sort_keys=True, ensure_ascii=False), jid),
            )
        adapter = _RecordingAdapter()
        scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=bus)

        async def _run_once() -> None:
            job_row = svc.get_job(jid)
            batch_row = svc.get_batch(batch["id"])
            await scheduler._execute_job(job_row, batch_row, asyncio.Event())

        asyncio.run(_run_once())
        assert adapter.requests == []
        failed_job = svc.get_job(jid)
        assert failed_job["status"] == JobStatus.FAILED.value
        assert "草稿" in (failed_job["error_detail"] or "")
    finally:
        db.close()


def test_p0_2_explicit_cover_precedence_and_honest_ai_and_channel_gates(tmp_path: Path) -> None:
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")
    c43 = tmp_path / "generic_4_3.png"
    c34 = tmp_path / "generic_3_4.png"
    c169 = tmp_path / "generic_16_9.png"
    custom = tmp_path / "account_custom.png"
    for f in (c43, c34, c169, custom):
        f.write_bytes(b"img")

    cover_map = {"4:3": str(c43), "3:4": str(c34), "16:9": str(c169)}
    profile_dir = tmp_path / "prof"
    profile_dir.mkdir()

    settings, db, svc, bus = _build_env(tmp_path, port=17911)
    try:
        # 1. Cover precedence across resolve_cover_bundle_for_platform & build_upstream_command
        for plat in ("douyin", "bilibili", "tencent", "kuaishou", "youtube"):
            bundle = resolve_cover_bundle_for_platform(plat, cover_map, explicit_cover_path=str(custom))
            assert bundle["source"] == "account_override"
            assert bundle["path"] == str(custom)
            assert bundle["landscape_path"] is None
            assert bundle["portrait_path"] is None
            assert [item["path"] for item in bundle["effective_files"]] == [str(custom)]

            req = _make_req(
                platform=plat,
                profile_dir=profile_dir,
                video=video,
                cover_path=bundle["path"],
                cover_landscape_path=bundle["landscape_path"],
                cover_portrait_path=bundle["portrait_path"],
            )
            cmd, _env = build_upstream_command(req, work_dir=tmp_path, sau_bin=["sau"])
            assert str(custom) in cmd
            assert str(c43) not in cmd
            assert str(c34) not in cmd
            assert str(c169) not in cmd

        # Preflight and scheduler pass the exact same explicit cover override
        acc_dy = svc.create_account(platform="douyin", display_name="抖音封面号")
        acc_bili = svc.create_account(platform="bilibili", display_name="B站封面号")
        pf = svc.validate_batch_preflight(
            content_type="video",
            video_path=str(video),
            title="封面一致性",
            cover_map=cover_map,
            per_account_overrides={acc_dy["id"]: {"cover_path": str(custom)}},
            dry_run=True,
            account_ids=[acc_dy["id"], acc_bili["id"]],
        )
        dy_pf = next(a for a in pf["accounts"] if a["account_id"] == acc_dy["id"])
        assert dy_pf["resolved_cover"]["source"] == "account_override"
        assert [item["path"] for item in dy_pf["resolved_cover"]["effective_files"]] == [str(custom)]

        # Scheduler execution matches preflight
        batch = svc.create_batch_with_jobs(
            title_hint="封面调度一致性",
            video_path=str(video),
            video_sha256="sha_p0_2_cover",
            cover_map=cover_map,
            jobs_spec=[
                {
                    "account_id": acc_dy["id"],
                    "payload": {
                        "title": "封面调度一致性",
                        "cover_path": str(custom),
                        "dry_run": False,
                    },
                }
            ],
        )
        cover_jid = batch["jobs"][0]["id"]
        adapter = _RecordingAdapter()
        scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=bus)

        asyncio.run(
            scheduler._execute_job(
                svc.get_job(cover_jid),
                svc.get_batch(batch["id"]),
                asyncio.Event(),
            )
        )
        assert len(adapter.requests) == 1
        sent = adapter.requests[0]
        assert sent.cover_path == str(custom)
        assert sent.cover_landscape_path is None
        assert sent.cover_portrait_path is None

        # 2. AI declaration honesty & live blocking
        pf_ai_dry = svc.validate_batch_preflight(
            content_type="video",
            video_path=str(video),
            title="AI声明检测",
            ai_declaration=True,
            dry_run=True,
            account_ids=[acc_dy["id"], acc_bili["id"]],
        )
        dy_ai = next(a for a in pf_ai_dry["accounts"] if a["account_id"] == acc_dy["id"])
        bili_ai = next(a for a in pf_ai_dry["accounts"] if a["account_id"] == acc_bili["id"])
        assert dy_ai["ai_declaration_status"] == "auto"
        assert bili_ai["ai_declaration_status"] == "unsupported"
        assert any("AI" in w for w in bili_ai["warnings"])

        pf_ai_live = svc.validate_batch_preflight(
            content_type="video",
            video_path=str(video),
            title="AI声明实投拦截",
            ai_declaration=True,
            dry_run=False,
            account_ids=[acc_bili["id"]],
        )
        assert pf_ai_live["ok"] is False
        assert any("AI" in e for e in pf_ai_live["accounts"][0]["errors"])

        with pytest.raises(ValueError, match="AI"):
            svc.create_batch_with_jobs(
                title_hint="AI声明实投拦截",
                video_path=str(video),
                video_sha256="sha_p0_2_ai",
                ai_declaration=True,
                jobs_spec=[
                    {
                        "account_id": acc_bili["id"],
                        "payload": {"title": "拦截", "dry_run": False},
                    }
                ],
            )

        # 3. YouTube channel_name / paid_promotion blocked; facebook-page passes --page
        yt_ch = _make_req(platform="youtube", profile_dir=profile_dir, video=video, channel_name="MyBrand")
        with pytest.raises(ValueError, match="频道"):
            build_upstream_command(yt_ch, work_dir=tmp_path, sau_bin=["sau"])

        yt_paid = _make_req(platform="youtube", profile_dir=profile_dir, video=video, paid_promotion=True)
        with pytest.raises(ValueError, match="付费推广"):
            build_upstream_command(yt_paid, work_dir=tmp_path, sau_bin=["sau"])

        fb_req = _make_req(platform="facebook-page", profile_dir=profile_dir, video=video, channel_name="MyPage")
        fb_cmd, _fb_env = build_upstream_command(fb_req, work_dir=tmp_path, sau_bin=["sau"])
        assert "--page" in fb_cmd
        assert "MyPage" in fb_cmd
    finally:
        db.close()


def test_p0_3_cli_plan_and_mcp_plan_do_not_create_jobs(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")

    settings = Settings(home_dir=tmp_path / "sau", port=17912)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17912)

    with TestClient(app, base_url="http://127.0.0.1:17912") as client:
        headers = {"Authorization": f"Bearer {token}"}
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "计划测试号"},
        ).json()

        class _FakeDaemonClient:
            def __init__(self, *_a: Any, **_kw: Any) -> None:
                pass

            def list_groups(self) -> list[dict[str, Any]]:
                return client.get("/api/v1/groups", headers=headers).json()

            def list_accounts(self) -> list[dict[str, Any]]:
                return client.get("/api/v1/accounts", headers=headers).json()

            def validate_batch(self, body: dict[str, Any]) -> dict[str, Any]:
                res = client.post("/api/v1/batches/validate", headers=headers, json=body)
                assert res.status_code == 200, res.text
                return res.json()

        monkeypatch.setattr("sadou.cli.DaemonClient", _FakeDaemonClient)
        cli_main(
            [
                "plan",
                "--video",
                str(video),
                "--account",
                acc["id"],
                "--title",
                "CLI计划测试",
                "--dry-run",
            ]
        )
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is True
        assert out["accounts"][0]["account_id"] == acc["id"]

        mcp_res = _dispatch_tool(
            _FakeDaemonClient(),
            "sau_plan_publish",
            {
                "video_path": str(video),
                "account_ids": [acc["id"]],
                "title": "MCP计划测试",
                "save_draft": True,
                "dry_run": True,
            },
        )
        assert mcp_res["ok"] is False
        assert any("草稿" in e for e in mcp_res["accounts"][0]["errors"])

        batches = client.get("/api/v1/batches", headers=headers).json()
        assert batches == []


def test_p1_account_session_proxy_storage_cleanup_manual_draft_and_policies_api(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17913)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17913)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17913") as client:
        # 1. Policies API returns capability fields for all 21 platforms
        pol_res = client.get("/api/v1/system/policies", headers=headers)
        assert pol_res.status_code == 200
        pol_map = pol_res.json()
        assert len(pol_map) == len(PLATFORM_POLICIES) == 23
        for key, item in pol_map.items():
            for field in (
                "draft_content_types",
                "ai_declaration_content_types",
                "ai_declaration_support",
                "supports_channel_name",
                "supports_paid_promotion",
                "supports_publish_draft",
                "engine_supported",
            ):
                assert field in item, f"Missing {field} in policy {key}"

        for key in (
            "douyin",
            "tencent",
            "kuaishou",
            "baijiahao",
            "weibo",
            "dayu",
            "zhihu",
            "alipay",
            "hupu",
            "xueqiu",
        ):
            assert pol_map[key]["ai_declaration_support"] == "supported", key
            assert pol_map[key]["ai_declaration_content_types"], key

        for key in ("bilibili", "x"):
            assert pol_map[key]["ai_declaration_support"] == "unsupported", key

        for key in ("toutiao", "youtube", "tiktok"):
            assert pol_map[key]["ai_declaration_support"] == "unknown", key
            assert pol_map[key]["ai_declaration_content_types"] == [], key

        # 2. clear_proxy=True removes account proxy
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={
                "platform": "tencent",
                "display_name": "视频号P1",
                "proxy_url": "http://127.0.0.1:7890",
            },
        ).json()
        assert acc["has_proxy"] is True

        upd = client.patch(
            f"/api/v1/accounts/{acc['id']}",
            headers=headers,
            json={"clear_proxy": True},
        )
        assert upd.status_code == 200
        assert upd.json()["has_proxy"] is False
        assert upd.json()["proxy_url_masked"] is None

        # 3. clear-session removes login state files and resets health_status
        profile_dir = Path(acc["profile_dir"])
        profile_dir.mkdir(parents=True, exist_ok=True)
        (profile_dir / "storage_state.json").write_text("{}", encoding="utf-8")
        (profile_dir / "biliup_cookies.json").write_text("{}", encoding="utf-8")
        clr = client.post(f"/api/v1/accounts/{acc['id']}/clear-session", headers=headers)
        assert clr.status_code == 200
        clr_body = clr.json()
        assert clr_body["account"]["health_status"] == "unknown"
        assert not (profile_dir / "storage_state.json").exists()
        assert not (profile_dir / "biliup_cookies.json").exists()
        assert len(clr_body["removed_files"]) == 2

        # 4. Storage summary + clean-media deletes ONLY orphan files inside media_dir
        settings.media_dir.mkdir(parents=True, exist_ok=True)
        thumbs_dir = settings.media_dir / ".thumbs"
        thumbs_dir.mkdir(parents=True, exist_ok=True)
        orphan_file = settings.media_dir / "orphan_copy.mp4"
        orphan_file.write_bytes(b"1234567890")
        orphan_thumb = thumbs_dir / "old_thumb.jpg"
        orphan_thumb.write_bytes(b"thumb")
        draft_file = settings.media_dir / "draft_keep.mp4"
        draft_file.write_bytes(b"keepme")
        external_file = tmp_path / "user_original.mp4"
        external_file.write_bytes(b"do_not_touch")

        # Keep draft_file referenced by a local draft
        drafts_res = client.post(
            "/api/v1/drafts",
            headers=headers,
            json={
                "title": "保留媒体草稿",
                "content_type": "video",
                "data": {"videoPath": str(draft_file), "originalPath": str(external_file)},
            },
        )
        assert drafts_res.status_code in (200, 201)

        # Keep active_file referenced by a queued job
        active_file = settings.media_dir / "active_keep.mp4"
        active_file.write_bytes(b"active")
        svc: ControlPlaneService = app.state.service
        batch = svc.create_batch_with_jobs(
            title_hint="视频号草稿手动发布",
            video_path=str(active_file),
            video_sha256="sha_p1_active",
            jobs_spec=[
                {
                    "account_id": acc["id"],
                    "payload": {
                        "title": "视频号草稿手动发布",
                        "save_draft": True,
                        "dry_run": False,
                    },
                }
            ],
        )
        jid = batch["jobs"][0]["id"]

        st_before = client.get("/api/v1/system/storage", headers=headers)
        assert st_before.status_code == 200
        st_json = st_before.json()
        assert st_json["orphan_media_count"] >= 1
        assert st_json["orphan_media_bytes"] >= len(b"1234567890")
        assert st_json["thumbs_size_bytes"] >= len(b"thumb")

        clean_res = client.post("/api/v1/system/storage/clean-media", headers=headers)
        assert clean_res.status_code == 200
        clean_json = clean_res.json()
        assert clean_json["deleted_files"] == 1
        assert clean_json["deleted_thumbs"] == 1
        assert not orphan_file.exists()
        assert not orphan_thumb.exists()
        assert draft_file.exists()
        assert active_file.exists()
        assert external_file.exists()

        # 5. mark-draft-published transitions a saved draft job (status='success', save_draft=True) to published
        db: Database = app.state.db
        now_iso = datetime.now(timezone.utc).isoformat()
        with db.transaction() as conn:
            conn.execute(
                "UPDATE publish_jobs SET status = ?, updated_at = ? WHERE id = ?",
                (JobStatus.SUCCESS.value, now_iso, jid),
            )
        mark_res = client.post(
            f"/api/v1/jobs/{jid}/mark-draft-published",
            headers=headers,
            json={
                "work_url": "https://channels.weixin.qq.com/post/123",
                "work_id": "wx_123",
                "note": "已在后台手动点击发布",
            },
        )
        assert mark_res.status_code == 200, mark_res.text
        marked_job = mark_res.json()
        assert marked_job["status"] == JobStatus.SUCCESS.value
        assert marked_job["payload"]["draft_published"] is True
        assert marked_job["payload"]["save_draft"] is False
        assert marked_job["work_url"] == "https://channels.weixin.qq.com/post/123"
        assert marked_job["work_id"] == "wx_123"
