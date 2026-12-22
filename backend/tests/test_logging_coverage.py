"""Comprehensive tests for failure logging, 7-day auto-retention, and unified ZIP export."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sau_desktop.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sau_desktop.adapters.sau_adapter import SauAdapter
from sau_desktop.app import create_app
from sau_desktop.config import Settings
from sau_desktop.events import EventBus
from sau_desktop.logging_store import (
    export_logs_zip,
    parse_upstream_log_line,
    prune_old_logs,
    redact_secrets,
    strip_ansi,
)
from sau_desktop.protocol import RunnerRequest, make_error_event, make_log_event
from sau_desktop.scheduler import JobScheduler
from sau_desktop.security import generate_token
from sau_desktop.upstream_bridge import VENDORED_SAU_DIR


class _FailingAdapter(EngineAdapter):
    name = "mock_failing"
    supported_platforms = frozenset({"douyin", "bilibili", "x"})

    def __init__(self, *, events: list[Any], stderr_tail: str = "", exit_code: int = 1) -> None:
        self._events = events
        self._stderr_tail = stderr_tail
        self._exit_code = exit_code

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        for evt in self._events:
            await on_event(evt)
        return RunnerResult(
            exit_code=self._exit_code,
            saw_error=any(e.event == "error" for e in self._events),
            stderr_tail=self._stderr_tail,
        )


def test_account_login_and_check_failures_persisted_and_redacted(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17901)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17901)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17901") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "Test DY", "account_id": "acc_dy_fail"},
        ).json()

        app.state.adapter = _FailingAdapter(
            events=[
                make_log_event("opening login page with token=super_secret_tok_123"),
                make_error_event("auth_required", "扫码已过期，请重新登录"),
            ],
            stderr_tail="Traceback (most recent call last):\n  RuntimeError: QR expired cookie=abc_secret",
            exit_code=1,
        )

        login_resp = client.post(f"/api/v1/accounts/{acc['id']}/login", headers=headers)
        assert login_resp.status_code == 200
        assert login_resp.json()["ok"] is False

        check_resp = client.post(f"/api/v1/accounts/{acc['id']}/check?online=true", headers=headers)
        assert check_resp.status_code == 200
        assert check_resp.json()["ok"] is False

        login_logs = client.get(
            "/api/v1/logs/system",
            headers=headers,
            params={"category": "account_login", "account_id": acc["id"]},
        ).json()
        assert len(login_logs) == 1
        assert login_logs[0]["level"] == "error"
        assert login_logs[0]["error_code"] == "auth_required"
        assert "QR expired" in login_logs[0]["detail"]
        assert "super_secret_tok_123" not in login_logs[0]["detail"]
        assert "abc_secret" not in login_logs[0]["detail"]
        assert "<REDACTED>" in login_logs[0]["detail"]

        check_logs = client.get(
            "/api/v1/logs/system",
            headers=headers,
            params={"category": "account_check", "account_id": acc["id"]},
        ).json()
        assert len(check_logs) == 1
        assert check_logs[0]["action"] == "check_account_online"

        # Rotating daemon log file must also receive the mirrored redacted entries.
        daemon_logs = list(settings.logs_dir.glob("daemon-*.log"))
        assert daemon_logs, "Expected daemon-YYYY-MM-DD.log to be written"
        content = daemon_logs[0].read_text(encoding="utf-8")
        assert "account_login" in content
        assert "super_secret_tok_123" not in content
        assert "abc_secret" not in content


def test_x_oauth2_exception_persisted_with_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    import uploader.x_uploader.main as x_main

    def _boom(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("OAuth callback failed client_secret=xyz987")

    monkeypatch.setattr(x_main, "run_oauth2_pkce_login", _boom)

    settings = Settings(home_dir=tmp_path / "sau", port=17902)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17902)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17902") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "x", "display_name": "X Test", "account_id": "acc_x_fail"},
        ).json()
        resp = client.post(
            f"/api/v1/accounts/{acc['id']}/x-oauth2/authorize",
            headers=headers,
            json={"oauth2_client_id": "cid_123", "oauth2_client_secret": "csec_456"},
        )
        assert resp.status_code == 200
        assert resp.json()["verified"] is False

        sys_logs = client.get(
            "/api/v1/logs/system",
            headers=headers,
            params={"category": "account_login", "account_id": acc["id"]},
        ).json()
        assert len(sys_logs) == 1
        assert sys_logs[0]["action"] == "x_oauth2_authorize"
        assert "Traceback" in sys_logs[0]["detail"]
        assert "xyz987" not in sys_logs[0]["detail"]
        assert "xyz987" not in sys_logs[0]["message"]


def test_publish_failure_preserves_stderr_in_job_and_system_logs(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17903)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17903)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17903") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "Pub Fail", "account_id": "acc_pub_fail"},
        ).json()
        batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "Fail Job",
                "video_path": "/tmp/v.mp4",
                "video_sha256": "sha_fail",
                "jobs": [{"account_id": acc["id"], "payload": {"title": "T", "dry_run": True}}],
            },
        ).json()
        job_id = batch["jobs"][0]["id"]

        failing = _FailingAdapter(
            events=[make_error_event("engine_bug", "Upload button not found")],
            stderr_tail="Traceback: selector '.publish-btn' timed out after 30s",
            exit_code=1,
        )
        sched = JobScheduler(
            service=app.state.service,
            adapter=failing,
            event_bus=EventBus(),
            logs_dir=settings.logs_dir,
        )
        asyncio.run(
            sched._execute_job(
                batch["jobs"][0],
                batch,
                asyncio.Event(),
                expected_publish_mode="automatic",
            )
        )

        job_logs = client.get(f"/api/v1/jobs/{job_id}/logs", headers=headers).json()
        assert any("Upload button not found" in l["message"] for l in job_logs)
        assert any("selector '.publish-btn' timed out" in l["message"] for l in job_logs)

        sys_logs = client.get(
            "/api/v1/logs/system",
            headers=headers,
            params={"category": "publish", "job_id": job_id},
        ).json()
        assert len(sys_logs) == 1
        assert sys_logs[0]["error_code"] == "engine_bug"
        assert "selector '.publish-btn' timed out" in sys_logs[0]["detail"]

        bundle = client.post(f"/api/v1/jobs/{job_id}/diagnostic-bundle", headers=headers).json()
        assert "environment" in bundle
        assert len(bundle["system_logs"]) >= 1


def test_sau_adapter_keeps_non_json_stdout_and_long_stderr(tmp_path: Path) -> None:
    script = tmp_path / "noisy_runner.py"
    long_err = "E" * 5000 + "_STDERR_END"
    script.write_text(
        f"import sys\n"
        f"print('plain text diagnostic line', flush=True)\n"
        f"print('RuntimeError: something broke', flush=True)\n"
        f"print({long_err!r}, file=sys.stderr, flush=True)\n"
        f"sys.exit(2)\n",
        encoding="utf-8",
    )
    adapter = SauAdapter(runner_command=[sys.executable, str(script)])
    collected = []

    async def _on_evt(evt):
        collected.append(evt)

    req = RunnerRequest(action="check_account", platform="douyin", profile_dir=str(tmp_path))
    result = asyncio.run(adapter.run(req, _on_evt))
    assert result.exit_code == 2
    assert any(e.event == "log" and "plain text diagnostic line" in (e.message or "") for e in collected)
    assert any(e.event == "log" and e.level == "warning" and "RuntimeError" in (e.message or "") for e in collected)
    assert len(result.stderr_tail) > 1000
    assert result.stderr_tail.endswith("_STDERR_END")


def test_client_error_reporting_and_system_log_filters(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17904)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17904)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17904") as client:
        rep = client.post(
            "/api/v1/logs/client-error",
            headers=headers,
            json={
                "source": "window.error",
                "message": "TypeError: cannot read foo token=my_ui_tok",
                "stack": "at App.tsx:42",
                "context": {"route": "logs"},
            },
        )
        assert rep.status_code == 200
        assert rep.json()["recorded"] is True

        rows = client.get(
            "/api/v1/logs/system",
            headers=headers,
            params={"category": "frontend", "level": "error", "q": "TypeError"},
        ).json()
        assert len(rows) == 1
        assert "my_ui_tok" not in rows[0]["message"]
        assert "at App.tsx:42" in rows[0]["detail"]


def test_seven_day_retention_and_unified_zip_export_across_all_stores(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17905)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17905)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17905") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "douyin", "display_name": "Main", "account_id": "acc_all_logs"},
        ).json()
        batch = client.post(
            "/api/v1/batches",
            headers=headers,
            json={
                "title_hint": "Retention Test",
                "video_path": "/tmp/v.mp4",
                "video_sha256": "sha_ret",
                "jobs": [{"account_id": acc["id"], "payload": {"title": "T"}}],
            },
        ).json()
        job_id = batch["jobs"][0]["id"]

        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        old_dt = now - timedelta(days=10)
        fresh_dt = now - timedelta(days=1)

        with app.state.db.transaction() as conn:
            conn.execute(
                "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, 'info', ?)",
                (job_id, old_dt.isoformat(), "old job log"),
            )
            conn.execute(
                "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, 'error', ?)",
                (job_id, fresh_dt.isoformat(), f"fresh Bearer secret999 {Path.home()}/secret.mp4"),
            )
            conn.execute(
                "INSERT INTO system_logs (ts, level, category, action, platform, account_id, message, detail) "
                "VALUES (?, 'error', 'account_login', 'login', 'douyin', ?, 'old sys log', '')",
                (old_dt.isoformat(), acc["id"]),
            )
            conn.execute(
                "INSERT INTO system_logs (ts, level, category, action, platform, account_id, message, detail) "
                "VALUES (?, 'error', 'account_login', 'login', 'douyin', ?, 'fresh sys log', 'sessdata=my_sess_123')",
                (fresh_dt.isoformat(), acc["id"]),
            )

        # File logs: daemon + bootstrap
        old_daemon = settings.logs_dir / "daemon-2026-12-01.log"
        fresh_daemon = settings.logs_dir / "daemon-2026-12-19.log"
        old_boot = settings.logs_dir / "daemon-bootstrap-2026-12-01.log"
        fresh_boot = settings.logs_dir / "daemon-bootstrap-2026-12-19.log"
        old_daemon.write_text("old daemon\n", encoding="utf-8")
        fresh_daemon.write_text("fresh daemon password=mypass\n", encoding="utf-8")
        old_boot.write_text("old boot\n", encoding="utf-8")
        fresh_boot.write_text("fresh boot started\n", encoding="utf-8")

        # Engine logs
        settings.engine_logs_dir.mkdir(parents=True, exist_ok=True)
        old_eng = settings.engine_logs_dir / "old_douyin.log"
        fresh_eng = settings.engine_logs_dir / "douyin.log"
        old_eng.write_text("old engine\n", encoding="utf-8")
        fresh_eng.write_text("fresh engine cookie=eng_cookie_999\n", encoding="utf-8")
        os.utime(old_eng, (old_dt.timestamp(), old_dt.timestamp()))
        os.utime(fresh_eng, (fresh_dt.timestamp(), fresh_dt.timestamp()))

        # Failure snapshots
        settings.failures_dir.mkdir(parents=True, exist_ok=True)
        old_png = settings.failures_dir / "2026-12-01_100000_douyin_p0.png"
        fresh_png = settings.failures_dir / "2026-12-19_100000_douyin_p0.png"
        fresh_json = settings.failures_dir / "2026-12-19_100000_douyin.json"
        old_png.write_bytes(b"\x89PNG\r\n\x1a\nold")
        fresh_png.write_bytes(b"\x89PNG\r\n\x1a\nfresh")
        fresh_json.write_text(
            json.dumps({
                "action": "publish_video",
                "token": "snap_tok_123",
                "pages": [
                    {
                        "url": "https://creator.douyin.com/creator-micro/content/upload",
                        "text_snippet": "ok",
                        "screenshot": "2026-12-19_100000_douyin_p0.png",
                    }
                ],
            }),
            encoding="utf-8",
        )
        os.utime(old_png, (old_dt.timestamp(), old_dt.timestamp()))
        os.utime(fresh_png, (fresh_dt.timestamp(), fresh_dt.timestamp()))
        os.utime(fresh_json, (fresh_dt.timestamp(), fresh_dt.timestamp()))

        res = prune_old_logs(
            settings.logs_dir,
            app.state.db,
            retention_days=7,
            now=now,
            engine_logs_dir=settings.engine_logs_dir,
        )
        assert res["deleted_daemon_log_files"] == 2
        assert res["deleted_engine_log_files"] == 1
        assert res["deleted_failure_files"] == 1
        assert res["deleted_log_files"] == 4
        assert res["deleted_job_log_rows"] == 1
        assert res["deleted_system_log_rows"] == 1

        assert not old_daemon.exists() and fresh_daemon.exists()
        assert not old_boot.exists() and fresh_boot.exists()
        assert not old_eng.exists() and fresh_eng.exists()
        assert not old_png.exists() and fresh_png.exists() and fresh_json.exists()

        # Ledger job record itself is preserved
        assert client.get(f"/api/v1/jobs/{job_id}", headers=headers).status_code == 200

        zip_bytes = export_logs_zip(
            settings.logs_dir,
            app.state.db,
            retention_days=7,
            now=now,
            engine_logs_dir=settings.engine_logs_dir,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = set(zf.namelist())
            assert {
                "summary.json",
                "job_logs.json",
                "system_logs.json",
                "recent_jobs.json",
                "file_logs/daemon-2026-12-19.log",
                "file_logs/daemon-bootstrap-2026-12-19.log",
                "engine_logs/douyin.log",
                "failures/2026-12-19_100000_douyin.json",
                "failures/2026-12-19_100000_douyin_p0.png",
            }.issubset(names)

            summary_txt = zf.read("summary.json").decode("utf-8")
            summary = json.loads(summary_txt)
            assert summary["retention_days"] == 7
            assert "environment" in summary
            assert summary["account_count"] == 1
            assert len(summary["accounts"]) == 1
            assert "display_name" not in summary["accounts"][0]
            assert "Main" not in summary_txt
            assert summary["system_log_count"] >= 1

            sys_txt = zf.read("system_logs.json").decode("utf-8")
            eng_txt = zf.read("engine_logs/douyin.log").decode("utf-8")
            d_txt = zf.read("file_logs/daemon-2026-12-19.log").decode("utf-8")
            assert "my_sess_123" not in sys_txt
            assert "eng_cookie_999" not in eng_txt
            assert "mypass" not in d_txt
            assert "old sys log" not in sys_txt


def test_vendored_sau_cli_prints_traceback_and_failure_capture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from utils import failure_capture

    # Verify traceback printing on sau_cli failure
    cli_path = VENDORED_SAU_DIR / "sau_cli.py"
    env = dict(os.environ)
    env["SAU_UPSTREAM_DATA_DIR"] = str(tmp_path / "engine-runtime")
    env["PYTHONPATH"] = str(VENDORED_SAU_DIR)
    proc = subprocess.run(
        [sys.executable, "-c", f"import sau_cli; sau_cli.dispatch = lambda a: (_ for _ in ()).throw(RuntimeError('boom_tb')); raise SystemExit(sau_cli.main(['douyin', 'check', '--account', 'x']))"],
        cwd=str(VENDORED_SAU_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "Traceback" in proc.stderr
    assert "RuntimeError: boom_tb" in proc.stderr
    assert cli_path.is_file()

    # Verify failure_capture writes redacted metadata + screenshot
    failure_dir = tmp_path / "failures"
    monkeypatch.setenv("SAU_FAILURE_DIR", str(failure_dir))
    monkeypatch.setenv("SAU_LOG_PLATFORM", "douyin")
    monkeypatch.setenv("SAU_LOG_ACTION", "publish_video")
    monkeypatch.setenv("SAU_LOG_JOB_ID", "job_fc_1")
    monkeypatch.setattr(failure_capture, "_CAPTURED_IN_PROCESS", False)

    class _FakePage:
        url = "https://creator.douyin.com/upload?access_token=secret123&tab=1"

        def is_closed(self) -> bool:
            return False

        async def title(self) -> str:
            return "抖音创作者中心"

        async def evaluate(self, _js: str) -> str:
            return "验证失败 token=bodytok"

        async def screenshot(self, *, path: str, full_page: bool = False, timeout: int = 3000) -> None:
            Path(path).write_bytes(b"\x89PNG\r\n\x1a\nfake")

    asyncio.run(failure_capture._capture_failure_snapshot(RuntimeError("Timeout secret=abc"), explicit_pages=[_FakePage()]))
    json_files = list(failure_dir.glob("*.json"))
    png_files = list(failure_dir.glob("*.png"))
    assert len(json_files) == 1
    assert len(png_files) == 1
    meta = json.loads(json_files[0].read_text(encoding="utf-8"))
    assert meta["error_type"] == "RuntimeError"
    assert "secret123" not in meta["pages"][0]["url"]
    assert "bodytok" not in meta["pages"][0]["text_snippet"]
    assert "abc" not in meta["error_message"]


def test_redact_secrets_patterns() -> None:
    sample = (
        "Authorization: Bearer eyJhbGci.123 "
        "http://alice:hunter2@127.0.0.1:7890 "
        "refresh_token=r123 SESSDATA=s123 client_secret=c123"
    )
    redacted = redact_secrets(sample)
    assert "eyJhbGci" not in redacted
    assert "hunter2" not in redacted
    assert "r123" not in redacted
    assert "s123" not in redacted
    assert "c123" not in redacted


def test_strip_ansi_and_parse_upstream_log_line() -> None:
    info_line = (
        "\x1b[38;2;112;172;222m2026-12-22 01:35:33\x1b[0m | "
        "\x1b[38;2;156;191;221mINFO\x1b[0m: "
        "\x1b[97m🏷️ 短标题已填写（7字）：小猫咪啊啊啊\x1b[0m"
    )
    assert strip_ansi(info_line) == "2026-12-22 01:35:33 | INFO: 🏷️ 短标题已填写（7字）：小猫咪啊啊啊"
    assert "\x1b" not in redact_secrets(info_line)

    lvl, msg = parse_upstream_log_line(info_line)
    assert lvl == "info"
    assert msg == "🏷️ 短标题已填写（7字）：小猫咪啊啊啊"

    warn_line = (
        "\x1b[38;2;112;172;222m2026-12-22 01:35:40\x1b[0m | "
        "\x1b[38;2;220;173;90mWARNING\x1b[0m: "
        "\x1b[97m点击按钮超时\x1b[0m"
    )
    assert parse_upstream_log_line(warn_line) == ("warning", "点击按钮超时")

    err_line = "2026-12-22 01:35:41 | ERROR: 上传失败"
    assert parse_upstream_log_line(err_line) == ("error", "上传失败")
    # Never downgrade an explicit warning/error default level to info.
    assert parse_upstream_log_line(info_line, default_level="error") == (
        "error",
        "🏷️ 短标题已填写（7字）：小猫咪啊啊啊",
    )

    success_line = "2026-12-22 01:35:42 | SUCCESS: 🥳 视频发布成功"
    assert parse_upstream_log_line(success_line) == ("info", "🥳 视频发布成功")

    plain = "commit_point: 即将点击视频号发表按钮"
    assert parse_upstream_log_line(plain) == ("info", plain)

    indented = "  File \"foo.py\", line 10, in bar"
    assert parse_upstream_log_line(indented, default_level="error") == ("error", indented)


def test_historical_ansi_job_logs_normalized_on_read(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau", port=17911)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17911)
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app, base_url="http://127.0.0.1:17911") as client:
        acc = client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"platform": "tencent", "display_name": "Test WX", "account_id": "acc_wx_ansi"},
        ).json()
        batch = app.state.service.create_batch_with_jobs(
            title_hint="ANSI test",
            content_type="video",
            video_path=str(tmp_path / "v.mp4"),
            video_sha256="a" * 64,
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "ANSI test"}}],
        )
        job_id = batch["jobs"][0]["id"]
        raw_ansi = (
            "\x1b[38;2;112;172;222m2026-12-22 01:35:55\x1b[0m | "
            "\x1b[38;2;220;173;90mWARNING\x1b[0m: "
            "\x1b[97m🏃 视频正在发布中...\x1b[0m"
        )
        # Simulate a legacy row written directly before ANSI stripping existed.
        with app.state.service.db.transaction() as conn:
            conn.execute(
                "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, ?, ?)",
                (job_id, "2026-12-21T17:35:55+00:00", "info", raw_ansi),
            )

        resp = client.get(f"/api/v1/jobs/{job_id}/logs", headers=headers)
        assert resp.status_code == 200
        entries = resp.json()
        assert len(entries) >= 1
        last = entries[-1]
        assert last["level"] == "warning"
        assert last["message"] == "🏃 视频正在发布中..."
        assert "\x1b" not in last["message"]


def test_sau_runner_strips_ansi_and_classifies_wrapped_success_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import stat

    from sau_desktop.sau_runner import _classify_upstream_error, execute_request

    mock_sau = tmp_path / "mock_sau_ansi.py"
    mock_sau.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "print('\\x1b[38;2;112;172;222m2026-12-22 01:35:33\\x1b[0m | "
        "\\x1b[38;2;156;191;221mINFO\\x1b[0m: \\x1b[97m🏃 视频正在发布中...\\x1b[0m', flush=True)\n"
        "print('\\x1b[38;2;112;172;222m2026-12-22 01:35:34\\x1b[0m | "
        "\\x1b[38;2;220;173;90mWARNING\\x1b[0m: \\x1b[97m重试等待中\\x1b[0m', flush=True)\n"
        "print('\\x1b[38;2;112;172;222m2026-12-22 01:35:35\\x1b[0m | "
        "\\x1b[38;2;174;44;44mERROR\\x1b[0m: \\x1b[97m提交超时\\x1b[0m', flush=True)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    mock_sau.chmod(mock_sau.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("SAU_UPSTREAM_BIN", str(mock_sau))

    prof = tmp_path / "prof"
    prof.mkdir()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")

    rc = execute_request(
        RunnerRequest(
            action="publish_video",
            content_type="video",
            platform="tencent",
            account_id="acc_wx",
            profile_dir=str(prof),
            chrome_executable="/usr/bin/true",
            video_path=str(video),
            title="ANSI 清理测试",
            dry_run=False,
        )
    )
    assert rc == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    log_events = [e for e in events if e.get("event") == "log"]
    by_msg = {e["message"]: e["level"] for e in log_events}
    assert by_msg["🏃 视频正在发布中..."] == "info"
    assert by_msg["重试等待中"] == "warning"
    assert by_msg["提交超时"] == "error"
    for e in log_events:
        assert "\x1b" not in e["message"]
        assert "2026-12-22 01:35:" not in e["message"]

    # ANSI-wrapped harmless SUCCESS cookie line must NOT trigger auth_required.
    wrapped_lines = [
        "\x1b[38;2;112;172;222m2026-12-22 01:00:00\x1b[0m | "
        "\x1b[38;2;61;208;141mSUCCESS\x1b[0m: \x1b[97m🥳 cookie 有效\x1b[0m",
        "ValueError: 定时发布时间必须大于当前时间 2 小时",
    ]
    code, msg = _classify_upstream_error(wrapped_lines, exit_code=1)
    assert code == "user_input", f"expected user_input, got {code}: {msg}"


def test_vendored_logger_disables_ansi_when_piped(tmp_path: Path) -> None:
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    env["SAU_UPSTREAM_DATA_DIR"] = str(tmp_path / "engine-runtime")
    env["PYTHONPATH"] = str(VENDORED_SAU_DIR)
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "from utils.log import tencent_logger; tencent_logger.info('视频正在发布中...')",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "视频正在发布中..." in proc.stdout
    assert "\x1b" not in proc.stdout

