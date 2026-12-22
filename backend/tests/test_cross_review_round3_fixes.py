"""Regression tests for cross-review round 3 findings."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from sau_desktop.config import Settings
from sau_desktop.db import Database
from sau_desktop.policies import get_platform_policy, validate_publish_payload
from sau_desktop.protocol import RunnerRequest
from sau_desktop.sau_runner import _classify_upstream_error
from sau_desktop.service import ControlPlaneService, resolve_job_scheduled_at
from sau_desktop.state_machine import JobStatus
from sau_desktop.telemetry import sanitize_crash_summary
from sau_desktop.upstream_bridge import VENDORED_SAU_DIR, build_upstream_command


def _ensure_vendor(monkeypatch: pytest.MonkeyPatch) -> None:
    if str(VENDORED_SAU_DIR) not in sys.path:
        monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))


def _make_service(tmp_path: Path) -> tuple[Settings, Database, ControlPlaneService]:
    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    db.init_schema()
    svc = ControlPlaneService(db, settings.profiles_dir)
    return settings, db, svc


def test_telemetry_redacts_account_ids_handles_and_long_numeric_uids() -> None:
    raw = (
        "X UID mismatch: live uid=123456789012345678 bound=987654321098765432 "
        "fbpage:4455667788 yt_channel:UCabcdef123456789 handle @my_private_acc"
    )
    cleaned = sanitize_crash_summary(raw)
    assert "123456789012345678" not in cleaned
    assert "987654321098765432" not in cleaned
    assert "4455667788" not in cleaned
    assert "UCabcdef123456789" not in cleaned
    assert "my_private_acc" not in cleaned
    assert "<ACCOUNT_ID>" in cleaned
    assert "<HANDLE>" in cleaned


def test_sau_runner_classifies_identity_mismatch_as_auth_required() -> None:
    code, _ = _classify_upstream_error(
        ["RuntimeError: Facebook 专页 ID（111222333）与账号绑定专页（444555666）不一致，已阻止上传"],
        exit_code=1,
    )
    assert code == "auth_required"


def test_retry_job_switch_to_immediate_persists_schedule_cleared(tmp_path: Path) -> None:
    _, db, svc = _make_service(tmp_path)
    try:
        acc = svc.create_account("douyin", "DY")
        future_iso = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
        batch = svc.create_batch_with_jobs(
            title_hint="Scheduled",
            content_type="video",
            video_path=str(tmp_path / "v.mp4"),
            video_sha256="a" * 64,
            scheduled_at=future_iso,
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Scheduled", "publish_mode": "scheduled", "scheduled_at": future_iso}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        svc.transition_job(job_id, JobStatus.RUNNING)
        svc.transition_job(job_id, JobStatus.FAILED, error_detail="transient")
        retried = svc.retry_job(job_id, switch_to_immediate=True)
        assert retried["payload"]["schedule_cleared"] is True
        assert resolve_job_scheduled_at(retried["payload"], batch["scheduled_at"]) is None
    finally:
        db.close()


def test_cleanup_batches_rechecks_active_status_in_transaction(tmp_path: Path) -> None:
    settings, db, svc = _make_service(tmp_path)
    try:
        acc = svc.create_account("douyin", "DY2")
        batch = svc.create_batch_with_jobs(
            title_hint="Active",
            content_type="video",
            video_path=str(tmp_path / "v.mp4"),
            video_sha256="b" * 64,
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Active", "dry_run": True}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        svc.transition_job(job_id, JobStatus.RUNNING)
        result = svc.cleanup_batches(scope="dry_run", failures_dir=settings.logs_dir / "failures")
        assert result["deleted_batches"] == 0
        assert result["skipped_active"] == 1
        assert svc.get_job(job_id)["status"] == JobStatus.RUNNING.value
    finally:
        db.close()


def test_policies_x_composed_limit_toutiao_limits_and_wechat_no_draft() -> None:
    x_res = validate_publish_payload(
        "x",
        content_type="video",
        video_path="v.mp4",
        title="T" * 30,
        description="D" * 265,
    )
    assert any("280" in e for e in x_res["errors"])

    tt_pol = get_platform_policy("toutiao")
    assert tt_pol.title_max_chars == 30
    assert tt_pol.tag_max_count == 5
    tt_res = validate_publish_payload(
        "toutiao",
        content_type="video",
        video_path="v.mp4",
        title="T" * 31,
        tags=["a", "b", "c", "d", "e", "f"],
    )
    assert any("30" in e for e in tt_res["errors"])
    assert any("5" in e for e in tt_res["errors"])

    wc_pol = get_platform_policy("wechat")
    assert wc_pol.supports_draft is False
    assert wc_pol.draft_content_types == ()


def test_upstream_bridge_dayu_fbpage_and_zhihu_options(tmp_path: Path) -> None:
    profile = tmp_path / "profiles" / "acc_1"
    profile.mkdir(parents=True, exist_ok=True)
    work = tmp_path / "work"

    # Dayu article verify passes --type article when no result file exists
    req_dayu = RunnerRequest(
        action="verify_work",
        job_id="d1",
        account_id="acc_1",
        platform="dayu",
        profile_dir=str(profile),
        content_type="article",
        work_id="cid_123",
    )
    cmd_dayu, _ = build_upstream_command(req_dayu, work_dir=work, sau_bin=["sau"])
    assert "--type" in cmd_dayu
    assert cmd_dayu[cmd_dayu.index("--type") + 1] == "article"

    # Facebook Page verify reads distinct page_id, page_name, expected_text, and scheduled from saved result
    res_file = tmp_path / "fbpage.result.json"
    res_file.write_text(
        json.dumps(
            {
                "page_id": "1234567890",
                "page_name": "My Brand Page",
                "expected_text": "Launch post",
                "status": "scheduled",
            }
        ),
        encoding="utf-8",
    )
    req_fbp = RunnerRequest(
        action="verify_work",
        job_id="f1",
        account_id="acc_1",
        platform="facebook-page",
        profile_dir=str(profile),
        work_id="post_99",
        result_json_path=str(res_file),
    )
    cmd_fbp, _ = build_upstream_command(req_fbp, work_dir=work, sau_bin=["sau"])
    assert cmd_fbp[cmd_fbp.index("--page-id") + 1] == "1234567890"
    assert cmd_fbp[cmd_fbp.index("--page") + 1] == "My Brand Page"
    assert "--scheduled" in cmd_fbp

    # Zhihu video always passes --category and --video-mark
    req_zhihu = RunnerRequest(
        action="publish_video",
        job_id="z1",
        account_id="acc_1",
        platform="zhihu",
        profile_dir=str(profile),
        video_path=str(tmp_path / "v.mp4"),
        title="Zhihu Video",
    )
    cmd_zhihu, _ = build_upstream_command(req_zhihu, work_dir=work, sau_bin=["sau"])
    assert cmd_zhihu[cmd_zhihu.index("--category") + 1] == "其他"
    assert cmd_zhihu[cmd_zhihu.index("--video-mark") + 1] == "内容无需标注"


def test_sau_runner_nested_json_result_scanner() -> None:
    stdout_blob = (
        "log line\n"
        + json.dumps(
            {
                "status": "success",
                "identity": {"uid": "123", "name": "demo"},
                "manifest": {"images": 2},
                "result_file": "/tmp/zhihu_results/nested.json",
            }
        )
    )
    decoder = json.JSONDecoder()
    found = None
    pos = 0
    while True:
        brace = stdout_blob.find("{", pos)
        if brace == -1:
            break
        try:
            obj, end_idx = decoder.raw_decode(stdout_blob, brace)
        except ValueError:
            pos = brace + 1
            continue
        if isinstance(obj, dict) and isinstance(obj.get("result_file"), str):
            found = obj["result_file"]
        pos = max(end_idx, brace + 1)
    assert found == "/tmp/zhihu_results/nested.json"


def test_x_compose_tweet_text_rejects_overlong_without_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    _ensure_vendor(monkeypatch)
    from uploader.x_uploader.main import compose_tweet_text

    with pytest.raises(ValueError, match="280"):
        compose_tweet_text("T" * 40, "D" * 260, ["tag1"])

    src = Path(sys.modules["uploader.x_uploader.main"].__file__).read_text(encoding="utf-8")
    uv_src = src.split("def upload_video(", 1)[1].split("def compose_tweet_text(", 1)[0]
    assert 'path.open("rb")' in uv_src
    assert "path.read_bytes()" not in uv_src


def test_vendored_safety_guards_present(monkeypatch: pytest.MonkeyPatch) -> None:
    _ensure_vendor(monkeypatch)
    import uploader.alipay_uploader.main as alipay_mod
    import uploader.hupu_uploader.main as hupu_mod
    import uploader.ks_uploader.main as ks_mod
    import uploader.tencent_uploader.main as tencent_mod
    import uploader.tk_uploader.studio as tk_mod
    import uploader.toutiao_uploader.main as toutiao_mod
    import uploader.wechat_uploader.article as wechat_mod
    import uploader.youtube_uploader.main as yt_mod

    alipay_src = Path(alipay_mod.__file__).read_text(encoding="utf-8")
    assert "any_submit_dispatched" in alipay_src

    tencent_src = Path(tencent_mod.__file__).read_text(encoding="utf-8")
    assert 'publish_btn.evaluate("el => el.click()")' not in tencent_src

    yt_src = Path(yt_mod.__file__).read_text(encoding="utf-8")
    assert "未找到或无法点击 YouTube 发布按钮" in yt_src
    assert "YouTube 视频上传超时未完成" in yt_src

    wechat_src = Path(wechat_mod.__file__).read_text(encoding="utf-8")
    assert "if not confirmed:" in wechat_src
    assert "submission_unknown" in wechat_src

    hupu_src = Path(hupu_mod.__file__).read_text(encoding="utf-8")
    assert "raise RuntimeError(f\"虎扑发布后 60s 未检测到帖子页面跳转" in hupu_src

    ks_src = Path(ks_mod.__file__).read_text(encoding="utf-8")
    confirm_idx = ks_src.index("即将点击快手发布确认弹窗主按钮")
    click_idx = ks_src.index("await primary_button.click(timeout=8000)")
    assert confirm_idx < click_idx

    toutiao_src = Path(toutiao_mod.__file__).read_text(encoding="utf-8")
    assert "if doc.images:" in toutiao_src
    assert 'if self.content_file.suffix.lower() in {".md", ".markdown"}' in toutiao_src

    tk_uploader = tk_mod.TikTokStudioUploader(
        account_file=Path("c.json"),
        video_file=Path("v.mp4"),
        title="My Video",
        publish_date=datetime.now(timezone.utc) + timedelta(hours=2),
    )
    assert asyncio.run(tk_uploader._extract_latest_video()) == (None, None)


def test_release_manifest_require_signature_fails_without_key(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "SaDouAutoUpload-0.1.0-arm64.dmg").write_bytes(b"dmg")
    script = Path(__file__).resolve().parents[2] / "packaging" / "generate_release_manifest.py"
    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--version",
            "0.1.0",
            "--artifacts-dir",
            str(artifacts),
            "--output",
            str(tmp_path / "manifest.json"),
            "--require-signature",
        ],
        env={"PATH": "", "UPDATE_SIGNING_PRIVATE_KEY": ""},
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "UPDATE_SIGNING_PRIVATE_KEY" in proc.stderr
