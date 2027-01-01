"""自动发布不打扰：窗口收到后面、要验证时到前面、后台窗口占住账号时提醒。"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sadou.account_locks import AccountLockManager
from sadou.browser_sessions import _has_live_bound_sessions
from sadou.events import EventBus
from sadou.protocol import RunnerRequest
from sadou.scheduler import JobScheduler
from sadou.upstream_bridge import VENDORED_SAU_DIR, _build_env
from test_manual_publish_browser import _CHROME, _names, _page, _until as _until_async, vendor  # noqa: F401
from test_manual_publish_flow import _batch, _FillAdapter, _Notifier, _own_home, _until, _with_scheduler  # noqa: F401


@pytest.mark.parametrize(
    ("commit_mode", "show", "quiet"),
    [("auto", None, True), ("auto", True, False), ("auto", False, True), ("manual", None, False)],
)
def test_only_auto_posts_are_tucked_away(
    tmp_path: Path, commit_mode: str, show: bool | None, quiet: bool
) -> None:
    adapter = _FillAdapter()

    async def body(svc: Any, scheduler: JobScheduler, _n: _Notifier) -> None:
        if show is not None:
            svc.set_kv("publish.show_window", show)
        (jid,) = _batch(svc, ["douyin"], commit_mode=commit_mode)
        scheduler.start()
        await _until(lambda: jid in adapter.requests)
        request = adapter.requests[jid]
        # 一直是正常窗口，不是 headless，遇到验证才能交给用户
        assert (request.headless, request.quiet_window) == (False, quiet)
        adapter.click(jid)
        await _until(lambda: svc.get_job(jid)["status"] == "success")

    _with_scheduler(tmp_path, adapter, body)


def test_bridge_passes_quiet_window_for_posts_only(tmp_path: Path) -> None:
    def env(**kw: Any) -> str:
        base = {"platform": "douyin", "profile_dir": str(tmp_path / "p"), "headless": False, "quiet_window": True}
        req = RunnerRequest(**{**base, **kw})
        return _build_env(req, platform="douyin", headless=req.headless)["SAU_QUIET_WINDOW"]

    assert env(action="publish_video") == "1"
    assert env(action="publish_video", headless=True) == "0"
    assert env(action="login_account") == "0"


def _blocked_scheduler(tmp_path: Path, body: Any) -> None:
    async def wrapped(svc: Any, scheduler: JobScheduler, notifier: _Notifier) -> None:
        clock = SimpleNamespace(now=datetime.now(timezone.utc))
        scheduler._clock = lambda: clock.now
        await body(svc, scheduler, notifier, clock)

    _with_scheduler(tmp_path, _FillAdapter(), wrapped)


def _open_backend(svc: Any, scheduler: JobScheduler) -> Any:
    acc = svc.get_account("acc_0")
    return scheduler._account_locks.try_acquire(
        acc["profile_dir"], account_id="acc_0", owner_kind="manual_browser", owner_id="b1", label="浏览器查看/操作"
    )


def test_open_backend_window_is_reported_until_closed(tmp_path: Path) -> None:
    async def body(svc: Any, scheduler: JobScheduler, notifier: _Notifier, _clock: Any) -> None:
        (jid,) = _batch(svc, ["douyin"])
        assert scheduler.blocked_posts() == []
        lease = _open_backend(svc, scheduler)
        scheduler.start()
        await _until(lambda: len(notifier.sent) == 1)
        await asyncio.sleep(0.15)
        assert [n["title"] for n in notifier.sent] == ["抖音的后台窗口还开着"]  # 只提醒一次
        (item,) = scheduler.blocked_posts()
        assert (item["job_id"], item["overdue"], item["deadline"]) == (jid, True, None)
        assert svc.get_job(jid)["status"] == "queued"
        scheduler._account_locks.release(lease)
        # 关掉后自动开始
        await _until(lambda: scheduler.waiting_job_ids() == [jid])
        assert scheduler.blocked_posts() == []
        scheduler.adapter.click(jid)
        await _until(lambda: svc.get_job(jid)["status"] == "success")

    _blocked_scheduler(tmp_path, body)


def test_local_schedule_warns_ten_minutes_before_and_when_due(tmp_path: Path) -> None:
    async def body(svc: Any, scheduler: JobScheduler, notifier: _Notifier, clock: Any) -> None:
        due = (clock.now + timedelta(hours=3)).replace(microsecond=0)
        _batch(svc, ["douyin"], publish_mode="scheduled", scheduled_at=due.isoformat(), schedule_strategy="local")
        _open_backend(svc, scheduler)
        clock.now = due - timedelta(minutes=11)
        assert scheduler.blocked_posts() == []
        clock.now = due - timedelta(minutes=9)
        scheduler._maybe_notify_blocked()
        (item,) = scheduler.blocked_posts()
        assert item["overdue"] is False
        clock.now = due + timedelta(minutes=1)
        scheduler._maybe_notify_blocked()
        (item,) = scheduler.blocked_posts()
        assert item["overdue"] is True
        assert datetime.fromisoformat(item["deadline"]) == due + timedelta(minutes=15)
        assert len(notifier.sent) == 2

    _blocked_scheduler(tmp_path, body)


def _bound_db(profile: Path, rows: int) -> Path:
    path = profile / "Default" / "Device Bound Sessions"
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE dbsc_session_tbl (key TEXT PRIMARY KEY, proto BLOB)")
    conn.executemany("INSERT INTO dbsc_session_tbl VALUES (?, x'00')", [(f"https://s{i}.com",) for i in range(rows)])
    conn.commit()
    conn.close()
    return path


def test_bound_login_needs_a_record_not_just_the_file(tmp_path: Path) -> None:
    assert _has_live_bound_sessions(tmp_path / "none") is False
    _bound_db(tmp_path / "empty", 0)
    assert _has_live_bound_sessions(tmp_path / "empty") is False
    _bound_db(tmp_path / "bound", 1)
    assert _has_live_bound_sessions(tmp_path / "bound") is True
    _bound_db(tmp_path / "broken", 0).write_bytes(b"not a database, cannot be read at all")
    assert _has_live_bound_sessions(tmp_path / "broken") is True


@pytest.mark.parametrize("synced", [False, True])
def test_posting_picks_up_login_refreshed_in_the_shared_chrome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, synced: bool
) -> None:
    monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))
    from utils import browser_hook

    profile = tmp_path / "acc" / "browser_profile"
    _bound_db(profile, 0)
    seed = tmp_path / "acc" / "storage_state.json"
    seed.write_text(json.dumps({"cookies": [{"name": "sid", "value": "new", "domain": ".douyin.com"}]}), "utf-8")
    marker = profile / browser_hook._PersistentBrowserProxy._MIGRATION_MARKER
    marker.write_text('{"status": "migrated"}', encoding="utf-8")
    past = marker.stat().st_mtime - 100
    os.utime(marker, (past, past))
    if synced:
        (tmp_path / "acc" / ".sau_hub_cookies_synced").write_text("1", encoding="utf-8")
    added: list[Any] = []

    class _Ctx:
        async def cookies(self) -> list[dict[str, str]]:
            return [{"name": "sid", "value": "old", "domain": ".douyin.com"}]

        async def add_cookies(self, items: list[Any]) -> None:
            added.extend(items)

    proxy = browser_hook._PersistentBrowserProxy(
        browser_type=None, orig_launch=None, orig_launch_persistent=None, norm_dir=str(profile), launch_kwargs={}
    )
    asyncio.run(proxy._maybe_migrate_seed_cookies(_Ctx(), str(seed)))
    assert [c["value"] for c in added] == (["new"] if synced else [])


_CAPTCHA = """<!doctype html><meta charset=utf-8><p>安全验证说明</p><div class=modal style="display:none;width:300px;height:200px">
<h3>请完成安全验证</h3></div><script>window.show = (on) => document.querySelector('.modal').style.display = on ? 'block' : 'none'</script>"""


@pytest.mark.skipif(_CHROME is None, reason="没有可用的 Chrome")
def test_platform_check_is_handed_to_the_user(
    vendor: list, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    async def run() -> None:
        from utils import check_watch, manual_publish

        monkeypatch.setenv("SAU_COMMIT_MODE", "auto")
        monkeypatch.setenv("SAU_LOG_ACTION", "publish_video")
        monkeypatch.setattr(check_watch, "_POLL_SECONDS", 0.1)
        fronts: list[Any] = []

        async def _front(page: Any) -> None:
            fronts.append(page)

        monkeypatch.setattr(manual_publish, "bring_window_to_front", _front)
        async with _page(html=_CAPTCHA) as page:
            task = check_watch.start(page.context)
            assert task is not None
            await asyncio.sleep(0.5)
            assert vendor == []  # 页面里只是提到“安全验证”，不算
            await page.evaluate("() => window.show(true)", isolated_context=False)
            await _until_async(lambda: "waiting_human" in _names(vendor))
            await _until_async(lambda: manual_publish.is_user_check_active() and fronts == [page])
            await page.evaluate("() => window.show(false)", isolated_context=False)
            await _until_async(lambda: _names(vendor) == ["waiting_human", "progress"])
            assert not manual_publish.is_user_check_active()
            task.cancel()

    asyncio.run(run())


_REAL = Path(__file__).with_name("quiet_window_real.py")


@pytest.mark.skipif(
    _CHROME is None
    or not os.environ.get("CI")
    or (sys.platform.startswith("linux") and not os.environ.get("DISPLAY")),
    reason="会真的打开窗口，只在 CI 的 macOS / Windows 上跑",
)
def test_real_window_stays_out_of_the_way(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, str(_REAL), str(VENDORED_SAU_DIR), str(_CHROME), str(tmp_path / "browser_profile")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False,
    )
    print(done.stdout, done.stderr[-3000:])
    assert done.returncode == 0, done.stdout + done.stderr[-3000:]
