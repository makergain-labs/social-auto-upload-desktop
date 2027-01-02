"""Async job scheduler enforcing same-platform serialization and anti-double-post safety."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import re
import tempfile
import time
import traceback
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sadou.adapters.base import EngineAdapter
from sadou.browser import detect_preferred_browser, resolve_headless_browser_executable
from sadou.config import ensure_secure_dir
from sadou.events import EventBus
from sadou.platforms import unsafe_timeout_api_platforms
from sadou.policies import (
    auto_publish_closed_message,
    get_platform_policy,
    resolve_cover_bundle_for_platform,
    resolve_schedule_strategy,
    validate_publish_payload,
)
from sadou.protocol import RunnerEvent, RunnerRequest
from sadou.risk_signals import PAUSE_SIGNALS, detect_risk_signal
from sadou.sau_runner import has_syncable_local_cookies, is_account_mismatch_error
from sadou.service import ControlPlaneService
from sadou.services.common import (
    _is_job_dry_run,
    effective_publish_mode,
    find_missing_batch_media,
    resolve_commit_mode,
    resolve_job_scheduled_at,
)
from sadou.state_machine import ErrorCode, InvalidTransitionError, JobStatus, NotFoundError

logger = logging.getLogger("sadou.scheduler")
_VALID_ERROR_CODES = {code.value for code in ErrorCode}
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

# 内容已经填好，只等用户点发布
CONFIRM_REASONS = frozenset({"confirm_publish", "confirm_publish_app"})
# 平台弹出验证，用户在窗口里处理完会自动继续
_CHECK_REASON_SIGNALS = {"sms_code": "sms_code", "security_check": "captcha"}
# 本机定时投稿到点前多久开始提醒“后台窗口还开着”
_BLOCKED_NOTICE_SECONDS = 600
_WAITING_TITLES = {"sms_code": "要输入短信验证码"}

_SAFE_PRE_COMMIT_RETRY_PHASES: frozenset[str] = frozenset(
    {
        "starting",
        "preflight",
        "checking_auth",
        "navigating",
        "initializing_upload",
        "uploading",
        "uploading_video",
        "upload_complete",
        "setting_cover",
        "filling_metadata",
        "setting_schedule",
    }
)

# Official API platforms may commit server-side during a request TIMEOUT; never auto-retry TIMEOUT there.
_UNSAFE_TIMEOUT_API_PLATFORMS: frozenset[str] = unsafe_timeout_api_platforms()
_SAFE_API_NETWORK_RETRY_PHASES: frozenset[str] = frozenset(
    {"starting", "preflight", "checking_auth", "initializing_upload"}
)


def _compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_article_assets(raw_assets: Any) -> list[str]:
    if not isinstance(raw_assets, list):
        return []
    out: list[str] = []
    for item in raw_assets:
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict) and isinstance(item.get("path"), str):
            text = item["path"].strip()
        else:
            raise ValueError("article_assets 参数格式无效，必须为文件路径列表")
        if text:
            out.append(text)
    return out


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    normalized = raw.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _coerce_error_code(raw: str | None) -> ErrorCode:
    if raw and raw in _VALID_ERROR_CODES:
        return ErrorCode(raw)
    return ErrorCode.ENGINE_BUG


class JobScheduler:
    """Single-process async scheduler delegating execution to short-lived EngineAdapters."""

    def __init__(
        self,
        *,
        service: ControlPlaneService,
        adapter: EngineAdapter,
        event_bus: EventBus,
        notifier: Any | None = None,
        telemetry: Any | None = None,
        logs_dir: Any | None = None,
        settings: Any | None = None,
        check_media_exists: bool = False,
        media_check_interval_seconds: float = 30.0,
        max_concurrency: int = 2,
        max_waiting_windows: int = 6,
        poll_interval: float = 0.25,
        lease_seconds: int = 300,
        missed_schedule_grace_seconds: int = 900,
        transient_retry_backoff_seconds: float = 4.0,
        transient_retry_jitter_seconds: float = 2.0,
        max_transient_retries: int = 1,
        clock: Callable[[], datetime] | None = None,
        on_job_settled: Callable[[], None] | None = None,
        account_locks: Any | None = None,
    ) -> None:
        self.service = service
        self.adapter = adapter
        self.event_bus = event_bus
        self.notifier = notifier
        self.telemetry = telemetry
        self.logs_dir = logs_dir
        self.settings = settings
        self.check_media_exists = bool(check_media_exists)
        self.media_check_interval_seconds = max(1.0, float(media_check_interval_seconds))
        self.max_concurrency = max(1, max_concurrency)
        self.max_waiting_windows = max(1, max_waiting_windows)
        self.poll_interval = poll_interval
        self.lease_seconds = lease_seconds
        self.missed_schedule_grace_seconds = max(0, missed_schedule_grace_seconds)
        self.transient_retry_backoff_seconds = max(0.0, float(transient_retry_backoff_seconds))
        self.transient_retry_jitter_seconds = max(0.0, float(transient_retry_jitter_seconds))
        self.max_transient_retries = max(0, int(max_transient_retries))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._on_job_settled = on_job_settled
        self._account_locks = account_locks

        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_task: asyncio.Task[None] | None = None
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        # 平台 -> 正在操作它的任务。等用户点发布的任务会让出位置，下一个账号才能接着填。
        self._active_platforms: dict[str, str] = {}
        # 已经填好、等用户点发布的任务，按填好的先后排列
        self._awaiting_user: dict[str, str] = {}
        self._control_files: dict[str, Path] = {}
        self._filled_notified: set[str] = set()
        self._blocked_posts: list[dict[str, Any]] = []
        self._blocked_notified: set[tuple[str, bool]] = set()
        self._review_started = False
        self._last_prune_at: datetime = self._now()
        self._last_media_check_at: datetime | None = None

    def _now(self) -> datetime:
        current = self._clock()
        if current.tzinfo is None:
            return current.replace(tzinfo=timezone.utc)
        return current.astimezone(timezone.utc)

    def start(self) -> None:
        if self._loop_task is not None and not self._loop_task.done():
            return
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        self._stop.clear()
        self._loop_task = asyncio.create_task(self._run_loop(), name="sau-job-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        self.notify()
        for cancel_evt in list(self._cancel_events.values()):
            cancel_evt.set()
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None
        if self._active_tasks:
            await asyncio.gather(*list(self._active_tasks.values()), return_exceptions=True)

    def notify(self) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                self._wake.set()
            else:
                try:
                    loop.call_soon_threadsafe(self._wake.set)
                except RuntimeError:
                    self._wake.set()
            return
        self._wake.set()

    def cancel_active(self, job_id: str) -> bool:
        evt = self._cancel_events.get(job_id)
        if evt is not None:
            evt.set()
            return True
        return False

    def _busy_count(self) -> int:
        """正在上传和填写的任务数；等用户点发布的窗口不占名额。"""
        return sum(1 for jid in self._active_tasks if jid not in self._awaiting_user)

    def is_posting(self) -> bool:
        return self._busy_count() > 0

    def _write_control(self, job_id: str, **fields: Any) -> bool:
        path = self._control_files.get(job_id)
        if path is None:
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, ValueError):
            data = {}
        data.update(fields)
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            logger.exception("Failed to write control file for job %s", job_id)
            return False
        return True

    def focus_window(self, job_id: str) -> bool:
        """请求把这条投稿的浏览器窗口放到最前面。"""
        if job_id not in self._active_tasks:
            return False
        self._review_started = True
        return self._write_control(job_id, focus=time.time_ns())

    def waiting_job_ids(self) -> list[str]:
        return list(self._awaiting_user)

    def focus_next_waiting(self) -> str | None:
        """把最先填好的窗口放到最前面，返回对应的任务。"""
        for job_id, reason in list(self._awaiting_user.items()):
            if reason == "confirm_publish" and self.focus_window(job_id):
                return job_id
        return None

    def confirm_publish(self, job_id: str) -> bool:
        """没有网页的平台（官方接口）：用户在撒豆里点了“确认发布”。"""
        if self._awaiting_user.get(job_id) != "confirm_publish_app":
            return False
        return self._write_control(job_id, confirm=True)

    def _mark_awaiting_user(self, job_id: str, platform: str, reason: str) -> None:
        self._awaiting_user[job_id] = reason
        if self._active_platforms.get(platform) == job_id:
            self._active_platforms.pop(platform, None)
        self.notify()

    def _clear_awaiting_user(self, job_id: str, *, clicked: bool) -> None:
        if self._awaiting_user.pop(job_id, None) is None:
            return
        self._filled_notified.discard(job_id)
        if clicked and self._review_started:
            # 点完一个，下一个窗口自动到前面
            self.focus_next_waiting()
        if not self._awaiting_user:
            self._review_started = False

    def _maybe_notify_filled(self) -> None:
        """能填的都填好之后，只提醒一次。"""
        if not self._awaiting_user or self._busy_count() > 0:
            return
        fresh = [jid for jid in self._awaiting_user if jid not in self._filled_notified]
        if not fresh:
            return
        self._filled_notified.update(fresh)
        jobs = []
        for jid in self._awaiting_user:
            try:
                jobs.append(self.service.get_job(jid))
            except NotFoundError:
                continue
        if not jobs:
            return
        self.event_bus.publish(
            "publish_ready",
            {"job_ids": [j["id"] for j in jobs], "batch_ids": sorted({j["batch_id"] for j in jobs})},
        )
        if self.notifier is None:
            return
        count = len(jobs)
        self.notifier.notify(
            "waiting_human",
            title="填好了，等你点发布" if count == 1 else f"{count} 个账号都填好了",
            tag="ready",
            subtitle=get_platform_policy(jobs[0]["platform"]).label if count == 1 else "",
            message=(
                "看一遍内容，没问题就点发布。"
                if count == 1
                else "从第一个开始，看一遍再点发布。点完一个，下一个窗口会自动到前面。"
            ),
            extra={"job_id": jobs[0]["id"], "batch_id": jobs[0]["batch_id"], "ready": count},
        )

    def active_job_ids(self) -> list[str]:
        return list(self._active_tasks.keys())

    def _log_system_event(
        self,
        *,
        level: str,
        category: str,
        action: str,
        message: str,
        platform: str | None = None,
        account_id: str | None = None,
        job_id: str | None = None,
        error_code: str | None = None,
        detail: str = "",
    ) -> None:
        try:
            self.service.append_system_log(
                level=level,
                category=category,
                action=action,
                platform=platform,
                account_id=account_id,
                job_id=job_id,
                error_code=error_code,
                message=message,
                detail=detail,
            )
        except Exception:
            logger.exception("Failed to persist system_log entry: %s", action)

    async def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._maybe_prune_logs()
                self._maybe_check_queued_media()
                self._dispatch_due_jobs()
                self._maybe_notify_filled()
                self._maybe_notify_blocked()
            except Exception as exc:
                logger.exception("Scheduler loop error: %s", exc)
                self._log_system_event(
                    level="error",
                    category="scheduler",
                    action="run_loop",
                    message=str(exc),
                    detail=traceback.format_exc(),
                )
                self.event_bus.publish("scheduler_error", {"message": str(exc)})
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass

    def _maybe_prune_logs(self) -> None:
        if self.logs_dir is None:
            return
        now = self._now()
        if (now - self._last_prune_at).total_seconds() < 6 * 3600:
            return
        self._last_prune_at = now
        try:
            from sadou.logging_store import prune_old_logs

            engine_logs_dir = Path(self.logs_dir).parent / "engine-runtime" / "logs"
            summary = prune_old_logs(
                self.logs_dir,
                self.service.db,
                engine_logs_dir=engine_logs_dir,
            )
            if (
                summary.get("deleted_log_files", 0)
                or summary.get("deleted_job_log_rows", 0)
                or summary.get("deleted_system_log_rows", 0)
            ):
                logger.info("Scheduled log prune completed: %s", summary)
        except Exception:
            logger.exception("Scheduled log pruning failed")
        if self.settings is not None:
            try:
                from sadou.logging_store import default_retention_days

                cache_summary = self.service.prune_expired_cache(
                    self.settings,
                    retention_days=default_retention_days(),
                    now=now,
                )
                if cache_summary.get("deleted_thumbs", 0) or cache_summary.get("deleted_media_files", 0):
                    logger.info("Scheduled cache prune completed: %s", cache_summary)
            except Exception:
                logger.exception("Scheduled cache pruning failed")

    def _notify_missing_media(
        self,
        *,
        job_id: str,
        batch: dict[str, Any],
        missing_path: str,
    ) -> None:
        if self.notifier is None:
            return
        title = str(batch.get("title_hint") or job_id)
        try:
            self.notifier.notify(
                "complete",
                title="要发的文件找不到了",
                subtitle=title,
                message=f"{Path(missing_path).name} 被移动或删除了，请到任务中心重新选择文件。",
                tag=f"b{str(batch.get('id') or job_id)[-14:]}",
                extra={"job_id": job_id, "batch_id": batch.get("id"), "missing_path": missing_path},
            )
        except Exception:
            logger.exception("Failed to send missing media notification for job %s", job_id)

    def _maybe_check_queued_media(self, *, force: bool = False) -> int:
        if not self.check_media_exists:
            return 0
        now = self._now()
        if (
            not force
            and self._last_media_check_at is not None
            and (now - self._last_media_check_at).total_seconds() < self.media_check_interval_seconds
        ):
            return 0
        self._last_media_check_at = now
        flagged = 0
        batches_cache: dict[str, dict[str, Any]] = {}
        for job in self.service.list_jobs(status=JobStatus.QUEUED):
            job_id = job["id"]
            if job_id in self._active_tasks or job.get("paused") or _is_job_dry_run(job):
                continue
            try:
                batch_id = job["batch_id"]
                if batch_id not in batches_cache:
                    try:
                        batches_cache[batch_id] = self.service.get_batch(batch_id)
                    except NotFoundError:
                        continue
                batch = batches_cache[batch_id]
                job_payload = job.get("payload") or {}
                if not isinstance(job_payload, dict):
                    job_payload = {}
                missing = find_missing_batch_media(batch, job_payload)
                if not missing:
                    continue
                due_raw = resolve_job_scheduled_at(job_payload, batch.get("scheduled_at"))
                effective_mode = effective_publish_mode(job_payload, batch.get("scheduled_at"))
                detail = f"原素材文件已丢失或被移动：{missing[0]}，请到任务中心重新选择文件"
                self._fail_queued_job(
                    job_id,
                    detail,
                    expected_scheduled_at=due_raw,
                    expected_publish_mode=effective_mode,
                )
                self._notify_missing_media(job_id=job_id, batch=batch, missing_path=missing[0])
                flagged += 1
            except Exception as exc:
                logger.exception("Failed checking queued media for job %s", job_id)
                self._fail_queued_job(job_id, f"任务素材元数据异常，已隔离：{exc}")
                flagged += 1
        return flagged

    def _resume_after_check(self, job_id: str) -> None:
        """用户处理完验证后，引擎会继续报进度，这时把任务切回“发布中”。"""
        try:
            job = self.service.get_job(job_id)
            waiting = (job.get("payload") or {}).get("waiting") or {}
            if job["status"] == JobStatus.WAITING_HUMAN.value and waiting.get("reason") in _CHECK_REASON_SIGNALS:
                self.event_bus.publish("job_updated", self.service.resume_from_waiting_human(job_id))
        except (InvalidTransitionError, NotFoundError):
            pass

    def _maybe_notify_batch_complete(self, batch_id: str) -> None:
        if self.notifier is None:
            return
        try:
            batch = self.service.get_batch(batch_id)
        except NotFoundError:
            return
        real_jobs = [j for j in batch["jobs"] if not _is_job_dry_run(j)]
        if not real_jobs:
            return
        statuses = [j["status"] for j in real_jobs]
        terminal = {"success", "failed", "unknown", "cancelled"}
        if not all(s in terminal for s in statuses):
            return
        ok_cnt = statuses.count("success")
        fail_cnt = statuses.count("failed")
        unk_cnt = statuses.count("unknown")
        title = batch.get("title_hint") or batch_id
        if not (ok_cnt or fail_cnt or unk_cnt):
            return  # The user cancelled all of it.
        parts = [
            f"{ok_cnt} 个账号发布成功" if ok_cnt else "",
            f"{fail_cnt} 个没发出去" if fail_cnt else "",
            f"{unk_cnt} 个要你看一眼发没发成" if unk_cnt else "",
        ]
        needs_user = bool(fail_cnt or unk_cnt)
        self.notifier.notify(
            "complete",
            title="有投稿要你处理" if needs_user else "发布成功",
            subtitle=title,
            message="，".join(part for part in parts if part),
            # Successes replace each other, so a big batch does not fill the screen. Problems stay.
            tag=f"b{batch_id[-14:]}" if needs_user else "done",
            extra={"batch_id": batch_id, "success": ok_cnt, "failed": fail_cnt, "unknown": unk_cnt},
        )

    def _fail_queued_job(
        self,
        job_id: str,
        detail: str,
        *,
        expected_scheduled_at: str | None = None,
        expected_publish_mode: str | None = None,
    ) -> None:
        if expected_publish_mode is not None:
            updated = self.service.fail_queued_job_if_matches(
                job_id,
                expected_scheduled_at=expected_scheduled_at,
                expected_publish_mode=expected_publish_mode,
                detail=detail,
            )
            if updated is not None:
                self._log_system_event(
                    level="warning",
                    category="publish",
                    action="queued_validation_failed",
                    platform=updated.get("platform"),
                    account_id=updated.get("account_id"),
                    job_id=job_id,
                    error_code=ErrorCode.USER_INPUT.value,
                    message=detail,
                )
                self.event_bus.publish("job_updated", updated)
                if not _is_job_dry_run(updated):
                    self._maybe_notify_batch_complete(updated["batch_id"])
            return
        try:
            running = self.service.transition_job(
                job_id,
                JobStatus.RUNNING,
                log_message=detail,
            )
            self.event_bus.publish("job_updated", running)
            failed = self.service.transition_job(
                job_id,
                JobStatus.FAILED,
                error_code=ErrorCode.USER_INPUT,
                error_detail=detail,
                log_level="warning",
                log_message=detail,
            )
            self._log_system_event(
                level="warning",
                category="publish",
                action="queued_validation_failed",
                platform=failed.get("platform"),
                account_id=failed.get("account_id"),
                job_id=job_id,
                error_code=ErrorCode.USER_INPUT.value,
                message=detail,
            )
            self.event_bus.publish("job_updated", failed)
            if not _is_job_dry_run(failed):
                self._maybe_notify_batch_complete(failed["batch_id"])
        except (InvalidTransitionError, NotFoundError):
            pass

    def _blocked_post(self, job: dict[str, Any], now: datetime) -> dict[str, Any] | None:
        """这条投稿是不是（快）被用户开着的账号后台窗口挡住了。"""
        try:
            account = self.service.get_account(str(job["account_id"]))
            holder = self._account_locks.get_holder(account["profile_dir"]) if self._account_locks else None
            if holder is None or holder.owner_kind != "manual_browser":
                return None
            batch = self.service.get_batch(job["batch_id"])
        except NotFoundError:
            return None
        payload = job.get("payload") or {}
        due_raw = resolve_job_scheduled_at(payload, batch.get("scheduled_at"))
        due_at = _parse_iso_utc(due_raw)
        platform = str(job["platform"]).lower()
        deadline: datetime | None = None
        overdue = True
        if due_at is not None:
            on_platform = effective_publish_mode(payload, batch.get("scheduled_at")) == "scheduled" and (
                resolve_schedule_strategy(
                    platform,
                    payload.get("schedule_strategy"),
                    content_type=str(batch.get("content_type") or "video"),
                )
                == "platform"
            )
            if on_platform:
                # 要赶在到点之前上传，平台才能按时发出
                lead = get_platform_policy(platform).schedule_min_lead_seconds or 0
                deadline = due_at - timedelta(seconds=lead)
            else:
                if due_at - now > timedelta(seconds=_BLOCKED_NOTICE_SECONDS):
                    return None
                overdue = due_at <= now
                deadline = due_at + timedelta(seconds=self.missed_schedule_grace_seconds)
        return {
            "job_id": job["id"],
            "batch_id": job["batch_id"],
            "account_id": job["account_id"],
            "platform": platform,
            "title": str(payload.get("title") or batch.get("title_hint") or ""),
            "scheduled_at": due_at.isoformat() if due_at else None,
            "deadline": deadline.isoformat() if deadline else None,
            "overdue": overdue,
        }

    def blocked_posts(self) -> list[dict[str, Any]]:
        """在等账号后台窗口关掉的投稿；本机定时的提前 10 分钟算进来。"""
        if self._account_locks is None:
            return []
        now = self._now()
        items = []
        for job in self.service.list_jobs(status=JobStatus.QUEUED):
            if job["id"] in self._active_tasks or job.get("paused"):
                continue
            try:
                item = self._blocked_post(job, now)
            except Exception:
                logger.exception("Failed to check whether job %s is blocked", job["id"])
                continue
            if item is not None:
                items.append(item)
        return items

    def _maybe_notify_blocked(self) -> None:
        items = self.blocked_posts()
        if items != self._blocked_posts:
            self._blocked_posts = items
            self.event_bus.publish("blocked_posts_updated", {"items": items})
        # 同一个账号，快到点时和到点后各提醒一次
        stages = {(i["account_id"], i["overdue"]) for i in items}
        fresh = stages - self._blocked_notified
        self._blocked_notified = stages
        if self.notifier is None:
            return
        for account_id, overdue in sorted(fresh):
            mine = [i for i in items if i["account_id"] == account_id and i["overdue"] == overdue]
            label = get_platform_policy(mine[0]["platform"]).label
            self.notifier.notify(
                "waiting_human",
                title=f"{label}的后台窗口还开着",
                tag=f"w{account_id[-14:]}",
                subtitle=mine[0]["title"],
                message=(
                    f"有 {len(mine)} 条投稿在等它关掉，关掉后会自动开始。"
                    if overdue
                    else f"马上有 {len(mine)} 条投稿要用这个账号，用完请关掉窗口。"
                ),
                extra={"job_id": mine[0]["job_id"], "batch_id": mine[0]["batch_id"]},
            )

    def _dispatch_due_jobs(self) -> None:
        if self._busy_count() >= self.max_concurrency:
            return
        if len(self._awaiting_user) >= self.max_waiting_windows:
            return  # 开着的窗口够多了，等用户点掉一些再继续填
        now = self._now()
        queued_jobs = self.service.list_jobs(status=JobStatus.QUEUED)
        batches_cache: dict[str, dict[str, Any]] = {}

        for job in queued_jobs:
            job_id = job["id"]
            platform = job["platform"].lower()
            if job_id in self._active_tasks:
                continue
            if job.get("paused"):
                continue

            batch_id = job["batch_id"]
            if batch_id not in batches_cache:
                try:
                    batches_cache[batch_id] = self.service.get_batch(batch_id)
                except NotFoundError:
                    continue
            batch = batches_cache[batch_id]

            job_payload = job.get("payload") or {}
            due_raw = resolve_job_scheduled_at(job_payload, batch.get("scheduled_at"))
            due_at = _parse_iso_utc(due_raw)
            effective_mode = effective_publish_mode(job_payload, batch.get("scheduled_at"))
            try:
                if effective_mode not in {"automatic", "scheduled", "manual"}:
                    self._fail_queued_job(
                        job_id,
                        f"无效的发布模式「{effective_mode}」，已阻止自动立即发布，请修复后重试",
                        expected_scheduled_at=due_raw,
                        expected_publish_mode=effective_mode,
                    )
                    continue
                if effective_mode == "automatic" and due_raw is not None and str(due_raw).strip():
                    # Preserve legacy wait semantics for pre-upgrade automatic rows carrying a scheduled_at.
                    if due_at is None:
                        self._fail_queued_job(
                            job_id,
                            f"任务携带无法解析的排期时间（{due_raw}），已阻止自动立即发布",
                            expected_scheduled_at=due_raw,
                            expected_publish_mode=effective_mode,
                        )
                        continue
                    if due_at > now:
                        continue
                    if (now - due_at).total_seconds() > self.missed_schedule_grace_seconds:
                        self._fail_queued_job(
                            job_id,
                            f"已错过原定定时时间（{due_raw}），为避免提前或错峰发布已暂停，请重新设定时间后提交",
                            expected_scheduled_at=due_raw,
                            expected_publish_mode=effective_mode,
                        )
                        continue
                if effective_mode == "scheduled":
                    if due_at is None:
                        self._fail_queued_job(
                            job_id,
                            "定时发布缺少有效的计划时间，已阻止立即发布，请重新设置时间后再提交",
                            expected_scheduled_at=due_raw,
                            expected_publish_mode=effective_mode,
                        )
                        continue
                    strategy = resolve_schedule_strategy(
                        platform,
                        job_payload.get("schedule_strategy"),
                        content_type=str(batch.get("content_type") or job_payload.get("content_type") or "video"),
                    )
                    if strategy == "platform":
                        if due_at <= now:
                            self._fail_queued_job(
                                job_id,
                                "原定定时发布时间已过，请重新调整时间后再提交",
                                expected_scheduled_at=due_raw,
                                expected_publish_mode=effective_mode,
                            )
                            continue
                        raw_tags = job_payload.get("tags")
                        if raw_tags is not None and (
                            not isinstance(raw_tags, list)
                            or any(not isinstance(t, str) for t in raw_tags)
                        ):
                            self._fail_queued_job(
                                job_id,
                                "任务标签参数格式无效（必须为字符串列表），已隔离该任务",
                                expected_scheduled_at=due_raw,
                                expected_publish_mode=effective_mode,
                            )
                            continue
                        policy_check = validate_publish_payload(
                            platform,
                            content_type=str(batch.get("content_type") or "video"),
                            video_path=str(batch.get("video_path") or ""),
                            media_paths=batch.get("media_paths") if isinstance(batch.get("media_paths"), list) else [],
                            content_body=str(batch.get("content_body") or ""),
                            title=str(job_payload.get("title") or batch.get("title_hint") or ""),
                            description=str(job_payload.get("description") or ""),
                            tags=raw_tags or [],
                            publish_mode="scheduled",
                            scheduled_at=due_raw,
                            schedule_strategy="platform",
                            dry_run=True,
                            check_file_exists=False,
                            now=now,
                        )
                        sched_errs = [
                            e
                            for e in policy_check["errors"]
                            if ("定时" in e or "分钟" in e or "未来" in e or "提前" in e)
                        ]
                        if sched_errs:
                            self._fail_queued_job(
                                job_id,
                                sched_errs[0],
                                expected_scheduled_at=due_raw,
                                expected_publish_mode=effective_mode,
                            )
                            continue
                        # Native platform schedule: dispatch immediately and pass --schedule.
                    else:
                        if due_at > now:
                            continue
                        if (now - due_at).total_seconds() > self.missed_schedule_grace_seconds:
                            self._fail_queued_job(
                                job_id,
                                f"已错过原定本机定时时间（{due_raw}），为避免错峰已暂停，请重新设定时间后提交",
                                expected_scheduled_at=due_raw,
                                expected_publish_mode=effective_mode,
                            )
                            continue
            except Exception as exc:
                self._fail_queued_job(
                    job_id,
                    f"任务参数异常，已隔离避免阻塞队列：{exc}",
                    expected_scheduled_at=due_raw,
                    expected_publish_mode=effective_mode,
                )
                continue

            if self._busy_count() >= self.max_concurrency:
                continue
            # Strictly serialize active jobs targeting the same platform.
            if platform in self._active_platforms:
                continue

            if self._account_locks is not None:
                try:
                    _acc = self.service.get_account(str(job["account_id"]))
                    if self._account_locks.is_busy(_acc["profile_dir"]):
                        continue
                except NotFoundError:
                    pass

            if self.check_media_exists and not _is_job_dry_run(job):
                missing_now = find_missing_batch_media(batch, job_payload)
                if missing_now:
                    detail = f"原素材文件已丢失或被移动：{missing_now[0]}，请到任务中心重新关联文件后再发布"
                    self._fail_queued_job(
                        job_id,
                        detail,
                        expected_scheduled_at=due_raw,
                        expected_publish_mode=effective_mode,
                    )
                    self._notify_missing_media(job_id=job_id, batch=batch, missing_path=missing_now[0])
                    continue

            cancel_event = asyncio.Event()
            self._active_platforms[platform] = job_id
            self._cancel_events[job_id] = cancel_event
            task = asyncio.create_task(
                self._execute_job(
                    job,
                    batch,
                    cancel_event,
                    expected_scheduled_at=due_raw,
                    expected_publish_mode=effective_mode,
                ),
                name=f"sau-job-{job_id}",
            )
            self._active_tasks[job_id] = task
            task.add_done_callback(
                lambda _t, jid=job_id, plat=platform: self._cleanup_task(jid, plat)
            )

    def wake(self) -> None:
        """Prompt the scheduler loop to inspect queued jobs immediately."""
        self.notify()

    def _cleanup_task(self, job_id: str, platform: str) -> None:
        self._active_tasks.pop(job_id, None)
        self._cancel_events.pop(job_id, None)
        if self._active_platforms.get(platform) == job_id:
            self._active_platforms.pop(platform, None)
        self._clear_awaiting_user(job_id, clicked=False)
        control = self._control_files.pop(job_id, None)
        if control is not None:
            try:
                control.unlink(missing_ok=True)
            except OSError:
                pass
        self.notify()
        if self._on_job_settled is not None:
            try:
                self._on_job_settled()
            except Exception:
                pass

    async def _execute_job(
        self,
        job: dict[str, Any],
        batch: dict[str, Any],
        cancel_event: asyncio.Event,
        *,
        expected_scheduled_at: str | None = None,
        expected_publish_mode: str = "automatic",
    ) -> None:
        job_id = job["id"]
        platform = job["platform"].lower()
        account_id = job["account_id"]

        account_lease = None
        if self._account_locks is not None:
            try:
                _acc = self.service.get_account(account_id)
                account_lease = self._account_locks.try_acquire(
                    _acc["profile_dir"],
                    account_id=account_id,
                    owner_kind="publish",
                    owner_id=job_id,
                    label=f"发布任务 {job_id[:10]}",
                )
            except NotFoundError:
                account_lease = None
            except Exception:
                # Account busy (e.g., active login session): defer cleanly without failing job.
                return

        try:
            await self._execute_job_inner(
                job,
                batch,
                cancel_event,
                expected_scheduled_at=expected_scheduled_at,
                expected_publish_mode=expected_publish_mode,
            )
        finally:
            if self._account_locks is not None and account_lease is not None:
                self._account_locks.release(account_lease)

    async def _execute_job_inner(
        self,
        job: dict[str, Any],
        batch: dict[str, Any],
        cancel_event: asyncio.Event,
        *,
        expected_scheduled_at: str | None = None,
        expected_publish_mode: str = "automatic",
    ) -> None:
        job_id = job["id"]
        platform = job["platform"].lower()
        account_id = job["account_id"]

        lease_until = (self._now() + timedelta(seconds=self.lease_seconds)).isoformat()
        try:
            claimed = self.service.claim_queued_job(
                job_id,
                lease_until=lease_until,
                expected_scheduled_at=expected_scheduled_at,
                expected_publish_mode=expected_publish_mode,
                log_message=f"Scheduler dispatched job to adapter '{self.adapter.name}'",
            )
        except (InvalidTransitionError, NotFoundError):
            return
        if claimed is None:
            return
        running_job, fresh_batch = claimed
        job = running_job
        batch = fresh_batch
        self.event_bus.publish("job_updated", running_job)

        try:
            account = self.service.get_account(account_id)
        except NotFoundError as exc:
            failed = self.service.transition_job(
                job_id,
                JobStatus.FAILED,
                error_code=ErrorCode.USER_INPUT,
                error_detail=str(exc),
                log_level="error",
            )
            self._log_system_event(
                level="error",
                category="publish",
                action="account_not_found",
                platform=platform,
                account_id=account_id,
                job_id=job_id,
                error_code=ErrorCode.USER_INPUT.value,
                message=str(exc),
            )
            self.event_bus.publish("job_updated", failed)
            return

        payload = job.get("payload") or {}
        preferred_browser = detect_preferred_browser()
        cover_map = batch.get("cover_map") or {}
        cover_bundle = resolve_cover_bundle_for_platform(
            platform,
            cover_map,
            explicit_cover_path=payload.get("cover_path"),
        )
        cover_path = cover_bundle["path"]
        cover_landscape_path = cover_bundle["landscape_path"]
        cover_portrait_path = cover_bundle["portrait_path"]
        content_type = str(batch.get("content_type") or "video").lower()
        action_map = {
            "video": "publish_video",
            "image_note": "publish_note",
            "article": "publish_article",
            "audio": "publish_audio",
        }
        action = action_map.get(content_type, "publish_video")
        effective_scheduled_at = resolve_job_scheduled_at(payload, batch.get("scheduled_at"))
        effective_mode = effective_publish_mode(payload, batch.get("scheduled_at"))
        if effective_mode not in {"automatic", "scheduled", "manual"}:
            detail_msg = f"无效的发布模式「{effective_mode}」，已阻止自动立即发布"
            failed = self.service.transition_job(
                job_id,
                JobStatus.FAILED,
                error_code=ErrorCode.USER_INPUT,
                error_detail=detail_msg,
                log_level="error",
            )
            self._log_system_event(
                level="error",
                category="publish",
                action="invalid_publish_mode",
                platform=platform,
                account_id=account_id,
                job_id=job_id,
                error_code=ErrorCode.USER_INPUT.value,
                message=detail_msg,
            )
            self.event_bus.publish("job_updated", failed)
            return
        wants_draft = bool(payload.get("save_draft", False)) or effective_mode == "manual"
        is_dry_run = bool(payload.get("dry_run", False))
        if (
            wants_draft
            and not is_dry_run
            and not get_platform_policy(platform).supports_draft_for(content_type)
        ):
            detail_msg = "该平台不支持当前内容形态的平台草稿，已阻止执行以防误公开发布"
            failed = self.service.transition_job(
                job_id,
                JobStatus.FAILED,
                error_code=ErrorCode.USER_INPUT,
                error_detail=detail_msg,
                log_level="error",
            )
            self._log_system_event(
                level="error",
                category="publish",
                action="unsupported_draft",
                platform=platform,
                account_id=account_id,
                job_id=job_id,
                error_code=ErrorCode.USER_INPUT.value,
                message=detail_msg,
            )
            self.event_bus.publish("job_updated", failed)
            return
        policy = get_platform_policy(platform)
        if not policy.auto_publish_enabled and not is_dry_run:
            # Covers jobs queued by an older version that could still unlock the platform.
            detail_msg = auto_publish_closed_message(policy)
            failed = self.service.transition_job(
                job_id,
                JobStatus.FAILED,
                error_code=ErrorCode.USER_INPUT,
                error_detail=detail_msg,
                log_level="error",
            )
            self._log_system_event(
                level="error",
                category="publish",
                action="platform_closed",
                platform=platform,
                account_id=account_id,
                job_id=job_id,
                error_code=ErrorCode.USER_INPUT.value,
                message=detail_msg,
            )
            self.event_bus.publish("job_updated", failed)
            return
        try:
            effective_strategy = (
                resolve_schedule_strategy(
                    platform,
                    payload.get("schedule_strategy"),
                    content_type=str(content_type or "video"),
                )
                if effective_mode == "scheduled"
                else None
            )
            persistent_result_path: str | None = None
            if not bool(payload.get("dry_run", False)) and platform in {
                "zhihu",
                "xueqiu",
                "dayu",
                "facebook-page",
                "instagram",
                "x",
                "threads",
                "iqiyi",
                "xiaoyuzhou",
            }:
                try:
                    res_dir = ensure_secure_dir(Path(account["profile_dir"]) / "results", mode=0o700)
                    persistent_result_path = str((res_dir / f"{job_id}.result.json").resolve())
                except OSError:
                    persistent_result_path = None
            chrome_exe = preferred_browser.executable_path if preferred_browser else None
            commit_mode = resolve_commit_mode(platform, payload)
            if not is_dry_run:
                fd, control_name = tempfile.mkstemp(prefix="sadou_control_", suffix=".json")
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write("{}")
                self._control_files[job_id] = Path(control_name)
            # 手动发布的窗口看得见；自动发布的窗口默认收到后面，要用户处理验证时才到前面。
            quiet = commit_mode == "auto" and not self.service.get_show_publish_window()
            request = RunnerRequest(
                action=action,  # type: ignore[arg-type]
                job_id=job_id,
                account_id=account_id,
                platform=platform,
                profile_dir=account["profile_dir"],
                chrome_executable=chrome_exe,
                headless_chrome_executable=resolve_headless_browser_executable(chrome_exe),
                proxy_url=self.service.get_account_proxy_raw(account_id),
                enable_stealth_js=bool(payload.get("enable_stealth_js", False)),
                content_type=content_type if content_type in action_map else "video",  # type: ignore[arg-type]
                video_path=batch.get("video_path"),
                audio_path=(batch.get("video_path") if content_type == "audio" else None),
                media_paths=list(batch.get("media_paths") or []),
                content_body=str(batch.get("content_body") or ""),
                article_theme=str(batch.get("article_theme") or "modern"),
                result_json_path=persistent_result_path,
                article_assets=_normalize_article_assets(payload.get("article_assets")),
                cover_path=cover_path,
                cover_landscape_path=cover_landscape_path,
                cover_portrait_path=cover_portrait_path,
                cover_index=payload.get("cover_index"),
                title=str(payload.get("title") or batch.get("title_hint") or ""),
                short_title=payload.get("short_title"),
                description=str(payload.get("description") or ""),
                digest=payload.get("digest"),
                author=payload.get("author"),
                category=payload.get("category"),
                originality=payload.get("originality"),
                tags=list(payload.get("tags") or []),
                ai_declaration=bool(payload.get("ai_declaration", batch.get("ai_declaration", False))),
                repost_source=payload.get("repost_source"),
                paid_promotion=bool(payload.get("paid_promotion", False)),
                channel_name=payload.get("channel_name"),
                creation_statement=payload.get("creation_statement"),
                save_draft=bool(payload.get("save_draft", False)),
                publish_mode=effective_mode,  # type: ignore[arg-type]
                schedule_strategy=effective_strategy,
                commit_mode=commit_mode,  # type: ignore[arg-type]
                control_path=str(self._control_files[job_id]) if job_id in self._control_files else None,
                human_input=not is_dry_run,
                headless=is_dry_run,
                quiet_window=quiet,
                scheduled_at=effective_scheduled_at,
                dry_run=bool(payload.get("dry_run", False)),
                expected_platform_uid=account.get("platform_uid"),
            )
        except Exception as exc:
            tb = traceback.format_exc()
            err_code = ErrorCode.USER_INPUT if isinstance(exc, ValueError) else ErrorCode.ENGINE_BUG
            err_detail = f"构建执行请求失败：{exc}"
            try:
                failed = self.service.transition_job(
                    job_id,
                    JobStatus.FAILED,
                    error_code=err_code,
                    error_detail=err_detail,
                    log_level="error",
                )
                self._log_system_event(
                    level="error",
                    category="publish",
                    action="request_build_failed",
                    platform=platform,
                    account_id=account_id,
                    job_id=job_id,
                    error_code=err_code.value,
                    message=err_detail,
                    detail=tb,
                )
                self.event_bus.publish("job_updated", failed)
            except (InvalidTransitionError, NotFoundError):
                pass
            return

        if (
            self.check_media_exists
            and not request.dry_run
            and request.content_type == "video"
            and request.video_path
        ):
            expected_sha = str(batch.get("video_sha256") or "").strip().lower()
            if _HEX64_RE.fullmatch(expected_sha):
                video_file = Path(request.video_path).expanduser()
                try:
                    actual_sha = await asyncio.to_thread(_compute_file_sha256, video_file)
                except OSError as exc:
                    actual_sha = ""
                    mismatch_msg = f"无法读取原视频文件以核验指纹（{video_file}）：{exc}，请重新关联文件后再发布"
                else:
                    mismatch_msg = (
                        f"原视频文件内容已发生变化（指纹不匹配），为避免误发未确认内容已暂停；请到任务中心重新关联并确认文件后再发布"
                        if actual_sha.lower() != expected_sha
                        else ""
                    )
                if mismatch_msg:
                    try:
                        failed = self.service.transition_job(
                            job_id,
                            JobStatus.FAILED,
                            error_code=ErrorCode.USER_INPUT,
                            error_detail=mismatch_msg,
                            log_level="error",
                        )
                        self._log_system_event(
                            level="warning",
                            category="publish",
                            action="media_fingerprint_mismatch",
                            platform=platform,
                            account_id=account_id,
                            job_id=job_id,
                            error_code=ErrorCode.USER_INPUT.value,
                            message=mismatch_msg,
                        )
                        self.event_bus.publish("job_updated", failed)
                    except (InvalidTransitionError, NotFoundError):
                        pass
                    return

        saw_terminal = False
        pending_receipt: RunnerEvent | None = None
        last_error_code = ErrorCode.ENGINE_BUG
        last_error_msg = ""
        started_mono = time.monotonic()
        last_phase = "starting"
        recovery_attempted = False
        transient_retries_used = 0
        risk_signal: str | None = None

        def _note_risk(text: str | None = None, *, signal: str | None = None) -> None:
            """记下风控信号；太频繁或账号受限时，先停下这个账号后面排队的投稿。"""
            nonlocal risk_signal
            found = signal or detect_risk_signal(text)
            if found is None or request.dry_run:
                return
            risk_signal = found
            try:
                self.event_bus.publish("job_updated", self.service.record_risk_signal(job_id, found))
                if found in PAUSE_SIGNALS:
                    for paused in self.service.pause_account_queue(
                        account_id, reason="平台提示操作太频繁或账号受限，先停下这个账号后面的投稿"
                    ):
                        self.event_bus.publish("job_updated", paused)
            except (InvalidTransitionError, NotFoundError):
                pass

        def _report_telemetry_outcome(
            outcome: str,
            *,
            error_code: str | None = None,
            stage: str | None = None,
            crash_summary: str | None = None,
        ) -> None:
            if self.telemetry is None or request.dry_run:
                return
            try:
                duration_ms = int(max(0.0, time.monotonic() - started_mono) * 1000)
                self.telemetry.report_publish_outcome(
                    platform=platform,
                    content_type=request.content_type,
                    outcome=outcome,
                    error_code=error_code,
                    stage=stage or last_phase,
                    duration_ms=duration_ms,
                    dry_run=request.dry_run,
                    publish_mode=request.commit_mode,
                    risk_signal=risk_signal,
                )
                if crash_summary:
                    self.telemetry.report_crash(
                        source="runner",
                        platform=platform,
                        error_code=error_code or ErrorCode.ENGINE_BUG.value,
                        summary=crash_summary,
                    )
            except Exception:
                logger.debug("Telemetry hook ignored error", exc_info=True)

        async def _on_event(event: RunnerEvent) -> None:
            nonlocal saw_terminal, pending_receipt, last_error_code, last_error_msg, last_phase
            if event.event == "log":
                self.service.append_job_log(
                    job_id,
                    event.level or "info",
                    event.message or "",
                )
                self.event_bus.publish(
                    "job_log",
                    {
                        "job_id": job_id,
                        "level": event.level or "info",
                        "message": event.message or "",
                    },
                )
            elif event.event == "progress":
                if event.phase:
                    last_phase = str(event.phase)[:32]
                self._resume_after_check(job_id)
                pct = event.percent if event.percent is not None else 0
                prog_msg = event.message or event.phase or "running"
                self.service.append_job_log(
                    job_id,
                    "info",
                    f"[{pct}%] {prog_msg}",
                )
                self.event_bus.publish(
                    "job_progress",
                    {
                        "job_id": job_id,
                        "percent": pct,
                        "phase": event.phase or "running",
                        "message": event.message or "",
                    },
                )
            elif event.event == "waiting_human":
                last_phase = "waiting_human"
                reason = event.reason or "manual_action"
                try:
                    if self.service.get_job(job_id)["status"] == JobStatus.WAITING_HUMAN.value:
                        self.service.resume_from_waiting_human(job_id)
                    updated = self.service.enter_waiting_human(
                        job_id,
                        reason,
                        event.message or "请在浏览器窗口完成人工操作",
                    )
                    self.event_bus.publish("job_updated", updated)
                    if reason in _CHECK_REASON_SIGNALS:
                        _note_risk(signal=_CHECK_REASON_SIGNALS[reason])
                    if reason in CONFIRM_REASONS:
                        # 不逐条打扰：能填的都填好之后统一提醒一次
                        self._mark_awaiting_user(job_id, platform, reason)
                    elif self.notifier is not None:
                        self.notifier.notify(
                            "waiting_human",
                            title=_WAITING_TITLES.get(reason, "平台要你验证一下"),
                            tag=f"h{job_id[-14:]}",
                            subtitle=platform,
                            message=event.message or "请在打开的浏览器完成扫码或验证",
                            extra={"job_id": job_id, "platform": platform},
                        )
                except (InvalidTransitionError, NotFoundError):
                    pass
            elif event.event == "commit_point":
                last_phase = "commit_point"
                try:
                    if self.service.get_job(job_id)["status"] == JobStatus.WAITING_HUMAN.value:
                        self.service.resume_from_waiting_human(job_id)
                    updated = self.service.mark_commit_point(
                        job_id,
                        event.message or "即将点击发布按钮",
                    )
                    self.event_bus.publish("job_updated", updated)
                except (InvalidTransitionError, NotFoundError):
                    pass
                self._clear_awaiting_user(job_id, clicked=True)
            elif event.event == "receipt":
                pending_receipt = event
                self.service.append_job_log(
                    job_id,
                    "info" if event.status == "success" else "warning",
                    f"receipt ({event.status}): {event.message or ''}",
                )
            elif event.event == "error":
                last_error_code = _coerce_error_code(event.code)
                last_error_msg = event.message or "Runner reported error"
                if last_error_code is not ErrorCode.USER_INPUT:
                    _note_risk(last_error_msg)
                self.service.append_job_log(
                    job_id,
                    "error",
                    f"error ({last_error_code.value}): {last_error_msg}",
                )

        while True:
            try:
                result = await self.adapter.run(request, _on_event, cancel_event=cancel_event)
            except Exception as exc:
                tb = traceback.format_exc()
                logger.exception("Adapter execution failed for job %s", job_id)
                if not saw_terminal:
                    try:
                        self.service.append_job_log(job_id, "error", tb)
                        updated = self.service.handle_runner_crash(
                            job_id,
                            f"Adapter execution failed: {exc}",
                            error_code=ErrorCode.ENGINE_BUG,
                        )
                        self._log_system_event(
                            level="error",
                            category="publish",
                            action="adapter_exception",
                            platform=platform,
                            account_id=account_id,
                            job_id=job_id,
                            error_code=ErrorCode.ENGINE_BUG.value,
                            message=f"Adapter execution failed: {exc}",
                            detail=tb,
                        )
                        self.event_bus.publish("job_updated", updated)
                        _report_telemetry_outcome(
                            "unknown" if updated.get("status") == JobStatus.UNKNOWN.value else "failed",
                            error_code=ErrorCode.ENGINE_BUG.value,
                            crash_summary=f"Adapter execution failed: {exc}",
                        )
                    except (InvalidTransitionError, NotFoundError):
                        pass
                return

            if getattr(result, "stderr_tail", ""):
                try:
                    self.service.append_job_log(
                        job_id,
                        "error" if result.exit_code != 0 else "warning",
                        f"[stderr] {result.stderr_tail}",
                    )
                except NotFoundError:
                    pass

            if pending_receipt is not None:
                saw_terminal = True
                clean_exit = (
                    (result.exit_code == 0)
                    and (not bool(getattr(result, "saw_error", False)))
                    and (not bool(getattr(result, "cancelled", False)))
                )
                if pending_receipt.status == "success" and clean_exit:
                    try:
                        cur_job = self.service.get_job(job_id)
                        if cur_job.get("status") == JobStatus.WAITING_HUMAN.value:
                            self.service.resume_from_waiting_human(job_id)
                        updated = self.service.transition_job(
                            job_id,
                            JobStatus.SUCCESS,
                            work_id=pending_receipt.work_id,
                            work_url=pending_receipt.work_url,
                            log_message=pending_receipt.message or "Publish succeeded",
                        )
                        if not request.dry_run:
                            try:
                                cur_acc = self.service.get_account(account_id)
                                if cur_acc.get("health_status") != "auth_required":
                                    self.service.update_account_health(account_id, "ok", mark_ok=True)
                            except NotFoundError:
                                pass
                        self.event_bus.publish("job_updated", updated)
                        _report_telemetry_outcome("success", stage="receipt")
                        if not request.dry_run:
                            self._maybe_notify_batch_complete(batch["id"])
                    except (InvalidTransitionError, NotFoundError):
                        pass
                    return
                if pending_receipt.status == "success" and not clean_exit:
                    mismatch_msg = (
                        f"执行器在收到成功回执后异常结束（exit_code={result.exit_code}, "
                        f"saw_error={result.saw_error}, cancelled={result.cancelled}）"
                    )
                    try:
                        cur_row = self.service.get_job(job_id)
                        target_status = (
                            JobStatus.UNKNOWN
                            if cur_row.get("clicked_publish") or bool(getattr(result, "saw_commit_point", False))
                            else JobStatus.FAILED
                        )
                        updated = self.service.transition_job(
                            job_id,
                            target_status,
                            error_code=last_error_code if target_status is JobStatus.FAILED else None,
                            error_detail=mismatch_msg,
                            log_level="error" if target_status is JobStatus.FAILED else "warning",
                        )
                        self.event_bus.publish("job_updated", updated)
                        _report_telemetry_outcome(target_status.value, stage="receipt_mismatch")
                    except (InvalidTransitionError, NotFoundError):
                        pass
                    return
                try:
                    non_ok_msg = pending_receipt.message or "Non-success receipt received"
                    updated = self.service.transition_job(
                        job_id,
                        JobStatus.UNKNOWN,
                        error_detail=non_ok_msg,
                        log_level="warning",
                    )
                    self._log_system_event(
                        level="warning",
                        category="publish",
                        action="non_success_receipt",
                        platform=platform,
                        account_id=account_id,
                        job_id=job_id,
                        message=non_ok_msg,
                    )
                    self.event_bus.publish("job_updated", updated)
                    _report_telemetry_outcome("unknown", stage="receipt")
                except (InvalidTransitionError, NotFoundError):
                    pass
                return

            if saw_terminal:
                return

            # Re-read latest job status (cancel_job API may already have cancelled it).
            try:
                current_job = self.service.get_job(job_id)
            except NotFoundError:
                return
            current_status = JobStatus(current_job["status"])
            if current_status not in (JobStatus.RUNNING, JobStatus.WAITING_HUMAN):
                return

            if result.cancelled:
                if current_job.get("clicked_publish"):
                    try:
                        cancel_msg = "Cancelled after publish commit point; manual verification required"
                        updated = self.service.handle_runner_crash(
                            job_id,
                            cancel_msg,
                            ambiguous=True,
                        )
                        self._log_system_event(
                            level="warning",
                            category="publish",
                            action="cancelled_post_commit",
                            platform=platform,
                            account_id=account_id,
                            job_id=job_id,
                            message=cancel_msg,
                            detail=result.stderr_tail or "",
                        )
                        self.event_bus.publish("job_updated", updated)
                        _report_telemetry_outcome("unknown", stage="cancelled_post_commit")
                    except (InvalidTransitionError, NotFoundError):
                        pass
                    return
                try:
                    updated = self.service.cancel_job(job_id, reason="Job cancelled while running")
                    self.event_bus.publish("job_updated", updated)
                except (InvalidTransitionError, NotFoundError):
                    pass
                return

            # Unexpected exit or error event without a success receipt.
            detail = last_error_msg or result.stderr_tail or f"Runner exited with code {result.exit_code}"
            sys_detail_parts = [f"exit_code={result.exit_code}"]
            if last_error_msg:
                sys_detail_parts.append(f"error_event: {last_error_msg}")
            if result.stderr_tail:
                sys_detail_parts.append(f"stderr:\n{result.stderr_tail}")
            sys_detail = "\n".join(sys_detail_parts)

            if current_job["clicked_publish"] or result.saw_commit_point:
                try:
                    updated = self.service.transition_job(
                        job_id,
                        JobStatus.UNKNOWN,
                        error_detail=f"Process ended after commit point: {detail}",
                        log_level="error",
                    )
                    self._log_system_event(
                        level="error",
                        category="publish",
                        action="ended_after_commit_point",
                        platform=platform,
                        account_id=account_id,
                        job_id=job_id,
                        error_code=last_error_code.value,
                        message=f"Process ended after commit point: {detail}",
                        detail=sys_detail,
                    )
                    self.event_bus.publish("job_updated", updated)
                    _report_telemetry_outcome(
                        "unknown",
                        error_code=last_error_code.value,
                        stage="post_commit",
                    )
                    if self.notifier is not None:
                        self.notifier.notify(
                            "unknown",
                            title="任务需人工核对（unknown）",
                            subtitle=platform,
                            message="点击发布后连接中断，不会自动重投，请到后台确认。",
                            extra={"job_id": job_id, "platform": platform},
                        )
                    self._maybe_notify_batch_complete(batch["id"])
                except (InvalidTransitionError, NotFoundError):
                    pass
                return

            if current_status is JobStatus.WAITING_HUMAN:
                try:
                    updated = self.service.timeout_waiting_human(job_id, detail=detail)
                    if last_error_code is ErrorCode.AUTH_REQUIRED:
                        self.service.update_account_health(account_id, "auth_required")
                    self._log_system_event(
                        level="warning",
                        category="publish",
                        action="waiting_human_timeout",
                        platform=platform,
                        account_id=account_id,
                        job_id=job_id,
                        error_code=last_error_code.value,
                        message=detail,
                        detail=sys_detail,
                    )
                    self.event_bus.publish("job_updated", updated)
                    _report_telemetry_outcome(
                        "failed",
                        error_code=last_error_code.value,
                        stage="waiting_human",
                    )
                except (InvalidTransitionError, NotFoundError):
                    pass
                return

            if (
                not recovery_attempted
                and not request.dry_run
                and last_error_code is ErrorCode.AUTH_REQUIRED
                and not is_account_mismatch_error(last_error_msg)
                and has_syncable_local_cookies(platform, account["profile_dir"])
            ):
                recovery_attempted = True
                try:
                    self.service.append_job_log(
                        job_id,
                        "warning",
                        "检测到浏览器登录态未同步或疑似失效（未到达发布提交点），正在自动同步本地登录凭据...",
                    )
                except NotFoundError:
                    return
                seed_req = RunnerRequest(
                    action="seed_browser_profile",
                    job_id=f"recover_seed_{job_id}",
                    account_id=account_id,
                    platform=platform,
                    profile_dir=account["profile_dir"],
                    chrome_executable=chrome_exe,
                    headless_chrome_executable=None,
                    proxy_url=request.proxy_url,
                    headless=True,
                    force_resync=True,
                    timeout_seconds=35,
                )

                async def _log_recovery_event(evt: RunnerEvent) -> None:
                    if evt.event in ("log", "error") and evt.message:
                        try:
                            self.service.append_job_log(
                                job_id,
                                evt.level or ("error" if evt.event == "error" else "info"),
                                f"[auth_recover] {evt.message}",
                            )
                        except NotFoundError:
                            pass

                seed_ok = False
                seed_cancelled = False
                try:
                    seed_res = await self.adapter.run(
                        seed_req, _log_recovery_event, cancel_event=cancel_event
                    )
                    seed_cancelled = bool(getattr(seed_res, "cancelled", False))
                    seed_ok = (
                        getattr(seed_res, "exit_code", None) == 0
                        and not bool(getattr(seed_res, "saw_error", False))
                        and not seed_cancelled
                    )
                except Exception as exc:
                    seed_ok = False
                    try:
                        self.service.append_job_log(
                            job_id, "warning", f"[auth_recover] 同步本地登录凭据异常：{exc}"
                        )
                    except NotFoundError:
                        return

                if cancel_event.is_set() or seed_cancelled:
                    try:
                        updated = self.service.cancel_job(
                            job_id, reason="Job cancelled during auth recovery"
                        )
                        self.event_bus.publish("job_updated", updated)
                    except (InvalidTransitionError, NotFoundError):
                        pass
                    return

                check_ok = False
                check_cancelled = False
                if seed_ok:
                    try:
                        self.service.append_job_log(
                            job_id,
                            "info",
                            "本地登录凭据已重新同步到浏览器环境，正在发起在线校验...",
                        )
                    except NotFoundError:
                        return
                    check_req = RunnerRequest(
                        action="check_account",
                        job_id=f"recover_check_{job_id}",
                        account_id=account_id,
                        platform=platform,
                        profile_dir=account["profile_dir"],
                        chrome_executable=chrome_exe,
                        headless_chrome_executable=resolve_headless_browser_executable(chrome_exe),
                        proxy_url=request.proxy_url,
                        verify_online=True,
                        timeout_seconds=120,
                    )
                    saw_check_receipt = False
                    saw_check_error = False

                    async def _check_cb(evt: RunnerEvent) -> None:
                        nonlocal saw_check_receipt, saw_check_error
                        if evt.event == "receipt" and evt.status == "success":
                            saw_check_receipt = True
                        elif evt.event == "error":
                            saw_check_error = True
                        if evt.event in ("log", "error") and evt.message:
                            try:
                                self.service.append_job_log(
                                    job_id,
                                    evt.level or ("error" if evt.event == "error" else "info"),
                                    f"[auth_recover] {evt.message}",
                                )
                            except NotFoundError:
                                pass

                    try:
                        check_res = await self.adapter.run(
                            check_req, _check_cb, cancel_event=cancel_event
                        )
                        check_cancelled = bool(getattr(check_res, "cancelled", False))
                        check_ok = (
                            saw_check_receipt
                            and not saw_check_error
                            and getattr(check_res, "exit_code", None) == 0
                            and not bool(getattr(check_res, "saw_error", False))
                            and not check_cancelled
                        )
                    except Exception as exc:
                        check_ok = False
                        try:
                            self.service.append_job_log(
                                job_id, "warning", f"[auth_recover] 在线校验异常：{exc}"
                            )
                        except NotFoundError:
                            return

                if cancel_event.is_set() or check_cancelled:
                    try:
                        updated = self.service.cancel_job(
                            job_id, reason="Job cancelled during auth recovery"
                        )
                        self.event_bus.publish("job_updated", updated)
                    except (InvalidTransitionError, NotFoundError):
                        pass
                    return

                if seed_ok and check_ok:
                    try:
                        self.service.append_job_log(
                            job_id,
                            "info",
                            "登录态自动恢复并在线校验通过，正在自动重试本次投稿（1/1）...",
                        )
                        self._log_system_event(
                            level="info",
                            category="publish",
                            action="auth_auto_recovered",
                            platform=platform,
                            account_id=account_id,
                            job_id=job_id,
                            message="发布前登录态自动同步并在线复验通过，已自动重试投稿",
                        )
                    except NotFoundError:
                        return
                    pending_receipt = None
                    last_error_code = ErrorCode.ENGINE_BUG
                    last_error_msg = ""
                    last_phase = "starting"
                    continue

                try:
                    self.service.append_job_log(
                        job_id,
                        "error",
                        "已尝试自动同步本地凭据并在线复验，但登录态仍已失效，请前往「账号与分组」重新扫码登录",
                    )
                    self._log_system_event(
                        level="warning",
                        category="publish",
                        action="auth_auto_recover_failed",
                        platform=platform,
                        account_id=account_id,
                        job_id=job_id,
                        error_code=ErrorCode.AUTH_REQUIRED.value,
                        message=detail,
                        detail=sys_detail,
                    )
                except NotFoundError:
                    return
                detail = f"已尝试自动同步本地登录凭据并复验，但登录态仍已失效，请重新扫码登录（{detail}）"

            eff_phase = (last_phase or "starting").strip().lower()
            is_timeout_msg = any(
                tok in (last_error_msg or "").lower()
                for tok in ("timeout", "timed out", "超时")
            )
            can_retry_transient = (
                transient_retries_used < self.max_transient_retries
                and not request.dry_run
                and current_status is JobStatus.RUNNING
                and not current_job["clicked_publish"]
                and not result.saw_commit_point
                and last_error_code is ErrorCode.NETWORK
                and eff_phase in _SAFE_PRE_COMMIT_RETRY_PHASES
                and (
                    platform not in _UNSAFE_TIMEOUT_API_PLATFORMS
                    or (
                        not is_timeout_msg
                        and eff_phase in _SAFE_API_NETWORK_RETRY_PHASES
                    )
                )
            )
            if can_retry_transient:
                transient_retries_used += 1
                delay = self.transient_retry_backoff_seconds
                if self.transient_retry_jitter_seconds > 0:
                    delay += random.uniform(0.0, self.transient_retry_jitter_seconds)
                try:
                    self.service.append_job_log(
                        job_id,
                        "warning",
                        f"提交点前遇到瞬时错误（{last_error_code.value} @ {eff_phase}），"
                        f"将在 {delay:.1f}s 后自动重试（{transient_retries_used}/{self.max_transient_retries}）...",
                    )
                    self._log_system_event(
                        level="info",
                        category="publish",
                        action="transient_auto_retry",
                        platform=platform,
                        account_id=account_id,
                        job_id=job_id,
                        error_code=last_error_code.value,
                        message=f"提交点前瞬时错误自动退避重试（phase={eff_phase}, delay={delay:.1f}s）",
                    )
                except NotFoundError:
                    return
                if delay > 0:
                    try:
                        await asyncio.wait_for(cancel_event.wait(), timeout=delay)
                    except asyncio.TimeoutError:
                        pass
                if cancel_event.is_set():
                    try:
                        updated = self.service.cancel_job(
                            job_id, reason="Job cancelled during transient retry backoff"
                        )
                        self.event_bus.publish("job_updated", updated)
                    except (InvalidTransitionError, NotFoundError):
                        pass
                    return
                # Re-read DB state after backoff in case job was cancelled/deleted externally.
                try:
                    refreshed = self.service.get_job(job_id)
                except NotFoundError:
                    return
                if JobStatus(refreshed["status"]) is not JobStatus.RUNNING or refreshed.get("clicked_publish"):
                    return
                pending_receipt = None
                last_error_code = ErrorCode.ENGINE_BUG
                last_error_msg = ""
                last_phase = "starting"
                continue

            try:
                updated = self.service.handle_runner_crash(
                    job_id,
                    detail,
                    error_code=last_error_code,
                )
                if last_error_code is ErrorCode.AUTH_REQUIRED:
                    self.service.update_account_health(account_id, "auth_required")
                self._log_system_event(
                    level="error",
                    category="publish",
                    action="publish_failed",
                    platform=platform,
                    account_id=account_id,
                    job_id=job_id,
                    error_code=last_error_code.value,
                    message=detail,
                    detail=sys_detail,
                )
                self.event_bus.publish("job_updated", updated)
                _report_telemetry_outcome(
                    "failed",
                    error_code=last_error_code.value,
                    crash_summary=detail if last_error_code is ErrorCode.ENGINE_BUG else None,
                )
            except (InvalidTransitionError, NotFoundError):
                pass
            return
