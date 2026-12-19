"""Async job scheduler enforcing same-platform serialization and anti-double-post safety."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from sau_desktop.adapters.base import EngineAdapter
from sau_desktop.browser import detect_preferred_browser
from sau_desktop.events import EventBus
from sau_desktop.protocol import RunnerEvent, RunnerRequest
from sau_desktop.service import ControlPlaneService
from sau_desktop.state_machine import ErrorCode, InvalidTransitionError, JobStatus, NotFoundError

_VALID_ERROR_CODES = {code.value for code in ErrorCode}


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
        logs_dir: Any | None = None,
        max_concurrency: int = 2,
        poll_interval: float = 0.25,
        lease_seconds: int = 300,
    ) -> None:
        self.service = service
        self.adapter = adapter
        self.event_bus = event_bus
        self.notifier = notifier
        self.logs_dir = logs_dir
        self.max_concurrency = max(1, max_concurrency)
        self.poll_interval = poll_interval
        self.lease_seconds = lease_seconds

        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._loop_task: asyncio.Task[None] | None = None
        self._active_tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._active_platforms: set[str] = set()
        self._last_prune_at: datetime = datetime.now(timezone.utc)

    def start(self) -> None:
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._stop.clear()
        self._loop_task = asyncio.create_task(self._run_loop(), name="sau-job-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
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
        self._wake.set()

    def cancel_active(self, job_id: str) -> bool:
        evt = self._cancel_events.get(job_id)
        if evt is not None:
            evt.set()
            return True
        return False

    def active_job_ids(self) -> list[str]:
        return list(self._active_tasks.keys())

    async def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._maybe_prune_logs()
                self._dispatch_due_jobs()
            except Exception as exc:
                self.event_bus.publish("scheduler_error", {"message": str(exc)})
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass

    def _maybe_prune_logs(self) -> None:
        if self.logs_dir is None:
            return
        now = datetime.now(timezone.utc)
        if (now - self._last_prune_at).total_seconds() < 6 * 3600:
            return
        self._last_prune_at = now
        try:
            from sau_desktop.logging_store import prune_old_logs

            prune_old_logs(self.logs_dir, self.service.db)
        except Exception:
            pass

    def _maybe_notify_batch_complete(self, batch_id: str) -> None:
        if self.notifier is None:
            return
        try:
            batch = self.service.get_batch(batch_id)
        except NotFoundError:
            return
        statuses = [j["status"] for j in batch["jobs"]]
        terminal = {"success", "failed", "unknown", "cancelled"}
        if not statuses or not all(s in terminal for s in statuses):
            return
        ok_cnt = statuses.count("success")
        fail_cnt = statuses.count("failed")
        unk_cnt = statuses.count("unknown")
        title = batch.get("title_hint") or batch_id
        self.notifier.notify(
            "complete",
            title="SAU Desktop 投稿完成",
            subtitle=title,
            message=f"成功 {ok_cnt} · 失败 {fail_cnt} · 待核对 {unk_cnt}",
            extra={"batch_id": batch_id, "success": ok_cnt, "failed": fail_cnt, "unknown": unk_cnt},
        )

    def _dispatch_due_jobs(self) -> None:
        if len(self._active_tasks) >= self.max_concurrency:
            return
        now = datetime.now(timezone.utc)
        queued_jobs = self.service.list_jobs(status=JobStatus.QUEUED)
        batches_cache: dict[str, dict[str, Any]] = {}

        for job in queued_jobs:
            if len(self._active_tasks) >= self.max_concurrency:
                break
            job_id = job["id"]
            platform = job["platform"].lower()
            if job_id in self._active_tasks:
                continue
            # Strictly serialize jobs targeting the same platform.
            if platform in self._active_platforms:
                continue

            batch_id = job["batch_id"]
            if batch_id not in batches_cache:
                try:
                    batches_cache[batch_id] = self.service.get_batch(batch_id)
                except NotFoundError:
                    continue
            batch = batches_cache[batch_id]

            job_payload = job.get("payload") or {}
            due_raw = job_payload.get("scheduled_at") or batch.get("scheduled_at")
            due_at = _parse_iso_utc(due_raw)
            if due_at is not None and due_at > now:
                continue

            cancel_event = asyncio.Event()
            self._active_platforms.add(platform)
            self._cancel_events[job_id] = cancel_event
            task = asyncio.create_task(
                self._execute_job(job, batch, cancel_event),
                name=f"sau-job-{job_id}",
            )
            self._active_tasks[job_id] = task
            task.add_done_callback(
                lambda _t, jid=job_id, plat=platform: self._cleanup_task(jid, plat)
            )

    def _cleanup_task(self, job_id: str, platform: str) -> None:
        self._active_tasks.pop(job_id, None)
        self._cancel_events.pop(job_id, None)
        self._active_platforms.discard(platform)
        self._wake.set()

    async def _execute_job(
        self,
        job: dict[str, Any],
        batch: dict[str, Any],
        cancel_event: asyncio.Event,
    ) -> None:
        job_id = job["id"]
        platform = job["platform"].lower()
        account_id = job["account_id"]

        lease_until = (datetime.now(timezone.utc) + timedelta(seconds=self.lease_seconds)).isoformat()
        try:
            running_job = self.service.transition_job(
                job_id,
                JobStatus.RUNNING,
                lease_until=lease_until,
                log_message=f"Scheduler dispatched job to adapter '{self.adapter.name}'",
            )
        except (InvalidTransitionError, NotFoundError):
            return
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
            self.event_bus.publish("job_updated", failed)
            return

        payload = job.get("payload") or {}
        preferred_browser = detect_preferred_browser()
        cover_map = batch.get("cover_map") or {}
        cover_path = payload.get("cover_path") or cover_map.get(platform) or next(
            iter(cover_map.values()), None
        )
        content_type = str(batch.get("content_type") or "video").lower()
        action_map = {
            "video": "publish_video",
            "image_note": "publish_note",
            "article": "publish_article",
        }
        action = action_map.get(content_type, "publish_video")
        request = RunnerRequest(
            action=action,  # type: ignore[arg-type]
            job_id=job_id,
            account_id=account_id,
            platform=platform,
            profile_dir=account["profile_dir"],
            chrome_executable=preferred_browser.executable_path if preferred_browser else None,
            proxy_url=self.service.get_account_proxy_raw(account_id),
            enable_stealth_js=bool(payload.get("enable_stealth_js", False)),
            content_type=content_type if content_type in action_map else "video",  # type: ignore[arg-type]
            video_path=batch.get("video_path"),
            media_paths=list(batch.get("media_paths") or []),
            content_body=str(batch.get("content_body") or ""),
            article_theme=str(batch.get("article_theme") or "modern"),
            article_assets=list(payload.get("article_assets") or []),
            cover_path=cover_path,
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
            publish_mode=str(payload.get("publish_mode") or ("scheduled" if (payload.get("scheduled_at") or batch.get("scheduled_at")) else "automatic")),
            scheduled_at=payload.get("scheduled_at") or batch.get("scheduled_at"),
            dry_run=bool(payload.get("dry_run", False)),
        )

        saw_terminal = False
        last_error_code = ErrorCode.ENGINE_BUG
        last_error_msg = ""

        async def _on_event(event: RunnerEvent) -> None:
            nonlocal saw_terminal, last_error_code, last_error_msg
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
                self.service.append_job_log(
                    job_id,
                    "info",
                    f"[{event.percent if event.percent is not None else 0}%] {event.phase or 'running'}",
                )
                self.event_bus.publish(
                    "job_progress",
                    {
                        "job_id": job_id,
                        "percent": event.percent or 0,
                        "phase": event.phase or "running",
                    },
                )
            elif event.event == "waiting_human":
                try:
                    updated = self.service.enter_waiting_human(
                        job_id,
                        event.reason or "manual_action",
                        event.message or "请在浏览器窗口完成人工操作",
                    )
                    self.event_bus.publish("job_updated", updated)
                    if self.notifier is not None:
                        self.notifier.notify(
                            "waiting_human",
                            title="需要人工接力验证",
                            subtitle=platform,
                            message=event.message or "请在打开的浏览器完成扫码或验证",
                            extra={"job_id": job_id, "platform": platform},
                        )
                except (InvalidTransitionError, NotFoundError):
                    pass
            elif event.event == "commit_point":
                try:
                    updated = self.service.mark_commit_point(
                        job_id,
                        event.message or "即将点击发布按钮",
                    )
                    self.event_bus.publish("job_updated", updated)
                except (InvalidTransitionError, NotFoundError):
                    pass
            elif event.event == "receipt":
                saw_terminal = True
                if event.status == "success":
                    try:
                        updated = self.service.transition_job(
                            job_id,
                            JobStatus.SUCCESS,
                            work_id=event.work_id,
                            work_url=event.work_url,
                            log_message=event.message or "Publish succeeded",
                        )
                        self.service.update_account_health(account_id, "ok", mark_ok=True)
                        self.event_bus.publish("job_updated", updated)
                        self._maybe_notify_batch_complete(batch["id"])
                    except (InvalidTransitionError, NotFoundError):
                        pass
                else:
                    try:
                        updated = self.service.transition_job(
                            job_id,
                            JobStatus.UNKNOWN,
                            error_detail=event.message or "Non-success receipt received",
                            log_level="warning",
                        )
                        self.event_bus.publish("job_updated", updated)
                    except (InvalidTransitionError, NotFoundError):
                        pass
            elif event.event == "error":
                last_error_code = _coerce_error_code(event.code)
                last_error_msg = event.message or "Runner reported error"
                self.service.append_job_log(
                    job_id,
                    "error",
                    f"error ({last_error_code.value}): {last_error_msg}",
                )

        try:
            result = await self.adapter.run(request, _on_event, cancel_event=cancel_event)
        except Exception as exc:
            if not saw_terminal:
                try:
                    updated = self.service.handle_runner_crash(
                        job_id,
                        f"Adapter execution failed: {exc}",
                        error_code=ErrorCode.ENGINE_BUG,
                    )
                    self.event_bus.publish("job_updated", updated)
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
            try:
                updated = self.service.cancel_job(job_id, reason="Job cancelled while running")
                self.event_bus.publish("job_updated", updated)
            except (InvalidTransitionError, NotFoundError):
                pass
            return

        # Unexpected exit or error event without a success receipt.
        detail = last_error_msg or result.stderr_tail or f"Runner exited with code {result.exit_code}"
        if current_job["clicked_publish"] or result.saw_commit_point:
            try:
                updated = self.service.transition_job(
                    job_id,
                    JobStatus.UNKNOWN,
                    error_detail=f"Process ended after commit point: {detail}",
                    log_level="error",
                )
                self.event_bus.publish("job_updated", updated)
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
                self.event_bus.publish("job_updated", updated)
            except (InvalidTransitionError, NotFoundError):
                pass
            return

        try:
            updated = self.service.handle_runner_crash(
                job_id,
                detail,
                error_code=last_error_code,
            )
            if last_error_code is ErrorCode.AUTH_REQUIRED:
                self.service.update_account_health(account_id, "auth_required")
            self.event_bus.publish("job_updated", updated)
        except (InvalidTransitionError, NotFoundError):
            pass
