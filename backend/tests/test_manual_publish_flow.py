"""手动发布在后台的流转：默认值、让出位置、统一提醒、前移窗口、风控识别和确认。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from sadou.account_locks import AccountLockManager
from sadou.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sadou.adapters.native_api import NativeApiAdapter
from sadou.client import DaemonClientError, ensure_within_limits
from sadou.db import Database
from sadou.events import EventBus
from sadou.protocol import (
    RunnerEvent,
    RunnerRequest,
    make_commit_point_event,
    make_error_event,
    make_progress_event,
    make_waiting_human_event,
)
from sadou.risk_signals import clean_risk_signal, detect_risk_signal
from sadou.scheduler import JobScheduler
from sadou.service import ControlPlaneService
from sadou.services.common import resolve_commit_mode


@pytest.mark.parametrize(
    ("platform", "payload", "expected"),
    [
        ("douyin", {}, "manual"),
        ("douyin", {"commit_mode": "auto"}, "auto"),
        ("wechat", {"commit_mode": "auto"}, "manual"),
        ("douyin", {"dry_run": True}, "auto"),
        ("tencent", {"save_draft": True}, "auto"),
    ],
)
def test_commit_mode_defaults_to_manual(platform: str, payload: dict, expected: str) -> None:
    assert resolve_commit_mode(platform, payload) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("投稿过于频繁，请稍后再试", "rate_limited"),
        ("您的账号存在异常，暂时无法发布", "account_restricted"),
        ("请完成滑块验证", "captcha"),
        ("请输入短信验证码", "sms_code"),
        ("内容违规，未通过审核", "content_rejected"),
        ("网络连接超时", None),
        ("找不到标题输入框", None),
        ("", None),
    ],
)
def test_detect_risk_signal(text: str, expected: str | None) -> None:
    assert detect_risk_signal(text) == expected


def test_clean_risk_signal_drops_anything_off_the_list() -> None:
    assert clean_risk_signal("no_views") == "no_views"
    assert clean_risk_signal("我的账号 abc 被封了") is None


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The scheduler looks up the browser setting in the app's data folder; never use the real one."""
    monkeypatch.setenv("SADOU_HOME", str(tmp_path / "home"))


class _FillAdapter(EngineAdapter):
    """填好内容后等“用户”点击；控制文件里的 focus / confirm 会被记下来。"""

    name = "fill"
    supported_platforms = frozenset({"douyin", "kuaishou", "tencent", "bilibili"})

    def __init__(self, before: list[RunnerEvent] | None = None) -> None:
        self.clicks: dict[str, asyncio.Event] = {}
        self.started: list[str] = []
        self.requests: dict[str, RunnerRequest] = {}
        self.before = before or []

    def click(self, job_id: str) -> None:
        self.clicks[job_id].set()

    def control(self, job_id: str) -> dict[str, Any]:
        return json.loads(Path(self.requests[job_id].control_path or "").read_text(encoding="utf-8"))

    async def run(
        self, request: RunnerRequest, on_event: EventCallback, *, cancel_event: asyncio.Event | None = None
    ) -> RunnerResult:
        self.started.append(request.job_id)
        self.requests[request.job_id] = request
        self.clicks[request.job_id] = asyncio.Event()
        for event in self.before:
            await on_event(event)
        await on_event(make_waiting_human_event(reason="confirm_publish", message="填好了"))
        while not self.clicks[request.job_id].is_set():
            if cancel_event is not None and cancel_event.is_set():
                return RunnerResult(exit_code=1, cancelled=True)
            await asyncio.sleep(0.02)
        await on_event(make_commit_point_event("用户点了发布"))
        await on_event(RunnerEvent(event="receipt", status="success", work_id=f"w_{request.job_id}"))
        return RunnerResult(exit_code=0, saw_commit_point=True, saw_receipt=True)


class _ErrorAdapter(EngineAdapter):
    name = "error"
    supported_platforms = frozenset({"douyin"})

    def __init__(self, message: str) -> None:
        self.message = message
        self.runs = 0

    async def run(
        self, request: RunnerRequest, on_event: EventCallback, *, cancel_event: asyncio.Event | None = None
    ) -> RunnerResult:
        self.runs += 1
        await on_event(make_error_event("platform_risk", self.message))
        return RunnerResult(exit_code=1, saw_error=True)


class _Notifier:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def notify(self, kind: str, **kwargs: Any) -> None:
        self.sent.append({"kind": kind, **kwargs})


async def _until(cond: Callable[[], bool], seconds: float = 6.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("等待超时")


def _with_scheduler(tmp_path: Path, adapter: EngineAdapter, body: Any, **kwargs: Any) -> None:
    async def _run() -> None:
        db = Database(tmp_path / "state.db")
        db.init_schema()
        svc = ControlPlaneService(db, tmp_path / "profiles")
        notifier = _Notifier()
        scheduler = JobScheduler(
            service=svc, adapter=adapter, event_bus=EventBus(), poll_interval=0.02, account_locks=AccountLockManager(),
            check_media_exists=False, notifier=notifier, **kwargs,
        )
        try:
            await body(svc, scheduler, notifier)
        finally:
            await scheduler.stop()
            db.close()

    asyncio.run(_run())


def _batch(svc: ControlPlaneService, platforms: list[str], **payload: Any) -> list[str]:
    spec = []
    for i, platform in enumerate(platforms):
        acc = svc.create_account(platform, f"{platform}{i}", account_id=f"acc_{i}")
        spec.append({"account_id": acc["id"], "payload": {"title": "标题", **payload}})
    batch = svc.create_batch_with_jobs(
        title_hint="t", video_path="/tmp/v.mp4", video_sha256="sha", jobs_spec=spec
    )
    return [j["id"] for j in batch["jobs"]]


def test_same_platform_accounts_fill_one_after_another_then_one_reminder(tmp_path: Path) -> None:
    adapter = _FillAdapter()

    async def body(svc: Any, scheduler: JobScheduler, notifier: _Notifier) -> None:
        ids = _batch(svc, ["douyin", "douyin", "douyin"])
        scheduler.start()
        # 前一个只等点击时，后一个账号就能开始填，不用等用户回来
        await _until(lambda: len(scheduler.waiting_job_ids()) == 3)
        await asyncio.sleep(0.1)
        for jid in ids:
            job = svc.get_job(jid)
            assert job["status"] == "waiting_human"
            assert job["clicked_publish"] is False
            assert job["payload"]["waiting"]["reason"] == "confirm_publish"
            assert adapter.requests[jid].commit_mode == "manual"
            assert adapter.requests[jid].headless is False
            assert adapter.requests[jid].human_input is True
        assert [n["title"] for n in notifier.sent] == ["3 个账号都填好了"]

        first = scheduler.focus_next_waiting()
        assert first == adapter.started[0]
        assert "focus" in adapter.control(first)
        second = adapter.started[1]
        assert "focus" not in adapter.control(second)
        adapter.click(first)
        await _until(lambda: svc.get_job(first)["status"] == "success")
        # 点完一个，下一个窗口自动到前面
        await _until(lambda: "focus" in adapter.control(second))
        for jid in adapter.started[1:]:
            adapter.click(jid)
        await _until(lambda: all(svc.get_job(j)["status"] == "success" for j in ids))
        assert scheduler.waiting_job_ids() == []

    _with_scheduler(tmp_path, adapter, body)


def test_stops_opening_windows_when_too_many_are_waiting(tmp_path: Path) -> None:
    adapter = _FillAdapter()

    async def body(svc: Any, scheduler: JobScheduler, _n: _Notifier) -> None:
        _batch(svc, ["douyin", "douyin", "douyin"])
        scheduler.start()
        await _until(lambda: len(scheduler.waiting_job_ids()) == 2)
        await asyncio.sleep(0.3)
        assert len(adapter.started) == 2
        adapter.click(adapter.started[0])
        await _until(lambda: len(adapter.started) == 3)
        for jid in adapter.started[1:]:
            adapter.click(jid)

    _with_scheduler(tmp_path, adapter, body, max_waiting_windows=2)


def test_same_account_waits_for_its_own_window_to_be_done(tmp_path: Path) -> None:
    """同一个账号的浏览器资料夹只能开一个窗口：前一条没点完，后一条先不开始。"""
    adapter = _FillAdapter()

    async def body(svc: Any, scheduler: JobScheduler, _n: _Notifier) -> None:
        acc = svc.create_account("douyin", "A", account_id="acc_a")
        for i in range(2):
            svc.create_batch_with_jobs(
                title_hint=f"t{i}", video_path=f"/tmp/{i}.mp4", video_sha256=f"sha{i}",
                jobs_spec=[{"account_id": acc["id"], "payload": {"title": f"t{i}"}}],
            )
        scheduler.start()
        await _until(lambda: len(scheduler.waiting_job_ids()) == 1)
        await asyncio.sleep(0.3)
        assert len(adapter.started) == 1
        adapter.click(adapter.started[0])
        await _until(lambda: len(adapter.started) == 2)
        adapter.click(adapter.started[1])
        await _until(lambda: all(svc.get_job(j)["status"] == "success" for j in adapter.started))

    _with_scheduler(tmp_path, adapter, body)


def test_sms_check_reminds_at_once_and_resumes(tmp_path: Path) -> None:
    adapter = _FillAdapter(
        before=[
            make_waiting_human_event(reason="sms_code", message="抖音要短信验证码"),
            make_progress_event(95, "verifying"),
        ]
    )

    async def body(svc: Any, scheduler: JobScheduler, notifier: _Notifier) -> None:
        (jid,) = _batch(svc, ["douyin"])
        scheduler.start()
        await _until(lambda: scheduler.waiting_job_ids() == [jid])
        await _until(lambda: len(notifier.sent) == 2)
        assert notifier.sent[0]["title"] == "要输入短信验证码"
        assert svc.get_job(jid)["payload"]["risk_signal"] == "sms_code"
        adapter.click(jid)
        await _until(lambda: svc.get_job(jid)["status"] == "success")

    _with_scheduler(tmp_path, adapter, body)


def test_too_frequent_pauses_only_that_accounts_queue(tmp_path: Path) -> None:
    adapter = _ErrorAdapter("投稿过于频繁，请稍后再试")

    async def body(svc: Any, scheduler: JobScheduler, _n: _Notifier) -> None:
        acc = svc.create_account("douyin", "A", account_id="acc_a")
        ids = []
        for i in range(2):
            batch = svc.create_batch_with_jobs(
                title_hint=f"t{i}", video_path=f"/tmp/{i}.mp4", video_sha256=f"sha{i}",
                jobs_spec=[{"account_id": acc["id"], "payload": {"title": f"t{i}", "commit_mode": "auto"}}],
            )
            ids.append(batch["jobs"][0]["id"])
        scheduler.start()
        await _until(lambda: svc.get_job(ids[0])["status"] == "failed")
        await asyncio.sleep(0.4)
        assert svc.get_job(ids[0])["payload"]["risk_signal"] == "rate_limited"
        assert adapter.runs == 1
        assert svc.get_job(ids[1])["status"] not in {"running", "failed", "success"}

    _with_scheduler(tmp_path, adapter, body)


def test_queue_keeps_creation_order_when_times_are_equal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Windows clock can give several new jobs the same time; their random ids must not decide the order."""
    monkeypatch.setattr("sadou.services.publishing._utc_now", lambda: "2026-01-01T00:00:00+00:00")
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    try:
        acc = svc.create_account("douyin", "A", account_id="acc_a")
        created = []
        for i in range(8):
            batch = svc.create_batch_with_jobs(
                title_hint=f"t{i}", video_path=f"/tmp/{i}.mp4", video_sha256=f"sha{i}",
                jobs_spec=[{"account_id": acc["id"], "payload": {"title": f"t{i}"}}],
            )
            created.append(batch["jobs"][0]["id"])
        assert [j["id"] for j in svc.list_jobs()] == created
    finally:
        db.close()


def test_invalid_commit_mode_is_refused(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    with pytest.raises(ValueError):
        _batch(svc, ["douyin"], commit_mode="robot")
    db.close()


@pytest.mark.parametrize("confirm", [True, False])
def test_api_platform_publishes_only_after_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, confirm: bool
) -> None:
    prof = tmp_path / "xprof"
    prof.mkdir()
    (prof / "x_credentials.json").write_text(json.dumps({"oauth2_access_token": "tok"}), encoding="utf-8")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"mp4")
    control = tmp_path / "control.json"
    control.write_text("{}", encoding="utf-8")
    tweets: list[int] = []
    fake_x = SimpleNamespace(
        load_x_credentials=lambda _p: {"oauth2_access_token": "tok"},
        resolve_x_auth=lambda _c: {"write_mode": "oauth2"},
        upload_video=lambda *_a, **_kw: "media_1",
        compose_tweet_text=lambda t, d, tags: t,
        create_tweet=lambda *_a, **_kw: (tweets.append(1), {"tweet_id": "tw", "url": "https://x.com/u/status/1"})[1],
        refresh_oauth2_token=lambda *_a, **_kw: {},
    )
    monkeypatch.setattr("sadou.adapters.native_api.load_engine_module", lambda _name: fake_x)
    names: list[str] = []

    async def _collect(evt: RunnerEvent) -> None:
        names.append(evt.event)
        if evt.event == "waiting_human":
            assert evt.reason == "confirm_publish_app"
            assert tweets == []
            if confirm:
                control.write_text('{"confirm": true}', encoding="utf-8")

    asyncio.run(
        NativeApiAdapter().run(
            RunnerRequest(
                action="publish_video", platform="x", profile_dir=str(prof), video_path=str(video),
                title="Hi", commit_mode="manual", control_path=str(control),
                manual_wait_seconds=10 if confirm else 1,
            ),
            _collect,
        )
    )
    assert "waiting_human" in names
    if confirm:
        assert tweets == [1]
        assert names.index("waiting_human") < names.index("commit_point") < names.index("receipt")
    else:
        assert tweets == []
        assert "commit_point" not in names and "error" in names


def test_over_limit_needs_an_explicit_yes(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    (jid,) = _batch(svc, ["douyin"])
    now_payload = {"account_ids": ["acc_0"], "content_type": "video"}

    class _Client:
        def __init__(self, limits: list[str]) -> None:
            self.limits = limits

        def validate_batch(self, _plan: dict) -> dict:
            result = svc.validate_batch_preflight(check_file_exists=False, title="标题", account_ids=["acc_0"])
            assert result["accounts"][0]["limit_warnings"] == []
            result["accounts"][0]["limit_warnings"] = self.limits
            return result

    ensure_within_limits(_Client([]), now_payload, confirmed=False)  # type: ignore[arg-type]
    over = _Client(["距上次发布不足建议间隔 30 分钟，注意平台风控"])
    with pytest.raises(DaemonClientError, match="confirm-over-limit"):
        ensure_within_limits(over, now_payload, confirmed=False)  # type: ignore[arg-type]
    ensure_within_limits(over, now_payload, confirmed=True)  # type: ignore[arg-type]
    db.close()
