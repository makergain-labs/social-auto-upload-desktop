"""FastAPI application factory for the SAU Desktop local daemon."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from sau_desktop import __version__
from sau_desktop.adapters.sau_adapter import SauAdapter
from sau_desktop.browser import BROWSER_INSTALL_LINKS, detect_browsers, detect_preferred_browser
from sau_desktop.config import Settings, ensure_secure_dir
from sau_desktop.db import Database
from sau_desktop.events import EventBus
from sau_desktop.logging_store import (
    default_retention_days,
    export_logs_zip,
    prune_old_logs,
    setup_file_logging,
)
from sau_desktop.notifier import Notifier
from sau_desktop.policies import PLATFORM_POLICIES
from sau_desktop.protocol import RunnerEvent, RunnerRequest
from sau_desktop.scheduler import JobScheduler
from sau_desktop.schemas import (
    AccountActionResponse,
    AccountCreateRequest,
    AccountGroupCreateRequest,
    AccountGroupResponse,
    AccountGroupsReplaceRequest,
    AccountGroupUpdateRequest,
    AccountResponse,
    AccountUpdateRequest,
    AIProviderResponse,
    AIProviderUpsertRequest,
    BatchCreateRequest,
    BatchResponse,
    BatchValidateRequest,
    BrowserInfoResponse,
    BrowserListResponse,
    CancelJobRequest,
    DeleteWorkRequest,
    DiagnosticBundleResponse,
    GroupMemberAddRequest,
    GroupMembersReplaceRequest,
    HealthResponse,
    JobActionResponse,
    JobLogResponse,
    JobResponse,
    LogPruneRequest,
    NotificationSettingsRequest,
    NotificationSettingsResponse,
    NotificationTestRequest,
    ResolveUnknownRequest,
    RetryFailedBatchResponse,
)
from sau_desktop.security import LocalSecurityMiddleware
from sau_desktop.service import ControlPlaneService
from sau_desktop.state_machine import (
    DuplicateJobError,
    InvalidTransitionError,
    JobStatus,
    NotFoundError,
)


def _get_service(request: Request) -> ControlPlaneService:
    return request.app.state.service


def _find_engine_manifest() -> dict[str, Any]:
    candidates = [
        Path.cwd() / "engine-manifest.json",
        Path(__file__).resolve().parents[3] / "engine-manifest.json",
        Path(__file__).resolve().parents[2] / "engine-manifest.json",
    ]
    for path in candidates:
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                break
    return {
        "schema_version": 1,
        "adapter_version": __version__,
        "upstream_repo": "https://github.com/dreammis/social-auto-upload",
        "platforms": {},
    }


def create_app(
    settings: Settings,
    *,
    token: str,
    bound_port: int | None = None,
    enable_scheduler: bool = False,
) -> FastAPI:
    """Create the authenticated FastAPI control plane application."""
    port = bound_port if bound_port is not None else settings.port
    allowed_host = f"127.0.0.1:{port}"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ensure_secure_dir(settings.home_dir, mode=0o700)
        ensure_secure_dir(settings.profiles_dir, mode=0o700)
        ensure_secure_dir(settings.logs_dir, mode=0o700)
        ensure_secure_dir(settings.media_dir, mode=0o700)
        setup_file_logging(settings.logs_dir)
        db = Database(settings.db_path)
        db.init_schema()
        service = ControlPlaneService(db, settings.profiles_dir)
        recovery_summary = service.recover_stale_jobs()
        log_prune_summary = prune_old_logs(
            settings.logs_dir, db, retention_days=default_retention_days()
        )
        notifier = Notifier(service)
        event_bus = EventBus()
        adapter = SauAdapter()
        scheduler = JobScheduler(
            service=service,
            adapter=adapter,
            event_bus=event_bus,
            notifier=notifier,
            logs_dir=settings.logs_dir,
        )
        app.state.settings = settings
        app.state.db = db
        app.state.service = service
        app.state.notifier = notifier
        app.state.recovery_summary = recovery_summary
        app.state.log_prune_summary = log_prune_summary
        app.state.event_bus = event_bus
        app.state.adapter = adapter
        app.state.scheduler = scheduler
        if enable_scheduler:
            scheduler.start()
        try:
            yield
        finally:
            if enable_scheduler:
                await scheduler.stop()
            db.close()

    app = FastAPI(
        title="SAU Desktop Control Plane",
        version=__version__,
        lifespan=lifespan,
    )

    app.add_middleware(
        LocalSecurityMiddleware,
        token=token,
        allowed_host=allowed_host,
        allowed_origins=settings.allowed_origins,
    )

    @app.exception_handler(NotFoundError)
    async def handle_not_found(_request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(InvalidTransitionError)
    async def handle_invalid_transition(
        _request: Request, exc: InvalidTransitionError
    ) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(DuplicateJobError)
    async def handle_duplicate_job(_request: Request, exc: DuplicateJobError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "detail": str(exc),
                "existing_job_id": exc.existing_job_id,
                "existing_status": exc.existing_status,
                "idempotency_key": exc.idempotency_key,
            },
        )

    @app.exception_handler(ValueError)
    async def handle_value_error(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.get("/health", response_model=HealthResponse)
    def health(request: Request) -> HealthResponse:
        db: Database = request.app.state.db
        preferred = detect_preferred_browser()
        return HealthResponse(
            status="ok",
            version=__version__,
            db_journal_mode=db.journal_mode(),
            recovery_summary=request.app.state.recovery_summary,
            browser_detected=preferred is not None,
        )

    @app.post("/api/v1/daemon/shutdown")
    def shutdown_daemon() -> dict[str, Any]:
        """Graceful shutdown hook for installers and desktop shell teardown."""
        def _stop() -> None:
            try:
                os.kill(os.getpid(), signal.SIGTERM)
            except OSError:
                os._exit(0)

        timer = threading.Timer(0.15, _stop)
        timer.daemon = True
        timer.start()
        return {"status": "shutting_down"}

    @app.get("/api/v1/events")
    async def stream_events(request: Request) -> StreamingResponse:
        bus: EventBus = request.app.state.event_bus
        return StreamingResponse(
            bus.subscribe(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/v1/system/browsers", response_model=BrowserListResponse)
    def list_browsers() -> BrowserListResponse:
        detected = detect_browsers(probe_version=False)
        items = [BrowserInfoResponse(**asdict(b)) for b in detected]
        return BrowserListResponse(
            browsers=items,
            preferred=items[0] if items else None,
            install_links=BROWSER_INSTALL_LINKS,
        )

    @app.get("/api/v1/system/manifest")
    def get_manifest() -> dict[str, Any]:
        return _find_engine_manifest()

    @app.get("/api/v1/system/policies")
    def get_policies() -> dict[str, Any]:
        return {k: v.to_dict() for k, v in PLATFORM_POLICIES.items()}

    @app.get("/api/v1/system/storage")
    def get_storage(request: Request) -> dict[str, Any]:
        svc = _get_service(request)
        return svc.storage_summary(request.app.state.settings)

    @app.post("/api/v1/logs/prune")
    def prune_logs(request: Request, body: LogPruneRequest | None = None) -> dict[str, int]:
        days = body.retention_days if body is not None else default_retention_days()
        return prune_old_logs(
            request.app.state.settings.logs_dir,
            request.app.state.db,
            retention_days=days,
        )

    @app.get("/api/v1/logs/export")
    def download_logs_zip(request: Request) -> Response:
        data = export_logs_zip(
            request.app.state.settings.logs_dir,
            request.app.state.db,
            retention_days=default_retention_days(),
        )
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="sau-desktop-logs.zip"'},
        )

    @app.post("/api/v1/account-groups", response_model=AccountGroupResponse, status_code=201)
    def create_account_group(
        request: Request, body: AccountGroupCreateRequest
    ) -> AccountGroupResponse:
        svc = _get_service(request)
        group = svc.create_account_group(
            body.name,
            default_tags=body.default_tags,
            default_ai_declaration=body.default_ai_declaration,
            excluded_platforms=body.excluded_platforms,
            account_ids=body.account_ids,
        )
        request.app.state.event_bus.publish("group_updated", group)
        return AccountGroupResponse(**group)

    @app.patch("/api/v1/account-groups/{group_id}", response_model=AccountGroupResponse)
    def update_account_group(
        request: Request, group_id: str, body: AccountGroupUpdateRequest
    ) -> AccountGroupResponse:
        svc = _get_service(request)
        group = svc.update_account_group(
            group_id,
            name=body.name,
            default_tags=body.default_tags,
            default_ai_declaration=body.default_ai_declaration,
            excluded_platforms=body.excluded_platforms,
        )
        request.app.state.event_bus.publish("group_updated", group)
        return AccountGroupResponse(**group)

    @app.put("/api/v1/account-groups/{group_id}/members", response_model=AccountGroupResponse)
    def replace_group_members(
        request: Request, group_id: str, body: GroupMembersReplaceRequest
    ) -> AccountGroupResponse:
        svc = _get_service(request)
        group = svc.set_group_members(group_id, body.account_ids)
        request.app.state.event_bus.publish("group_updated", group)
        return AccountGroupResponse(**group)

    @app.post("/api/v1/account-groups/{group_id}/members", response_model=AccountGroupResponse)
    def add_group_member(
        request: Request, group_id: str, body: GroupMemberAddRequest
    ) -> AccountGroupResponse:
        svc = _get_service(request)
        group = svc.add_group_member(group_id, body.account_id)
        request.app.state.event_bus.publish("group_updated", group)
        return AccountGroupResponse(**group)

    @app.delete(
        "/api/v1/account-groups/{group_id}/members/{account_id}",
        response_model=AccountGroupResponse,
    )
    def remove_group_member(
        request: Request, group_id: str, account_id: str
    ) -> AccountGroupResponse:
        svc = _get_service(request)
        group = svc.remove_group_member(group_id, account_id)
        request.app.state.event_bus.publish("group_updated", group)
        return AccountGroupResponse(**group)

    @app.delete("/api/v1/account-groups/{group_id}")
    def delete_account_group(request: Request, group_id: str) -> dict[str, Any]:
        svc = _get_service(request)
        result = svc.delete_account_group(group_id)
        request.app.state.event_bus.publish("group_deleted", result)
        return result

    @app.get("/api/v1/account-groups", response_model=list[AccountGroupResponse])
    def list_account_groups(request: Request) -> list[AccountGroupResponse]:
        svc = _get_service(request)
        return [AccountGroupResponse(**g) for g in svc.list_account_groups()]

    @app.post("/api/v1/accounts", response_model=AccountResponse, status_code=201)
    def create_account(request: Request, body: AccountCreateRequest) -> AccountResponse:
        svc = _get_service(request)
        account = svc.create_account(
            body.platform,
            body.display_name,
            group_id=body.group_id,
            group_ids=body.group_ids,
            account_id=body.account_id,
            proxy_url=body.proxy_url,
            notes=body.notes,
        )
        request.app.state.event_bus.publish("account_updated", account)
        return AccountResponse(**account)

    @app.patch("/api/v1/accounts/{account_id}", response_model=AccountResponse)
    def update_account(
        request: Request, account_id: str, body: AccountUpdateRequest
    ) -> AccountResponse:
        svc = _get_service(request)
        fields = body.model_fields_set
        account = svc.update_account(
            account_id,
            display_name=body.display_name if "display_name" in fields else None,
            group_id=body.group_id,
            update_group="group_id" in fields,
            group_ids=body.group_ids,
            update_groups="group_ids" in fields,
            proxy_url=body.proxy_url,
            update_proxy="proxy_url" in fields,
            notes=body.notes if "notes" in fields else None,
        )
        request.app.state.event_bus.publish("account_updated", account)
        return AccountResponse(**account)

    @app.put("/api/v1/accounts/{account_id}/groups", response_model=AccountResponse)
    def replace_account_groups(
        request: Request, account_id: str, body: AccountGroupsReplaceRequest
    ) -> AccountResponse:
        svc = _get_service(request)
        account = svc.set_account_groups(account_id, body.group_ids)
        request.app.state.event_bus.publish("account_updated", account)
        return AccountResponse(**account)

    @app.get("/api/v1/accounts", response_model=list[AccountResponse])
    def list_accounts(request: Request) -> list[AccountResponse]:
        svc = _get_service(request)
        return [AccountResponse(**a) for a in svc.list_accounts()]

    @app.delete("/api/v1/accounts/{account_id}")
    def delete_account(request: Request, account_id: str) -> dict[str, Any]:
        svc = _get_service(request)
        result = svc.delete_account(account_id)
        request.app.state.event_bus.publish("account_deleted", result)
        return result

    @app.post("/api/v1/accounts/{account_id}/check", response_model=AccountActionResponse)
    async def check_account(request: Request, account_id: str) -> AccountActionResponse:
        svc = _get_service(request)
        account = svc.get_account(account_id)
        adapter: SauAdapter = request.app.state.adapter
        preferred = detect_preferred_browser()
        runner_req = RunnerRequest(
            action="check_account",
            job_id=f"check_{account_id}",
            account_id=account_id,
            platform=account["platform"],
            profile_dir=account["profile_dir"],
            chrome_executable=preferred.executable_path if preferred else None,
        )
        events: list[dict[str, Any]] = []
        ok = False
        message = ""

        async def _collect(evt: RunnerEvent) -> None:
            nonlocal ok, message
            events.append(evt.model_dump(exclude_none=True))
            if evt.event == "receipt" and evt.status == "success":
                ok = True
                message = evt.message or "登录态正常"
            elif evt.event == "error":
                message = evt.message or "需要重新登录"

        await adapter.run(runner_req, _collect)
        health_status = "ok" if ok else "auth_required"
        updated = svc.update_account_health(account_id, health_status, mark_ok=ok)
        request.app.state.event_bus.publish("account_updated", updated)
        return AccountActionResponse(
            account_id=account_id,
            platform=account["platform"],
            ok=ok,
            health_status=health_status,
            message=message or ("登录态正常" if ok else "未检测到有效登录态"),
            events=events,
        )

    @app.post("/api/v1/accounts/{account_id}/login", response_model=AccountActionResponse)
    async def login_account(request: Request, account_id: str) -> AccountActionResponse:
        svc = _get_service(request)
        account = svc.get_account(account_id)
        adapter: SauAdapter = request.app.state.adapter
        preferred = detect_preferred_browser()
        runner_req = RunnerRequest(
            action="login_account",
            job_id=f"login_{account_id}",
            account_id=account_id,
            platform=account["platform"],
            profile_dir=account["profile_dir"],
            chrome_executable=preferred.executable_path if preferred else None,
            proxy_url=svc.get_account_proxy_raw(account_id),
            timeout_seconds=180,
        )
        events: list[dict[str, Any]] = []
        ok = False
        message = ""

        async def _collect(evt: RunnerEvent) -> None:
            nonlocal ok, message
            events.append(evt.model_dump(exclude_none=True))
            if evt.event == "receipt" and evt.status == "success":
                ok = True
                message = evt.message or "登录成功"
            elif evt.event == "error":
                message = evt.message or "登录失败"

        await adapter.run(runner_req, _collect)
        if ok:
            updated = svc.update_account_health(account_id, "ok", mark_ok=True)
            request.app.state.event_bus.publish("account_updated", updated)
            health_status = "ok"
        else:
            health_status = account["health_status"]
        return AccountActionResponse(
            account_id=account_id,
            platform=account["platform"],
            ok=ok,
            health_status=health_status,
            message=message or ("登录成功" if ok else "登录未完成"),
            events=events,
        )

    VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"})
    IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
    ARTICLE_EXTS = frozenset({".md", ".markdown", ".html", ".htm", ".txt"})

    def _classify_media(filename: str) -> str:
        ext = Path(filename).suffix.lower()
        if ext in VIDEO_EXTS:
            return "video"
        if ext in IMAGE_EXTS:
            return "image"
        if ext in ARTICLE_EXTS:
            return "article"
        return "other"

    def _read_article_text(path: Path) -> str | None:
        try:
            data = path.read_bytes()[:200_000]
            return data.decode("utf-8", errors="replace")
        except OSError:
            return None

    def _sanitize_media_name(raw_name: str) -> str:
        decoded = unquote(raw_name or "").replace("\\", "/")
        base = Path(decoded).name.strip()
        if not base or base in (".", ".."):
            return "upload.bin"
        cleaned = re.sub(r"[\x00-\x1f\x7f<>:\"/\\|?*]", "_", base)
        return cleaned[:160] or "upload.bin"

    @app.post("/api/v1/media/inspect")
    def inspect_media(body: dict[str, Any]) -> dict[str, Any]:
        raw_path = str(body.get("path") or "").strip()
        if not raw_path:
            raise ValueError("path must not be empty")
        target = Path(raw_path).expanduser().resolve()
        if not target.is_file():
            raise ValueError(f"File not found: {target}")
        hasher = hashlib.sha256()
        total = 0
        with target.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                hasher.update(chunk)
                total += len(chunk)
        kind = _classify_media(target.name)
        resp: dict[str, Any] = {
            "path": str(target),
            "filename": target.name,
            "sha256": hasher.hexdigest(),
            "size_bytes": total,
            "kind": kind,
            "suggested_title": target.stem[:80],
        }
        if kind == "article":
            resp["text_content"] = _read_article_text(target) or ""
        return resp

    @app.post("/api/v1/media/intake")
    async def intake_media(request: Request) -> dict[str, Any]:
        raw_name = request.headers.get("x-file-name", "")
        safe_name = _sanitize_media_name(raw_name)
        media_dir = ensure_secure_dir(request.app.state.settings.media_dir, mode=0o700)
        tmp_path = media_dir / f".intake.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        hasher = hashlib.sha256()
        total = 0
        try:
            with tmp_path.open("wb") as out:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    out.write(chunk)
                    hasher.update(chunk)
                    total += len(chunk)
            if total == 0:
                tmp_path.unlink(missing_ok=True)
                raise ValueError("Uploaded file is empty")
            digest = hasher.hexdigest()
            final_path = media_dir / f"{digest[:12]}_{safe_name}"
            if os.name != "nt":
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, final_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        stem = Path(safe_name).stem[:80]
        kind = _classify_media(safe_name)
        resp: dict[str, Any] = {
            "path": str(final_path.resolve()),
            "filename": safe_name,
            "sha256": digest,
            "size_bytes": total,
            "kind": kind,
            "suggested_title": stem,
        }
        if kind == "article":
            resp["text_content"] = _read_article_text(final_path) or ""
        return resp

    @app.get("/api/v1/analytics/overview")
    def get_analytics_overview(
        request: Request,
        days: int | None = Query(default=None, ge=7, le=365),
        range: Literal["7d", "30d", "90d", "365d", "all"] | None = Query(default=None),
        month: str | None = Query(default=None),
        group_id: str | None = Query(default=None),
        content_type: str | None = Query(default=None),
    ) -> dict[str, Any]:
        svc = _get_service(request)
        return svc.analytics_overview(
            days=days,
            trend_range=range,
            month=month,
            group_id=group_id,
            content_type=content_type,
        )

    @app.post("/api/v1/batches/validate")
    def validate_batch(request: Request, body: BatchValidateRequest) -> dict[str, Any]:
        svc = _get_service(request)
        return svc.validate_batch_preflight(
            content_type=body.content_type,
            media_paths=body.media_paths,
            content_body=body.content_body,
            title=body.title,
            short_title=body.short_title,
            description=body.description,
            tags=body.tags,
            cover_map=body.cover_map,
            scheduled_at=body.scheduled_at,
            platform_scheduled_at=body.platform_scheduled_at,
            dry_run=body.dry_run,
            allow_high_risk=body.allow_high_risk_auto_publish,
            account_ids=body.account_ids,
        )

    @app.get("/api/v1/notifications/settings", response_model=NotificationSettingsResponse)
    def get_notification_settings(request: Request) -> NotificationSettingsResponse:
        svc = _get_service(request)
        return NotificationSettingsResponse(**svc.get_notification_settings())

    @app.put("/api/v1/notifications/settings", response_model=NotificationSettingsResponse)
    def put_notification_settings(
        request: Request, body: NotificationSettingsRequest
    ) -> NotificationSettingsResponse:
        svc = _get_service(request)
        updated = svc.update_notification_settings(
            desktop_enabled=body.desktop_enabled,
            webhook_url=body.webhook_url,
            webhook_kind=body.webhook_kind,
            webhooks=[w.model_dump() for w in body.webhooks] if body.webhooks is not None else None,
            notify_on_complete=body.notify_on_complete,
            notify_on_waiting_human=body.notify_on_waiting_human,
            notify_on_unknown=body.notify_on_unknown,
        )
        return NotificationSettingsResponse(**updated)

    @app.post("/api/v1/notifications/test")
    def test_notification(
        request: Request, body: NotificationTestRequest | None = None
    ) -> dict[str, Any]:
        notifier: Notifier = request.app.state.notifier
        return notifier.notify(
            "complete",
            title="SAU Desktop 通知测试",
            subtitle="系统提醒已就绪",
            message="投稿完成、扫码接力与待确认提醒将通过已启用的通道发送。",
            target_webhook_id=body.webhook_id if body is not None else None,
        )

    @app.post("/api/v1/batches", response_model=BatchResponse, status_code=201)
    def create_batch(request: Request, body: BatchCreateRequest) -> BatchResponse:
        svc = _get_service(request)
        jobs_spec: list[dict[str, Any]] = []
        for j in body.jobs:
            spec = j.model_dump()
            if body.dry_run:
                spec["payload"] = {**(spec.get("payload") or {}), "dry_run": True}
            jobs_spec.append(spec)
        batch = svc.create_batch_with_jobs(
            title_hint=body.title_hint,
            content_type=body.content_type,
            video_path=body.video_path,
            video_sha256=body.video_sha256,
            media_paths=body.media_paths,
            content_body=body.content_body,
            article_theme=body.article_theme,
            group_ids=body.group_ids,
            cover_map=body.cover_map,
            scheduled_at=body.scheduled_at,
            ai_declaration=body.ai_declaration,
            allow_high_risk_auto_publish=body.allow_high_risk_auto_publish,
            initial_status=JobStatus(body.initial_status),
            jobs_spec=jobs_spec,
        )
        request.app.state.event_bus.publish("batch_created", batch)
        request.app.state.scheduler.notify()
        return BatchResponse(**batch)

    @app.get("/api/v1/batches", response_model=list[BatchResponse])
    def list_batches(request: Request) -> list[BatchResponse]:
        svc = _get_service(request)
        return [BatchResponse(**b) for b in svc.list_batches()]

    @app.get("/api/v1/batches/{batch_id}", response_model=BatchResponse)
    def get_batch(request: Request, batch_id: str) -> BatchResponse:
        svc = _get_service(request)
        return BatchResponse(**svc.get_batch(batch_id))

    @app.get("/api/v1/jobs", response_model=list[JobResponse])
    def list_jobs(
        request: Request,
        batch_id: str | None = Query(default=None),
        status: JobStatus | None = Query(default=None),
    ) -> list[JobResponse]:
        svc = _get_service(request)
        return [JobResponse(**j) for j in svc.list_jobs(batch_id=batch_id, status=status)]

    @app.get("/api/v1/jobs/{job_id}", response_model=JobResponse)
    def get_job(request: Request, job_id: str) -> JobResponse:
        svc = _get_service(request)
        return JobResponse(**svc.get_job(job_id))

    @app.get("/api/v1/jobs/{job_id}/logs", response_model=list[JobLogResponse])
    def get_job_logs(request: Request, job_id: str) -> list[JobLogResponse]:
        svc = _get_service(request)
        return [JobLogResponse(**entry) for entry in svc.get_job_logs(job_id)]

    @app.post("/api/v1/jobs/{job_id}/diagnostic-bundle", response_model=DiagnosticBundleResponse)
    def export_diagnostic_bundle(request: Request, job_id: str) -> DiagnosticBundleResponse:
        svc = _get_service(request)
        return DiagnosticBundleResponse(**svc.build_diagnostic_bundle(job_id))

    @app.post("/api/v1/jobs/{job_id}/retry", response_model=JobResponse)
    def retry_job(request: Request, job_id: str) -> JobResponse:
        svc = _get_service(request)
        updated = svc.retry_job(job_id)
        request.app.state.event_bus.publish("job_updated", updated)
        request.app.state.scheduler.notify()
        return JobResponse(**updated)

    @app.post("/api/v1/batches/{batch_id}/retry-failed", response_model=RetryFailedBatchResponse)
    def retry_failed_in_batch(request: Request, batch_id: str) -> RetryFailedBatchResponse:
        svc = _get_service(request)
        result = svc.retry_failed_in_batch(batch_id)
        request.app.state.event_bus.publish("batch_retried", result)
        request.app.state.scheduler.notify()
        return RetryFailedBatchResponse(**result)

    @app.post("/api/v1/jobs/{job_id}/resolve-unknown", response_model=JobResponse)
    def resolve_unknown_job(
        request: Request, job_id: str, body: ResolveUnknownRequest
    ) -> JobResponse:
        svc = _get_service(request)
        resolved = svc.resolve_unknown_job(
            job_id,
            JobStatus(body.resolution),
            work_id=body.work_id,
            work_url=body.work_url,
            error_code=body.error_code,
            error_detail=body.error_detail,
            note=body.note,
        )
        request.app.state.event_bus.publish("job_updated", resolved)
        return JobResponse(**resolved)

    @app.post("/api/v1/jobs/{job_id}/cancel", response_model=JobResponse)
    def cancel_job(
        request: Request,
        job_id: str,
        body: CancelJobRequest | None = None,
    ) -> JobResponse:
        svc = _get_service(request)
        reason = body.reason if body is not None else "Cancelled by user"
        request.app.state.scheduler.cancel_active(job_id)
        cancelled = svc.cancel_job(job_id, reason=reason)
        request.app.state.event_bus.publish("job_updated", cancelled)
        return JobResponse(**cancelled)

    async def _run_job_lifecycle_action(
        request: Request,
        job_id: str,
        action: str,
        *,
        permanent: bool = False,
    ) -> tuple[bool, str, str | None, list[dict[str, Any]], dict[str, Any]]:
        svc = _get_service(request)
        job = svc.get_job(job_id)
        account = svc.get_account(job["account_id"])
        adapter: SauAdapter = request.app.state.adapter
        preferred = detect_preferred_browser()
        payload = job.get("payload") or {}
        runner_req = RunnerRequest(
            action=action,  # type: ignore[arg-type]
            job_id=job_id,
            account_id=account["id"],
            platform=job["platform"],
            profile_dir=account["profile_dir"],
            chrome_executable=preferred.executable_path if preferred else None,
            proxy_url=svc.get_account_proxy_raw(account["id"]),
            work_id=job.get("work_id"),
            work_url=job.get("work_url"),
            permanent=permanent,
            dry_run=bool(payload.get("dry_run", False)),
            timeout_seconds=180,
        )
        events: list[dict[str, Any]] = []
        ok = False
        message = ""
        work_url = job.get("work_url")

        async def _collect(evt: RunnerEvent) -> None:
            nonlocal ok, message, work_url
            events.append(evt.model_dump(exclude_none=True))
            if evt.event == "receipt" and evt.status == "success":
                ok = True
                message = evt.message or "操作已完成"
                if evt.work_url:
                    work_url = evt.work_url
            elif evt.event == "error":
                message = evt.message or "操作失败"

        await adapter.run(runner_req, _collect)
        return ok, message, work_url, events, job

    @app.post("/api/v1/jobs/{job_id}/verify", response_model=JobActionResponse)
    async def verify_job_work(request: Request, job_id: str) -> JobActionResponse:
        ok, message, work_url, events, job = await _run_job_lifecycle_action(
            request, job_id, "verify_work"
        )
        updated = _get_service(request).apply_verify_result(
            job_id, ok=ok, work_url=work_url, message=message
        )
        request.app.state.event_bus.publish("job_updated", updated)
        return JobActionResponse(
            job_id=job_id,
            platform=job["platform"],
            ok=ok,
            status=updated["status"],
            message=message or ("线上核验通过" if ok else "未能确认线上作品状态"),
            work_url=updated.get("work_url"),
            events=events,
        )

    @app.post("/api/v1/jobs/{job_id}/publish-draft", response_model=JobActionResponse)
    async def publish_job_draft(request: Request, job_id: str) -> JobActionResponse:
        svc = _get_service(request)
        ok, message, work_url, events, job = await _run_job_lifecycle_action(
            request, job_id, "publish_draft"
        )
        svc.append_job_log(
            job_id,
            "info" if ok else "warning",
            f"草稿发布：{message or ('完成' if ok else '未完成')}",
        )
        updated = svc.apply_verify_result(job_id, ok=ok, work_url=work_url, message=message)
        request.app.state.event_bus.publish("job_updated", updated)
        return JobActionResponse(
            job_id=job_id,
            platform=job["platform"],
            ok=ok,
            status=updated["status"],
            message=message or ("草稿已发布" if ok else "草稿发布未完成"),
            work_url=updated.get("work_url"),
            events=events,
        )

    @app.post("/api/v1/jobs/{job_id}/delete-work", response_model=JobActionResponse)
    async def delete_job_work(
        request: Request,
        job_id: str,
        body: DeleteWorkRequest | None = None,
    ) -> JobActionResponse:
        permanent = bool(body.permanent) if body is not None else False
        ok, message, work_url, events, job = await _run_job_lifecycle_action(
            request, job_id, "delete_work", permanent=permanent
        )
        updated = _get_service(request).record_work_deleted(
            job_id,
            message=message or ("操作成功" if ok else "操作失败"),
            permanent=permanent,
        )
        request.app.state.event_bus.publish("job_updated", updated)
        return JobActionResponse(
            job_id=job_id,
            platform=job["platform"],
            ok=ok,
            status=updated["status"],
            message=message or ("已执行删除操作" if ok else "删除操作失败"),
            work_url=work_url,
            events=events,
        )

    @app.get("/api/v1/ai-providers", response_model=list[AIProviderResponse])
    def list_ai_providers(request: Request) -> list[AIProviderResponse]:
        svc = _get_service(request)
        return [AIProviderResponse(**p) for p in svc.list_ai_providers()]

    @app.post("/api/v1/ai-providers", response_model=AIProviderResponse)
    def upsert_ai_provider(
        request: Request, body: AIProviderUpsertRequest
    ) -> AIProviderResponse:
        svc = _get_service(request)
        provider = svc.upsert_ai_provider(
            provider_id=body.id,
            name=body.name,
            kind=body.kind,
            base_url=body.base_url,
            model=body.model,
            keychain_ref=body.keychain_ref,
            enabled=body.enabled,
        )
        return AIProviderResponse(**provider)

    return app
