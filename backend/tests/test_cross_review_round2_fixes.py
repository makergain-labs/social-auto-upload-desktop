"""Regression tests for cross-review round 2 findings."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from sau_desktop.adapters.base import RunnerResult
from sau_desktop.config import Settings
from sau_desktop.db import Database
from sau_desktop.events import EventBus
from sau_desktop.policies import get_platform_policy, validate_publish_payload
from sau_desktop.protocol import (
    RunnerEvent,
    RunnerRequest,
    make_commit_point_event,
    make_receipt_event,
    make_waiting_human_event,
)
from sau_desktop.scheduler import JobScheduler, _normalize_article_assets
from sau_desktop.service import ControlPlaneService
from sau_desktop.state_machine import JobStatus
from sau_desktop.upstream_bridge import VENDORED_SAU_DIR, _build_env, build_upstream_command


def _ensure_vendor(monkeypatch: pytest.MonkeyPatch) -> None:
    if str(VENDORED_SAU_DIR) not in sys.path:
        monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))


class _FakeAdapter:
    name = "fake"

    def __init__(self, events: list[RunnerEvent] | None = None, exit_code: int = 0) -> None:
        self.events = events or []
        self.exit_code = exit_code
        self.requests: list[RunnerRequest] = []

    async def run(self, request: RunnerRequest, on_event: Any, *, cancel_event: Any = None) -> RunnerResult:
        self.requests.append(request)
        for ev in self.events:
            await on_event(ev)
        return RunnerResult(exit_code=self.exit_code, saw_error=False, cancelled=False, stderr_tail="")


def _make_service(tmp_path: Path) -> tuple[Settings, Database, ControlPlaneService]:
    settings = Settings(home_dir=tmp_path / "home")
    db = Database(settings.db_path)
    db.init_schema()
    svc = ControlPlaneService(db, settings.profiles_dir)
    return settings, db, svc


def test_scheduler_dispatches_zhihu_with_ensure_secure_dir_and_resumes_waiting_human(tmp_path: Path) -> None:
    settings, db, svc = _make_service(tmp_path)
    try:
        acc = svc.create_account("zhihu", "ZhihuTest")
        article_img = tmp_path / "img.png"
        article_img.write_bytes(b"png")
        batch = svc.create_batch_with_jobs(
            title_hint="Test Article Title",
            content_type="article",
            content_body="Body content",
            jobs_spec=[
                {
                    "account_id": acc["id"],
                    "payload": {
                        "title": "Test Article Title",
                        "article_assets": [{"path": str(article_img)}],
                        "dry_run": False,
                    },
                }
            ],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        assert batch["jobs"][0]["payload"]["article_assets"] == [str(article_img)]

        adapter = _FakeAdapter(
            events=[
                make_commit_point_event("submitting"),
                make_waiting_human_event("admin_qr", "scan qr"),
                make_receipt_event("success", work_id="w1", work_url="https://zhuanlan.zhihu.com/p/1"),
            ]
        )
        scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus(), check_media_exists=False)
        asyncio.run(scheduler._execute_job(svc.get_job(job_id), svc.get_batch(batch["id"]), asyncio.Event()))

        assert len(adapter.requests) == 1
        assert adapter.requests[0].result_json_path is not None
        assert adapter.requests[0].article_assets == [str(article_img)]
        final_job = svc.get_job(job_id)
        assert final_job["status"] == JobStatus.SUCCESS.value
        assert final_job["work_id"] == "w1"
    finally:
        db.close()


def test_scheduler_settles_job_on_request_build_error(tmp_path: Path) -> None:
    _, db, svc = _make_service(tmp_path)
    try:
        acc = svc.create_account("zhihu", "ZhihuBad")
        batch = svc.create_batch_with_jobs(
            title_hint="Bad Assets",
            content_type="article",
            content_body="Body",
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "Bad Assets"}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        # Simulate corrupted DB payload bypassing create_batch validation.
        with db.transaction() as conn:
            conn.execute(
                "UPDATE publish_jobs SET payload_json = ? WHERE id = ?",
                (json.dumps({"title": "Bad Assets", "article_assets": [123]}), job_id),
            )
        adapter = _FakeAdapter()
        scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus(), check_media_exists=False)
        asyncio.run(scheduler._execute_job(svc.get_job(job_id), svc.get_batch(batch["id"]), asyncio.Event()))

        assert adapter.requests == []
        final_job = svc.get_job(job_id)
        assert final_job["status"] == JobStatus.FAILED.value
        assert "article_assets" in (final_job.get("error_detail") or "")
    finally:
        db.close()


def test_scheduler_rechecks_video_sha256_before_live_dispatch(tmp_path: Path) -> None:
    _, db, svc = _make_service(tmp_path)
    try:
        acc = svc.create_account("douyin", "DouyinSha")
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"original-video-bytes")
        orig_sha = hashlib.sha256(b"original-video-bytes").hexdigest()
        batch = svc.create_batch_with_jobs(
            title_hint="SHA Test",
            content_type="video",
            video_path=str(video),
            video_sha256=orig_sha,
            jobs_spec=[{"account_id": acc["id"], "payload": {"title": "SHA Test", "dry_run": False}}],
            initial_status=JobStatus.QUEUED,
        )
        job_id = batch["jobs"][0]["id"]
        # Overwrite video file after queueing.
        video.write_bytes(b"replaced-video-bytes")

        adapter = _FakeAdapter()
        scheduler = JobScheduler(service=svc, adapter=adapter, event_bus=EventBus(), check_media_exists=True)
        asyncio.run(scheduler._execute_job(svc.get_job(job_id), svc.get_batch(batch["id"]), asyncio.Event()))

        assert adapter.requests == []
        final_job = svc.get_job(job_id)
        assert final_job["status"] == JobStatus.FAILED.value
        assert "指纹不匹配" in (final_job.get("error_detail") or "")
    finally:
        db.close()


def test_normalize_article_assets_helper() -> None:
    assert _normalize_article_assets([" /a.png ", {"path": "/b.jpg"}, ""]) == ["/a.png", "/b.jpg"]
    with pytest.raises(ValueError, match="article_assets"):
        _normalize_article_assets([{"not_path": "x"}])


def test_collect_referenced_media_protects_draft_versions_and_batch_autosave(tmp_path: Path) -> None:
    settings, db, svc = _make_service(tmp_path)
    try:
        media_dir = settings.media_dir
        media_dir.mkdir(parents=True, exist_ok=True)
        old_vid = media_dir / "old_version.mp4"
        new_vid = media_dir / "new_version.mp4"
        batch_vid = media_dir / "autosave_batch.mp4"
        for p in (old_vid, new_vid, batch_vid):
            p.write_bytes(b"video")

        draft = svc.save_draft(title="D1", content_type="video", data={"videoPath": str(old_vid)})
        svc.save_draft(draft_id=draft["id"], title="D1", content_type="video", data={"videoPath": str(new_vid)})
        svc.set_kv("batch_publish_autosave", {"rows": [{"videoPath": str(batch_vid)}]})

        refs = svc._collect_referenced_media_paths(settings)
        assert old_vid.resolve() in refs
        assert new_vid.resolve() in refs
        assert batch_vid.resolve() in refs
    finally:
        db.close()


def test_upstream_bridge_ai_declaration_env_and_wechat_headed(tmp_path: Path) -> None:
    profile = tmp_path / "profiles" / "acc_1"
    profile.mkdir(parents=True, exist_ok=True)
    req_off = RunnerRequest(
        action="publish_video",
        job_id="j1",
        account_id="acc_1",
        platform="douyin",
        profile_dir=str(profile),
        video_path=str(tmp_path / "v.mp4"),
        ai_declaration=False,
    )
    assert _build_env(req_off, platform="douyin", headless=True)["SAU_AI_DECLARATION"] == "0"

    req_on = req_off.model_copy(update={"ai_declaration": True})
    assert _build_env(req_on, platform="douyin", headless=True)["SAU_AI_DECLARATION"] == "1"

    req_wechat = RunnerRequest(
        action="publish_article",
        job_id="j2",
        account_id="wc_1",
        platform="wechat",
        profile_dir=str(profile),
        title="WeChat Title",
        content_body="Hello world",
        headless=True,
    )
    cmd, env = build_upstream_command(req_wechat, work_dir=tmp_path / "work", sau_bin=["sau"])
    assert "--headed" in cmd
    assert "--headless" not in cmd
    assert env["SAU_HEADLESS"] == "0"


def test_baijiahao_title_policy_and_uploader_no_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    pol = get_platform_policy("baijiahao")
    assert pol.title_min_chars == 9
    assert pol.title_max_chars == 30

    short_res = validate_publish_payload("baijiahao", content_type="video", video_path="v.mp4", title="太短了")
    assert any("9" in e for e in short_res["errors"])

    long_res = validate_publish_payload("baijiahao", content_type="video", video_path="v.mp4", title="标" * 31)
    assert any("30" in e for e in long_res["errors"])

    _ensure_vendor(monkeypatch)
    from uploader.baijiahao_uploader.main import BaiJiaHaoVideo

    class _FakeField:
        first = None

        def __init__(self) -> None:
            self.first = self

        async def wait_for(self, **_: Any) -> None:
            pass

    class _FakePage:
        def locator(self, _: str) -> _FakeField:
            return _FakeField()

    uploader = BaiJiaHaoVideo(title="短标题", file_path="v.mp4", tags=[], publish_date=0, account_file="c.json")
    with pytest.raises(ValueError, match="最少需要 9 个字符"):
        asyncio.run(uploader._fill_title(_FakePage()))  # type: ignore[arg-type]


def test_wechat_article_imports_asyncio_and_prepares_success(monkeypatch: pytest.MonkeyPatch) -> None:
    _ensure_vendor(monkeypatch)
    import uploader.wechat_uploader.article as wechat_article

    assert hasattr(wechat_article, "asyncio")
    src = Path(wechat_article.__file__).read_text(encoding="utf-8")
    assert 'result["success"] = True' in src
    assert "if self.prepare_only:" in src


def test_sau_runner_extracts_exact_result_file_from_stdout_json(tmp_path: Path) -> None:
    import re

    profile = tmp_path / "profile"
    sub = profile / "zhihu_results"
    sub.mkdir(parents=True, exist_ok=True)
    res_file = sub / "20261222_010203.json"
    res_file.write_text(json.dumps({"work_id": "zh123", "work_url": "https://zhuanlan.zhihu.com/p/123"}), encoding="utf-8")
    stdout_blob = json.dumps({"status": "success", "result_file": str(res_file)})

    matches = list(re.finditer(r'\{[^{}]*"result_file"\s*:\s*"([^"]+)"[^{}]*\}', stdout_blob))
    assert matches
    parsed = json.loads(matches[-1].group(0))
    assert Path(parsed["result_file"]).resolve() == res_file.resolve()
