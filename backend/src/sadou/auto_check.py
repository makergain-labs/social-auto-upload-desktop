"""账号登录检测的并发安排，以及后台自动检测。"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from sadou.account_locks import AccountBusyError
from sadou.policies import get_platform_policy
from sadou.services.common import _parse_iso_utc_safe, resolve_job_scheduled_at
from sadou.state_machine import JobStatus, NotFoundError

logger = logging.getLogger(__name__)

# 实测 4 核电脑同时查 14 个会把失效账号误判成正常，6 个没有
MAX_PARALLEL_CHECKS = 6
# 小红书在软件里不可用，不去访问它
SKIPPED_PLATFORMS = frozenset({"xiaohongshu"})

DAILY_INTERVAL = timedelta(hours=24)
BEFORE_POST = timedelta(hours=2)
RECENT_ENOUGH = timedelta(hours=12)
INCONCLUSIVE_RETRY = timedelta(hours=1)
NOTIFY_MAX_WAIT = timedelta(minutes=30)


class AccountChecks:
    """不同平台同时查，同一个平台同一时间只查一个账号。"""

    def __init__(
        self,
        app: Any,
        *,
        check: Callable[..., Any] | None = None,
        max_parallel: int = MAX_PARALLEL_CHECKS,
    ) -> None:
        self._app = app
        self._check = check
        self._slots = asyncio.Semaphore(max_parallel)
        self._platform_locks: dict[str, asyncio.Lock] = {}
        self._running = 0

    @property
    def busy(self) -> bool:
        return self._running > 0

    async def check_one(self, account: dict[str, Any], *, apply_failure: bool = True) -> Any:
        check = self._check
        if check is None:
            from sadou.routers.accounts import run_account_check as check
        lock = self._platform_locks.setdefault(str(account["platform"]).lower(), asyncio.Lock())
        self._running += 1
        try:
            async with lock, self._slots:
                return await check(self._app, account["id"], online=True, apply_failure=apply_failure)
        finally:
            self._running -= 1

    async def check_many(self, account_ids: list[str]) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(account_ids))
        bus = self._app.state.event_bus
        done = 0

        async def _one(account_id: str) -> dict[str, Any]:
            nonlocal done
            item = {"account_id": account_id, "ok": False, "health_status": "unknown", "inconclusive": True}
            try:
                account = self._app.state.service.get_account(account_id)
                item["health_status"] = account["health_status"]
                result = await self.check_one(account)
                item.update(
                    ok=result.ok,
                    health_status=result.health_status,
                    inconclusive=result.inconclusive,
                    message=result.message,
                )
            except (AccountBusyError, NotFoundError, ValueError) as exc:
                item["message"] = str(exc)
            except Exception as exc:
                logger.exception("Account check failed for %s", account_id)
                item["message"] = f"检测没有完成：{exc}"
            done += 1
            bus.publish("accounts_check_progress", {"done": done, "total": len(ids)})
            return item

        return list(await asyncio.gather(*(_one(i) for i in ids)))


class AutoAccountChecker:
    """每个账号每天查一次，定时投稿前再确认一次；确认失效才提醒。"""

    def __init__(
        self,
        *,
        service: Any,
        checks: AccountChecks,
        notifier: Any | None = None,
        posting_busy: Callable[[], bool] = lambda: False,
        clock: Callable[[], datetime] | None = None,
        rng: random.Random | None = None,
        initial_delay_seconds: float = 120.0,
        poll_seconds: float = 30.0,
    ) -> None:
        self._service = service
        self._checks = checks
        self._notifier = notifier
        self._posting_busy = posting_busy
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._rng = rng or random.Random()
        self._initial_delay = initial_delay_seconds
        self._poll = poll_seconds
        self._task: asyncio.Task[None] | None = None
        self._next_daily_at: datetime | None = None
        # 第一次没通过的账号 -> 什么时候再确认
        self._confirm_at: dict[str, datetime] = {}
        # 没查清或正在被使用的账号 -> 什么时候再试
        self._retry_at: dict[str, datetime] = {}
        self._expired: list[dict[str, Any]] = []
        self._expired_since: datetime | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="sau-auto-account-check")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _run(self) -> None:
        await asyncio.sleep(self._initial_delay)
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("Automatic account check failed")
            await asyncio.sleep(self._poll)

    async def tick(self) -> str | None:
        """最多查一个账号，返回查了谁。"""
        account = None
        if not self._checks.busy and not self._posting_busy():
            account = self._pick(self._clock())
        if account is not None:
            await self._check(account)
        await self._maybe_notify()
        return account["id"] if account else None

    def _pick(self, now: datetime) -> dict[str, Any] | None:
        accounts = {
            a["id"]: a
            for a in self._service.list_accounts()
            # 从没登录过的账号没有可查的
            if a.get("last_ok_at") and str(a["platform"]).lower() not in SKIPPED_PLATFORMS
        }
        for waiting in (self._confirm_at, self._retry_at):
            for account_id in [i for i in waiting if i not in accounts]:
                del waiting[account_id]

        # 1. 该再确认的。这期间用户自己登录好了就不用查
        for account_id, due in sorted(self._confirm_at.items(), key=lambda kv: kv[1]):
            account = accounts[account_id]
            last_ok = _parse_iso_utc_safe(account["last_ok_at"])
            if account["health_status"] != "ok" or (last_ok and now - last_ok < timedelta(minutes=10)):
                del self._confirm_at[account_id]
            elif due <= now:
                return account

        ready = [
            a
            for i, a in accounts.items()
            if i not in self._confirm_at and self._retry_at.get(i, now) <= now
        ]
        # 2. 快到定时投稿的
        soon = self._accounts_posting_soon(now)
        for account in ready:
            if account["id"] in soon and account["health_status"] == "ok":
                if self._older_than(account["last_ok_at"], RECENT_ENOUGH, now):
                    return account

        # 3. 每天一次，隔几分钟查一个
        if self._next_daily_at is not None and now < self._next_daily_at:
            return None
        stale = [a for a in ready if self._older_than(self._last_seen(a), DAILY_INTERVAL, now)]
        if not stale:
            return None
        self._next_daily_at = now + timedelta(seconds=self._rng.uniform(180, 480))
        return min(stale, key=lambda a: str(self._last_seen(a)))

    @staticmethod
    def _last_seen(account: dict[str, Any]) -> str | None:
        return max(filter(None, (account.get("last_checked_at"), account.get("last_ok_at"))), default=None)

    @staticmethod
    def _older_than(raw: str | None, age: timedelta, now: datetime) -> bool:
        seen = _parse_iso_utc_safe(raw) if raw else None
        return seen is None or now - seen >= age

    def _accounts_posting_soon(self, now: datetime) -> set[str]:
        soon: set[str] = set()
        batches: dict[str, Any] = {}
        for job in self._service.list_jobs(status=JobStatus.QUEUED):
            if job.get("paused"):
                continue
            batch_id = job["batch_id"]
            if batch_id not in batches:
                try:
                    batches[batch_id] = self._service.get_batch(batch_id).get("scheduled_at")
                except NotFoundError:
                    continue
            raw = resolve_job_scheduled_at(job.get("payload") or {}, batches[batch_id])
            due = _parse_iso_utc_safe(raw) if raw else None
            if due is not None and now < due <= now + BEFORE_POST:
                soon.add(job["account_id"])
        return soon

    async def _check(self, account: dict[str, Any]) -> None:
        account_id = account["id"]
        was_ok = account["health_status"] == "ok"
        confirming = account_id in self._confirm_at
        try:
            result = await self._checks.check_one(account, apply_failure=confirming or not was_ok)
        except (AccountBusyError, NotFoundError, ValueError) as exc:
            logger.info("Automatic check skipped for %s: %s", account_id, exc)
            self._postpone(account_id)
            return
        except Exception:
            self._postpone(account_id)
            raise
        if result.inconclusive:
            self._postpone(account_id)
            return
        self._retry_at.pop(account_id, None)
        self._confirm_at.pop(account_id, None)
        if result.ok or not was_ok:
            return
        # 查出登录的是别的账号时，检测会马上停用它，不用再确认
        stopped = self._service.get_account(account_id)["health_status"] == "auth_required"
        if confirming or stopped:
            self._expired.append(account)
            self._expired_since = self._expired_since or self._clock()
        else:
            self._confirm_at[account_id] = self._clock() + timedelta(seconds=self._rng.uniform(600, 1080))

    def _postpone(self, account_id: str) -> None:
        later = self._clock() + INCONCLUSIVE_RETRY
        if account_id in self._confirm_at:
            self._confirm_at[account_id] = later
        else:
            self._retry_at[account_id] = later

    async def _maybe_notify(self) -> None:
        if not self._expired or self._expired_since is None:
            return
        # 还有别的账号等着确认，就等一等，合成一条提醒
        if self._confirm_at and self._clock() - self._expired_since < NOTIFY_MAX_WAIT:
            return
        expired, self._expired, self._expired_since = self._expired, [], None
        still = []
        for account in expired:
            try:
                if self._service.get_account(account["id"])["health_status"] == "auth_required":
                    still.append(account)
            except NotFoundError:
                pass
        if not still or self._notifier is None:
            return
        names = [f"{get_platform_policy(a['platform']).label}「{a['display_name']}」" for a in still]
        if len(names) == 1:
            title, message = f"{names[0]}需要重新登录", "登录好之前，这个账号的投稿不会发出。"
        else:
            title = f"有 {len(names)} 个账号需要重新登录"
            message = "、".join(names[:5]) + (" 等" if len(names) > 5 else "") + "。登录好之前，它们的投稿不会发出。"
        await asyncio.to_thread(
            self._notifier.notify, "waiting_human", title=title, message=message, tag="login-expired"
        )
