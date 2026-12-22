"""Tests for transparent opt-in telemetry and 21-platform live status."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from sau_desktop.adapters.base import RunnerResult
from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.db import Database
from sau_desktop.events import EventBus
from sau_desktop.protocol import RunnerEvent, RunnerRequest
from sau_desktop.scheduler import JobScheduler
from sau_desktop.service import ControlPlaneService
from sau_desktop.state_machine import ErrorCode, JobStatus
from sau_desktop.telemetry import (
    DEFAULT_TELEMETRY_ENDPOINT,
    TelemetryManager,
    build_crash_telemetry_payload,
    build_github_issue_url,
    build_publish_telemetry_payload,
    sanitize_crash_summary,
)


def _setup_service(tmp_path: Path) -> tuple[ControlPlaneService, EventBus]:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    service = ControlPlaneService(db, tmp_path / "profiles")
    return service, EventBus()


def test_default_privacy_switches(tmp_path: Path) -> None:
    service, bus = _setup_service(tmp_path)
    mgr = TelemetryManager(service=service, event_bus=bus)
    state = mgr.get_state()
    assert state["settings"]["check_platform_status"] is True
    assert state["settings"]["share_anonymous_telemetry"] is False
    assert state["effective_endpoint"] == DEFAULT_TELEMETRY_ENDPOINT
    assert "publish_event" in state["preview"]
    assert "crash_event" in state["preview"]
    service.db.close()


def test_sanitize_crash_summary_strips_secrets_and_paths() -> None:
    raw = (
        "Bearer tok_123456 at /Users/alice/Movies/secret.mp4 "
        "C:\\Users\\Bob\\clip.mp4 https://example.com/upload?session=xyz api_key=sk-999"
    )
    cleaned = sanitize_crash_summary(raw)
    assert "tok_123456" not in cleaned
    assert "/Users/alice" not in cleaned
    assert "Bob" not in cleaned
    assert "session=xyz" not in cleaned
    assert "sk-999" not in cleaned
    assert "<REDACTED>" in cleaned
    assert "<USER_HOME>" in cleaned


def test_payload_whitelists_have_no_pii_fields() -> None:
    pub = build_publish_telemetry_payload(
        platform="douyin",
        content_type="video",
        outcome="success",
        duration_ms=12345,
    )
    assert set(pub.keys()) == {
        "schema_version",
        "app_version",
        "os_arch",
        "platform",
        "content_type",
        "outcome",
        "error_code",
        "stage",
        "duration_ms",
    }

    crash = build_crash_telemetry_payload(
        source="runner",
        platform="bilibili",
        error_code="engine_bug",
        summary="Boom at /Users/secret/file.mp4",
    )
    assert set(crash.keys()) == {
        "schema_version",
        "app_version",
        "os_arch",
        "source",
        "platform",
        "error_code",
        "summary",
        "fingerprint",
    }
    assert "/Users/secret" not in crash["summary"]


def test_strict_opt_in_zero_uploads_when_disabled(tmp_path: Path) -> None:
    service, bus = _setup_service(tmp_path)
    posts: list[tuple[str, dict[str, Any]]] = []

    def fake_post(url: str, payload: dict[str, Any], _timeout: float) -> bool:
        posts.append((url, payload))
        return True

    async def run() -> None:
        mgr = TelemetryManager(service=service, event_bus=bus, http_post=fake_post)
        res1 = mgr.report_publish_outcome(
            platform="douyin",
            content_type="video",
            outcome="success",
            duration_ms=5000,
        )
        res2 = mgr.report_crash(source="runner", summary="boom", platform="douyin")
        await mgr.stop()
        assert res1 is None
        assert res2 is None
        assert posts == []

    asyncio.run(run())
    service.db.close()


def test_opt_in_uploads_and_deduplicates_crashes_and_skips_dry_run(tmp_path: Path) -> None:
    service, bus = _setup_service(tmp_path)
    service.update_telemetry_settings(share_anonymous_telemetry=True)
    posts: list[tuple[str, dict[str, Any]]] = []

    def fake_post(url: str, payload: dict[str, Any], _timeout: float) -> bool:
        posts.append((url, payload))
        return True

    async def run() -> None:
        mgr = TelemetryManager(service=service, event_bus=bus, http_post=fake_post)
        # Dry run must always be skipped even when opted in.
        assert (
            mgr.report_publish_outcome(
                platform="douyin",
                content_type="video",
                outcome="success",
                dry_run=True,
            )
            is None
        )
        # Real publish outcome accepted.
        assert (
            mgr.report_publish_outcome(
                platform="douyin",
                content_type="video",
                outcome="success",
                duration_ms=9800,
            )
            is not None
        )
        # Same crash reported twice within dedup window => uploaded once.
        assert mgr.report_crash(source="runner", platform="bilibili", summary="selector timeout") is not None
        assert mgr.report_crash(source="runner", platform="bilibili", summary="selector timeout") is None
        await mgr.stop()

    asyncio.run(run())
    assert len(posts) == 2
    assert posts[0][0].endswith("/api/v1/events/publish")
    assert posts[1][0].endswith("/api/v1/events/crash")
    settings = service.get_telemetry_settings()
    assert settings["sent_publish_count"] == 1
    assert settings["sent_crash_count"] == 1
    service.db.close()


def test_platform_status_disabled_makes_zero_requests(tmp_path: Path) -> None:
    service, bus = _setup_service(tmp_path)
    service.update_telemetry_settings(check_platform_status=False)
    gets: list[str] = []

    def fake_get(url: str, _timeout: float) -> dict[str, Any]:
        gets.append(url)
        return {"platforms": {}}

    async def run() -> None:
        mgr = TelemetryManager(service=service, event_bus=bus, http_get=fake_get)
        res = await mgr.get_platform_status(window="24h")
        assert res["enabled"] is False
        assert res["platforms"] == {}
        assert gets == []

    asyncio.run(run())
    service.db.close()


def test_platform_status_caches_and_handles_offline(tmp_path: Path) -> None:
    service, bus = _setup_service(tmp_path)
    gets: list[str] = []

    def fake_get(url: str, _timeout: float) -> dict[str, Any]:
        gets.append(url)
        if len(gets) >= 2:
            raise OSError("network down")
        return {
            "summary": {"operational": 1, "degraded": 0, "outage": 0, "no_data": 20, "high_risk": 0, "total_samples": 10},
            "platforms": {"douyin": {"platform": "douyin", "status": "operational", "health_rate": 1.0, "effective_samples": 10}},
            "versions": [],
            "recent_crashes": [],
        }

    async def run() -> None:
        mgr = TelemetryManager(service=service, event_bus=bus, http_get=fake_get)
        first = await mgr.get_platform_status(window="24h")
        assert first["enabled"] is True
        assert first["cached"] is False
        assert first["platforms"]["douyin"]["status"] == "operational"

        # Second call within TTL hits cache.
        second = await mgr.get_platform_status(window="24h")
        assert second["cached"] is True
        assert len(gets) == 1

        # Force refresh fails => falls back to cached stale payload with offline=True.
        third = await mgr.get_platform_status(window="24h", force_refresh=True)
        assert third["offline"] is True
        assert third["platforms"]["douyin"]["status"] == "operational"
        assert len(gets) == 2

    asyncio.run(run())
    service.db.close()


def test_telemetry_api_routes_and_endpoint_validation(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path, host="127.0.0.1", port=18888)
    token = "test-secret-token"
    app = create_app(settings, token=token, bound_port=18888, enable_scheduler=False)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1:18888"}

    with TestClient(app) as client:
        st = client.get("/api/v1/telemetry/state", headers=headers)
        assert st.status_code == 200
        body = st.json()
        assert body["settings"]["check_platform_status"] is True
        assert body["settings"]["share_anonymous_telemetry"] is False

        # Reject plain http external endpoint.
        bad = client.put(
            "/api/v1/telemetry/settings",
            headers=headers,
            json={"endpoint_url": "http://evil.example.com"},
        )
        assert bad.status_code == 400

        # Toggle off status check and confirm zero network calls.
        upd = client.put(
            "/api/v1/telemetry/settings",
            headers=headers,
            json={"check_platform_status": False, "share_anonymous_telemetry": True},
        )
        assert upd.status_code == 200
        assert upd.json()["settings"]["check_platform_status"] is False
        assert upd.json()["settings"]["share_anonymous_telemetry"] is True

        ps = client.get("/api/v1/platform-status", headers=headers)
        assert ps.status_code == 200
        assert ps.json()["enabled"] is False


def test_scheduler_reports_real_outcome_only_when_opted_in(tmp_path: Path) -> None:
    service, bus = _setup_service(tmp_path)
    service.update_telemetry_settings(share_anonymous_telemetry=True)
    posts: list[tuple[str, dict[str, Any]]] = []

    def fake_post(url: str, payload: dict[str, Any], _timeout: float) -> bool:
        posts.append((url, payload))
        return True

    class FakeAdapter:
        name = "fake"

        async def run(self, request: RunnerRequest, on_event: Any, cancel_event: Any = None) -> RunnerResult:
            await on_event(RunnerEvent(event="commit_point", message="clicking"))
            await on_event(RunnerEvent(event="receipt", status="success", work_id="w1", work_url="https://example.com/1"))
            return RunnerResult(exit_code=0, saw_commit_point=True, saw_receipt=True, stderr_tail="", cancelled=False)

    video = tmp_path / "sample.mp4"
    video.write_bytes(b"fake-video-bytes")
    acc = service.create_account("douyin", "Main DY")
    batch = service.create_batch_with_jobs(
        title_hint="Test Video",
        video_path=str(video),
        video_sha256="abc123",
        jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Secret Title", "dry_run": False}}],
        initial_status=JobStatus.QUEUED,
    )
    job = batch["jobs"][0]

    async def run() -> None:
        tel = TelemetryManager(service=service, event_bus=bus, http_post=fake_post)
        sched = JobScheduler(
            service=service,
            adapter=FakeAdapter(),
            event_bus=bus,
            telemetry=tel,
        )
        await sched._execute_job(job, batch, asyncio.Event())
        await tel.stop()

    asyncio.run(run())
    assert len(posts) == 1
    sent_url, sent_payload = posts[0]
    assert sent_url.endswith("/api/v1/events/publish")
    assert sent_payload["platform"] == "douyin"
    assert sent_payload["outcome"] == "success"
    assert "Secret Title" not in str(sent_payload)
    service.db.close()


def test_cli_parser_and_mcp_tool_registered() -> None:
    from sau_desktop.cli import _build_parser
    from sau_desktop.mcp_server import TOOLS

    parser = _build_parser()
    a1 = parser.parse_args(["status", "--window", "7d", "--refresh"])
    assert a1.command == "status"
    assert a1.window == "7d"
    assert a1.refresh is True

    a2 = parser.parse_args(["telemetry", "status"])
    assert a2.command == "telemetry"
    assert a2.telemetry_cmd == "status"

    a3 = parser.parse_args(["telemetry", "config", "--status-check", "off", "--share", "on"])
    assert a3.status_check == "off"
    assert a3.share == "on"

    assert any(t["name"] == "sau_platform_status" for t in TOOLS)


def test_github_issue_url_builder() -> None:
    url = build_github_issue_url(platform="bilibili", error_code="engine_bug", app_version="0.1.0")
    assert url.startswith("https://github.com/makergain-labs/social-auto-upload-desktop/issues/new?")
    assert "bilibili" in url
    assert "engine_bug" in url


def test_report_job_endpoint_enables_telemetry_and_rejects_dry_run(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path, host="127.0.0.1", port=18889)
    token = "test-secret-token"
    app = create_app(settings, token=token, bound_port=18889, enable_scheduler=False)
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1:18889"}
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"fake")

    posts: list[tuple[str, dict[str, Any]]] = []

    def fake_post(url: str, payload: dict[str, Any], _timeout: float) -> bool:
        posts.append((url, payload))
        return True

    with TestClient(app) as client:
        app.state.telemetry._http_post = fake_post
        svc: ControlPlaneService = app.state.service
        acc = svc.create_account("bilibili", "Bili Main")

        dry_batch = svc.create_batch_with_jobs(
            title_hint="Dry Secret",
            video_path=str(video),
            video_sha256="sha_dry",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Dry Secret", "dry_run": True}}],
            initial_status=JobStatus.QUEUED,
        )
        dry_job_id = dry_batch["jobs"][0]["id"]
        dry_res = client.post(
            "/api/v1/telemetry/report-job",
            headers=headers,
            json={"job_id": dry_job_id, "enable_telemetry": True},
        )
        assert dry_res.status_code == 400
        assert svc.get_telemetry_settings()["share_anonymous_telemetry"] is False

        real_batch = svc.create_batch_with_jobs(
            title_hint="Private Title Never Uploaded",
            video_path=str(video),
            video_sha256="sha_real",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Private Title Never Uploaded", "dry_run": False}}],
            initial_status=JobStatus.QUEUED,
        )
        real_job_id = real_batch["jobs"][0]["id"]
        svc.transition_job(real_job_id, JobStatus.RUNNING)
        svc.handle_runner_crash(
            real_job_id,
            "Selector timeout at /Users/alice/video.mp4 token=secret999",
            error_code=ErrorCode.ENGINE_BUG,
        )

        res = client.post(
            "/api/v1/telemetry/report-job",
            headers=headers,
            json={"job_id": real_job_id, "enable_telemetry": True},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["reported"] is True
        assert body["state"]["settings"]["share_anonymous_telemetry"] is True
        assert "Private Title" not in str(body["preview"])
        assert "/Users/alice" not in str(body["preview"])
        assert "secret999" not in str(body["preview"])
        assert body["preview"]["publish_event"]["platform"] == "bilibili"
        assert body["preview"]["crash_event"]["error_code"] == "engine_bug"


def test_contributor_article_themes_render_without_node(tmp_path: Path) -> None:
    import sys

    vendored_dir = str(
        Path(__file__).resolve().parents[1] / "src" / "sau_desktop" / "vendor" / "upstream_sau"
    )
    if vendored_dir not in sys.path:
        sys.path.insert(0, vendored_dir)
    from utils.article_render import ARTICLE_THEMES, load_article

    md = tmp_path / "post.md"
    md.write_text("# 标题\n\n正文段落 **加粗** 和 `code`\n\n> 引用一段话\n", encoding="utf-8")

    for theme_key, expected_color in [
        ("editorial", "#7f1d1d"),
        ("finance", "#1e3a8a"),
        ("jade", "#059669"),
    ]:
        assert theme_key in ARTICLE_THEMES
        doc = load_article(md, theme=theme_key)
        assert doc.theme == theme_key
        assert expected_color in doc.content_html
        assert "正文段落" in doc.content_html


def test_client_hourly_rate_budget_enforced_and_resets(tmp_path: Path) -> None:
    service, bus = _setup_service(tmp_path)
    service.update_telemetry_settings(share_anonymous_telemetry=True)
    posts: list[tuple[str, dict[str, Any]]] = []
    now = [1000.0]

    def fake_post(url: str, payload: dict[str, Any], _timeout: float) -> bool:
        posts.append((url, payload))
        return True

    async def run() -> None:
        mgr = TelemetryManager(
            service=service,
            event_bus=bus,
            http_post=fake_post,
            clock=lambda: now[0],
        )
        assert mgr.get_state()["rate_limits"] == {
            "publish_per_hour": 60,
            "crash_per_hour": 15,
        }
        # 60 publish events allowed per hour; 61st dropped.
        for _ in range(60):
            assert (
                mgr.report_publish_outcome(
                    platform="douyin",
                    content_type="video",
                    outcome="success",
                )
                is not None
            )
        assert (
            mgr.report_publish_outcome(
                platform="douyin",
                content_type="video",
                outcome="success",
            )
            is None
        )

        # 15 distinct crash events allowed per hour; 16th dropped.
        for i in range(15):
            assert (
                mgr.report_crash(source="runner", summary=f"unique error {i}")
                is not None
            )
        assert mgr.report_crash(source="runner", summary="unique error 15") is None

        # Advance clock past 1 hour => budgets reset.
        now[0] += 3601.0
        assert (
            mgr.report_publish_outcome(
                platform="douyin",
                content_type="video",
                outcome="success",
            )
            is not None
        )
        assert mgr.report_crash(source="runner", summary="unique error 16") is not None
        await mgr.stop()

    asyncio.run(run())
    assert len(posts) == 60 + 15 + 2
    service.db.close()

