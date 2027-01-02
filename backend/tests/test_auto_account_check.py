from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sadou.adapters.base import RunnerResult
from sadou.auto_check import AccountChecks, AutoAccountChecker
from sadou.db import Database
from sadou.events import EventBus
from sadou.protocol import RunnerRequest, make_error_event, make_receipt_event
from sadou.runner.engine_exec import _classify_login_check
from sadou.service import ControlPlaneService
from sadou.state_machine import JobStatus
from test_auth_auto_recovery import _make_app, _ScriptedAdapter

OK = SimpleNamespace(ok=True, health_status="ok", inconclusive=False, message="")
EXPIRED = SimpleNamespace(ok=False, health_status="auth_required", inconclusive=False, message="")
UNCLEAR = SimpleNamespace(ok=False, health_status="ok", inconclusive=True, message="")


class _World:
    def __init__(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "state.db")
        db.init_schema()
        self.svc = ControlPlaneService(db, tmp_path / "profiles")
        self.now = datetime.now(timezone.utc)
        self.results: dict[str, Any] = {}
        self.calls: list[tuple[str, bool]] = []
        self.notices: list[dict[str, Any]] = []
        self.posting = False
        app = SimpleNamespace(state=SimpleNamespace(service=self.svc, event_bus=EventBus()))
        self.checker = AutoAccountChecker(
            service=self.svc,
            checks=AccountChecks(app, check=self._check),
            notifier=SimpleNamespace(notify=lambda kind, **kw: self.notices.append(kw)),
            posting_busy=lambda: self.posting,
            clock=lambda: self.now,
            rng=random.Random(1),
        )

    async def _check(self, _app: Any, account_id: str, *, online: bool, apply_failure: bool) -> Any:
        assert online
        self.calls.append((account_id, apply_failure))
        result = self.results.get(account_id, OK)
        if result.ok:
            self._seen(account_id, self.now, ok=True)
        elif not result.inconclusive and apply_failure:
            self.svc.update_account_health(account_id, "auth_required")
            self._seen(account_id, self.now)
        return result

    def _seen(self, account_id: str, when: datetime, *, ok: bool = False) -> None:
        with self.svc.db.transaction() as conn:
            conn.execute("UPDATE accounts SET last_checked_at = ? WHERE id = ?", (when.isoformat(), account_id))
            if ok:
                conn.execute("UPDATE accounts SET last_ok_at = ? WHERE id = ?", (when.isoformat(), account_id))

    def account(self, platform: str, hours_ago: float) -> str:
        acc = self.svc.create_account(platform, f"{platform}号")
        self.svc.update_account_health(acc["id"], "ok", mark_ok=True)
        self._seen(acc["id"], self.now - timedelta(hours=hours_ago), ok=True)
        return acc["id"]

    def run(self, minutes: float) -> list[str]:
        before = len(self.calls)

        async def _go() -> None:
            end = self.now + timedelta(minutes=minutes)
            while self.now < end:
                await self.checker.tick()
                self.now += timedelta(seconds=30)

        asyncio.run(_go())
        return [c[0] for c in self.calls[before:]]


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


def test_each_account_is_checked_once_a_day_and_spaced_out(world: _World) -> None:
    ids = {world.account(p, 30) for p in ("weibo", "douyin", "tencent")}
    never = world.svc.create_account("zhihu", "没登录过")["id"]
    hidden = world.account("xiaohongshu", 30)
    assert len(world.run(2)) == 1
    assert world.run(2 * 60).__len__() == 2
    assert {c[0] for c in world.calls} == ids
    assert world.run(20 * 60) == []
    assert never not in ids and hidden not in {c[0] for c in world.calls}
    assert sorted(world.run(5 * 60)) == sorted(ids)
    assert world.notices == []


def test_recent_success_such_as_a_post_skips_the_daily_check(world: _World) -> None:
    world.account("weibo", 5)
    assert world.run(60) == []


def test_waits_while_posts_are_being_filled_in(world: _World) -> None:
    world.account("weibo", 30)
    world.posting = True
    assert world.run(60) == []
    world.posting = False
    assert len(world.run(5)) == 1


def test_failure_is_confirmed_before_the_account_is_marked_and_reported_once(world: _World) -> None:
    weibo, douyin = world.account("weibo", 30), world.account("douyin", 29)
    world.results = {weibo: EXPIRED, douyin: EXPIRED}
    world.run(8)
    assert world.calls[0] == (weibo, False)
    assert world.svc.get_account(weibo)["health_status"] == "ok"
    assert world.notices == []
    world.run(50)
    assert {world.svc.get_account(i)["health_status"] for i in (weibo, douyin)} == {"auth_required"}
    assert len(world.notices) == 1
    assert "2 个账号" in world.notices[0]["title"]
    world.run(3 * 24 * 60)
    assert len(world.notices) == 1


def test_second_look_that_passes_stays_silent(world: _World) -> None:
    weibo = world.account("weibo", 30)
    world.results = {weibo: EXPIRED}
    world.run(3)
    world.results = {}
    world.run(30)
    assert [c[1] for c in world.calls] == [False, True]
    assert world.svc.get_account(weibo)["health_status"] == "ok"
    assert world.notices == []


def test_page_that_does_not_open_changes_nothing_and_is_tried_later(world: _World) -> None:
    weibo = world.account("weibo", 30)
    world.results = {weibo: UNCLEAR}
    assert len(world.run(55)) == 1
    assert len(world.run(60)) == 1
    assert world.svc.get_account(weibo)["health_status"] == "ok"
    assert world.notices == []


def test_checks_again_before_a_scheduled_post(world: _World, tmp_path: Path) -> None:
    video = tmp_path / "v.mp4"
    video.write_bytes(b"mp4")
    old, fresh = world.account("weibo", 13), world.account("douyin", 3)
    world.svc.create_batch_with_jobs(
        title_hint="定时",
        video_path=str(video),
        video_sha256="a" * 64,
        scheduled_at=(world.now + timedelta(hours=3)).isoformat(),
        jobs_spec=[{"account_id": i, "payload": {"title": "T"}} for i in (old, fresh)],
        initial_status=JobStatus.QUEUED,
    )
    assert world.run(55) == []
    assert world.run(60) == [old]


def test_same_platform_is_one_by_one_and_total_is_capped(tmp_path: Path) -> None:
    running: list[str] = []
    peak = 0

    async def _check(_app: Any, account_id: str, **_kw: Any) -> Any:
        nonlocal peak
        platform = account_id.split("-")[0]
        assert platform not in running
        running.append(platform)
        peak = max(peak, len(running))
        await asyncio.sleep(0.01)
        running.remove(platform)
        if account_id == "p1-0":
            raise ValueError("该账号正在使用")
        return OK

    svc = SimpleNamespace(get_account=lambda i: {"id": i, "platform": i.split("-")[0], "health_status": "ok"})
    app = SimpleNamespace(state=SimpleNamespace(service=svc, event_bus=EventBus()))
    ids = [f"p{p}-{n}" for p in range(10) for n in range(2)]
    items = asyncio.run(AccountChecks(app, check=_check).check_many(ids + ids[:1]))
    assert peak == 6
    assert [i["account_id"] for i in items] == ids
    assert [i["account_id"] for i in items if not i["ok"]] == ["p1-0"]


def test_check_many_keeps_status_when_the_page_did_not_open(tmp_path: Path) -> None:
    async def _handler(req: RunnerRequest, on_event: Any, _idx: int) -> RunnerResult:
        code = {"weibo": "network", "kuaishou": "engine_bug", "alipay": "auth_required"}.get(req.platform)
        if code:
            await on_event(make_error_event(code, "说明"))
            return RunnerResult(exit_code=1, saw_error=True)
        await on_event(make_receipt_event("success", message="ok"))
        return RunnerResult(exit_code=0, saw_receipt=True)

    adapter = _ScriptedAdapter(_handler)
    client, headers = _make_app(tmp_path, adapter)
    with client:
        client.app.state.adapter = adapter
        svc = client.app.state.service
        ids = {}
        for platform in ("weibo", "kuaishou", "alipay", "douyin"):
            acc = svc.create_account(platform, platform)
            svc.update_account_health(acc["id"], "ok", mark_ok=True)
            ids[platform] = acc["id"]
        resp = client.post("/api/v1/accounts/check-many", headers=headers, json={"account_ids": list(ids.values())})
        assert resp.status_code == 200
        items = {i["account_id"]: i for i in resp.json()["items"]}
        for platform in ("weibo", "kuaishou"):
            assert items[ids[platform]]["inconclusive"] is True
            assert svc.get_account(ids[platform])["health_status"] == "ok"
        assert items[ids["alipay"]]["inconclusive"] is False
        assert svc.get_account(ids["alipay"])["health_status"] == "auth_required"
        assert items[ids["douyin"]]["ok"] is True


def test_login_check_output_is_told_apart() -> None:
    unclear = ["WARNING: 按失效处理", "[login-check] inconclusive: net::ERR_NAME_NOT_RESOLVED", "invalid"]
    assert _classify_login_check(unclear, "engine_bug", "x")[0] == "network"
    assert _classify_login_check(["INFO: cookie 已失效", "invalid"], "engine_bug", "x")[0] == "auth_required"
    assert _classify_login_check(["boom"], "engine_bug", "x") == ("engine_bug", "x")
