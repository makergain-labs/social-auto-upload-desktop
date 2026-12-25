"""FastAPI application factory for the 撒豆自动投稿 (Sadou) local daemon."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import threading
import traceback
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from sadou import __version__
from sadou.account_locks import AccountBusyError, AccountLockManager
from sadou.adapters.sau_adapter import SauAdapter
from sadou.browser import (
    BROWSER_INSTALL_LINKS,
    detect_browsers,
    detect_preferred_browser,
    resolve_headless_browser_executable,
    windows_no_window_flags,
)
from sadou.config import Settings, ensure_secure_dir, exclude_from_macos_backup
from pydantic import BaseModel
from sadou.browser_sessions import ManualBrowserSessionManager
from sadou.db import Database
from sadou.events import EventBus
from sadou.login_sessions import DEFAULT_LOGIN_TIMEOUT_SECONDS, LoginSessionManager
from sadou.logging_store import (
    default_retention_days,
    export_logs_zip,
    prune_old_logs,
    setup_file_logging,
)
from sadou.notifier import Notifier
from sadou.policies import PLATFORM_POLICIES
from sadou.protocol import RunnerEvent, RunnerRequest
from sadou.sau_runner import has_syncable_local_cookies, is_account_mismatch_error
from sadou.scheduler import JobScheduler
from sadou.file_picker import pick_local_files
from sadou.spreadsheet import parse_spreadsheet_bytes
from sadou.schemas import (
    AccountActionResponse,
    AccountCreateRequest,
    AccountGroupCreateRequest,
    AccountGroupResponse,
    AccountGroupsReplaceRequest,
    AccountGroupUpdateRequest,
    AccountIdentityVerifyRequest,
    AccountResponse,
    AccountUpdateRequest,
    AIOptimizePublishRequest,
    AIOptimizePublishResponse,
    AIProviderResponse,
    AIProviderTestRequest,
    AIProviderTestResponse,
    AIProviderUpsertRequest,
    BatchCleanupRequest,
    BatchCreateRequest,
    PickFilesRequest,
    BatchResponse,
    BatchValidateRequest,
    BrowserInfoResponse,
    BrowserListResponse,
    BulkDismissAttentionRequest,
    BulkDismissAttentionResponse,
    CancelJobRequest,
    ClientErrorReportRequest,
    DeleteWorkRequest,
    DiagnosticBundleResponse,
    DismissAttentionRequest,
    ExtractCoversRequest,
    GroupMemberAddRequest,
    GroupMembersReplaceRequest,
    HealthResponse,
    JobActionResponse,
    JobEvidenceUpdateRequest,
    JobLogResponse,
    JobResponse,
    LocalDraftResponse,
    LocalDraftSaveRequest,
    LocalDraftVersionResponse,
    LoginActionRequest,
    LoginFocusResponse,
    LoginSessionResponse,
    LoginStartRequest,
    LogPruneRequest,
    MarkDraftPublishedRequest,
    NotificationSettingsRequest,
    NotificationSettingsResponse,
    NotificationTestRequest,
    OpenStorageDirRequest,
    OpenUrlRequest,
    PauseJobRequest,
    PublishTemplateCreateRequest,
    PublishTemplateResponse,
    PublishTemplateUpdateRequest,
    RelinkMediaRequest,
    RescheduleJobRequest,
    ResolveUnknownRequest,
    RetryFailedBatchResponse,
    SystemLogResponse,
    AppKvPutRequest,
    AppKvResponse,
    TelemetryJobReportRequest,
    TelemetrySettingsUpdateRequest,
    UpdateCheckRequest,
    UpdateDownloadRequest,
    UpdateInstallRequest,
    UpdateSettingsRequest,
    ThreadsCredentialsStatusResponse,
    ThreadsCredentialsUpdateRequest,
    ThreadsOAuthExchangeRequest,
    XCredentialsStatusResponse,
    XCredentialsUpdateRequest,
    XOAuth2AuthorizeRequest,
    YouTubeCredentialsStatusResponse,
    YouTubeCredentialsUpdateRequest,
    YouTubeOAuth2AuthorizeRequest,
)
from sadou.security import LocalSecurityMiddleware
from sadou.service import ControlPlaneService
from sadou.telemetry import TelemetryManager
from sadou.updater import UpdateBusyError, UpdateManager
from sadou.state_machine import (
    DuplicateJobError,
    InvalidTransitionError,
    JobStatus,
    NotFoundError,
)


logger = logging.getLogger("sadou.api")

_KEY_API_PREFIXES = (
    "/api/v1/batches",
    "/api/v1/accounts",
    "/api/v1/jobs",
    "/api/v1/updates",
)


def _get_service(request: Request) -> ControlPlaneService:
    return request.app.state.service


def _should_persist_api_warning(path: str) -> bool:
    return any(path.startswith(prefix) for prefix in _KEY_API_PREFIXES)


def _safe_append_system_log(request: Request, **kwargs: Any) -> None:
    svc = getattr(request.app.state, "service", None)
    if svc is None:
        return
    try:
        svc.append_system_log(**kwargs)
    except Exception:
        logger.exception("Failed to write system_logs entry")


def _format_events_transcript(
    events: list[dict[str, Any]],
    *,
    exit_code: int | None = None,
    stderr_tail: str = "",
) -> str:
    lines: list[str] = []
    for evt in events:
        etype = evt.get("event", "")
        if etype == "log":
            lvl = str(evt.get("level") or "info").upper()
            lines.append(f"[{lvl}] {evt.get('message') or ''}")
        elif etype == "progress":
            lines.append(f"[PROGRESS {evt.get('percent', 0)}%] {evt.get('phase') or ''}")
        elif etype == "waiting_human":
            lines.append(f"[WAITING_HUMAN:{evt.get('reason') or ''}] {evt.get('message') or ''}")
        elif etype == "commit_point":
            lines.append(f"[COMMIT_POINT] {evt.get('message') or ''}")
        elif etype == "error":
            lines.append(f"[ERROR:{evt.get('code') or ''}] {evt.get('message') or ''}")
        elif etype == "receipt":
            lines.append(f"[RECEIPT:{evt.get('status') or ''}] {evt.get('message') or ''}")
    if exit_code is not None:
        lines.append(f"[EXIT_CODE] {exit_code}")
    if stderr_tail:
        lines.append(f"[STDERR]\n{stderr_tail}")
    return "\n".join(lines)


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


class _RetryJobRequest(BaseModel):
    switch_to_immediate: bool = False


class _OpenBrowserRequest(BaseModel):
    url: str | None = None


class _EmbeddedReleaseRequest(BaseModel):
    lease_id: str | None = None


class _EmbeddedSyncRequest(BaseModel):
    lease_id: str | None = None
    base_injected_keys: list[str] = []
    cookies: list[dict[str, Any]] = []
    origins: dict[str, Any] = {}


class _OpenBrowserResponse(BaseModel):
    account_id: str
    platform: str
    display_name: str | None = None
    ok: bool
    already_open: bool = False
    refreshed: bool | None = None
    url: str
    pid: int | None = None
    message: str


def create_app(
    settings: Settings,
    *,
    token: str,
    bound_port: int | None = None,
    enable_scheduler: bool = False,
    runner_command: list[str] | None = None,
    max_transient_retries: int = 1,
) -> FastAPI:
    """Create the authenticated FastAPI control plane application."""
    port = bound_port if bound_port is not None else settings.port
    allowed_host = f"127.0.0.1:{port}"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ensure_secure_dir(settings.home_dir, mode=0o700)
        ensure_secure_dir(settings.profiles_dir, mode=0o700)
        ensure_secure_dir(settings.logs_dir, mode=0o700)
        ensure_secure_dir(settings.failures_dir, mode=0o700)
        ensure_secure_dir(settings.media_dir, mode=0o700)
        ensure_secure_dir(settings.updates_dir, mode=0o700)
        ensure_secure_dir(settings.backups_dir, mode=0o700)
        ensure_secure_dir(settings.evidence_dir, mode=0o700)
        exclude_from_macos_backup(settings.logs_dir)
        exclude_from_macos_backup(settings.updates_dir)
        exclude_from_macos_backup(settings.media_dir / ".thumbs")
        exclude_from_macos_backup(settings.engine_logs_dir)
        setup_file_logging(settings.logs_dir)
        db = Database(settings.db_path)
        db.init_schema()
        service = ControlPlaneService(db, settings.profiles_dir)
        moved_profiles = service.reconcile_moved_profiles()
        service.sync_placeholder_display_names()
        recovery_summary = service.recover_stale_jobs()
        log_prune_summary = prune_old_logs(
            settings.logs_dir,
            db,
            retention_days=default_retention_days(),
            engine_logs_dir=settings.engine_logs_dir,
        )
        cache_prune_summary = service.prune_expired_cache(
            settings,
            retention_days=default_retention_days(),
        )
        try:
            service.append_system_log(
                level="info",
                category="system",
                action="daemon_start",
                message=f"Daemon started (v{__version__})",
                detail=json.dumps(
                    {
                        "version": __version__,
                        "recovery_summary": recovery_summary,
                        "moved_profiles": moved_profiles,
                        "log_prune_summary": log_prune_summary,
                        "cache_prune_summary": cache_prune_summary,
                    },
                    ensure_ascii=False,
                ),
            )
        except Exception:
            logger.exception("Failed to log daemon_start")
        notifier = Notifier(service)
        event_bus = EventBus()
        telemetry = TelemetryManager(service=service, event_bus=event_bus)
        try:
            telemetry._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        updater = UpdateManager(
            service=service,
            event_bus=event_bus,
            updates_dir=settings.updates_dir,
        )
        try:
            updater.prune_installed_updates()
        except Exception:
            logger.debug("Failed to prune installed updates", exc_info=True)
        adapter = SauAdapter(runner_command=runner_command)
        account_locks = AccountLockManager()
        profile_conflicts = service.audit_profile_dir_conflicts()
        manual_browsers = ManualBrowserSessionManager(
            service=service,
            account_locks=account_locks,
            event_bus=event_bus,
        )
        login_sessions = LoginSessionManager(
            service=service,
            adapter=adapter,
            event_bus=event_bus,
            account_locks=account_locks,
            adapter_provider=lambda: app.state.adapter,
        )
        raw_max_conc = os.environ.get("SAU_MAX_CONCURRENCY", "").strip()
        try:
            max_concurrency = max(1, min(8, int(raw_max_conc))) if raw_max_conc else 2
        except ValueError:
            max_concurrency = 2
        scheduler = JobScheduler(
            service=service,
            adapter=adapter,
            event_bus=event_bus,
            notifier=notifier,
            telemetry=telemetry,
            logs_dir=settings.logs_dir,
            settings=settings,
            check_media_exists=True,
            max_concurrency=max_concurrency,
            max_transient_retries=max_transient_retries,
            on_job_settled=updater.notify_job_settled,
            account_locks=account_locks,
        )
        account_locks.set_on_release(lambda _aid: scheduler.wake())
        app.state.settings = settings
        app.state.db = db
        app.state.service = service
        app.state.notifier = notifier
        app.state.telemetry = telemetry
        app.state.recovery_summary = recovery_summary
        app.state.profile_conflicts = profile_conflicts
        app.state.log_prune_summary = log_prune_summary
        app.state.event_bus = event_bus
        app.state.updater = updater
        app.state.adapter = adapter
        app.state.account_locks = account_locks
        app.state.manual_browsers = manual_browsers
        app.state.login_sessions = login_sessions
        app.state.scheduler = scheduler
        if enable_scheduler:
            scheduler.start()
            updater.start()
            telemetry.start()
        try:
            yield
        finally:
            logger.info("Daemon shutting down (v%s)", __version__)
            await login_sessions.stop_all()
            await manual_browsers.shutdown()
            if enable_scheduler:
                await telemetry.stop()
                await updater.stop()
                await scheduler.stop()
            db.close()

    app = FastAPI(
        title="撒豆自动投稿 Control Plane",
        version=__version__,
        lifespan=lifespan,
    )

    app.add_middleware(
        LocalSecurityMiddleware,
        token=token,
        allowed_host=allowed_host,
        allowed_origins=settings.allowed_origins,
    )

    @app.exception_handler(AccountBusyError)
    async def handle_account_busy(request: Request, exc: AccountBusyError) -> JSONResponse:
        logger.warning("409 account busy %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(NotFoundError)
    async def handle_not_found(request: Request, exc: NotFoundError) -> JSONResponse:
        logger.warning("404 %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(InvalidTransitionError)
    async def handle_invalid_transition(
        request: Request, exc: InvalidTransitionError
    ) -> JSONResponse:
        logger.warning("409 %s %s: %s", request.method, request.url.path, exc)
        if _should_persist_api_warning(request.url.path):
            _safe_append_system_log(
                request,
                level="warning",
                category="api",
                action=f"{request.method} {request.url.path}",
                message=str(exc),
                detail="HTTP 409 InvalidTransitionError",
            )
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(DuplicateJobError)
    async def handle_duplicate_job(request: Request, exc: DuplicateJobError) -> JSONResponse:
        logger.warning("409 duplicate %s %s: %s", request.method, request.url.path, exc)
        if _should_persist_api_warning(request.url.path):
            _safe_append_system_log(
                request,
                level="warning",
                category="api",
                action=f"{request.method} {request.url.path}",
                job_id=exc.existing_job_id,
                message=str(exc),
                detail=f"HTTP 409 DuplicateJobError existing_status={exc.existing_status}",
            )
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
    async def handle_value_error(request: Request, exc: ValueError) -> JSONResponse:
        logger.warning("400 %s %s: %s", request.method, request.url.path, exc)
        if _should_persist_api_warning(request.url.path):
            _safe_append_system_log(
                request,
                level="warning",
                category="api",
                action=f"{request.method} {request.url.path}",
                message=str(exc),
                detail="HTTP 400 ValueError",
            )
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errs = exc.errors()
        safe_errs = [
            {
                "loc": list(e.get("loc", [])),
                "type": str(e.get("type", "")),
                "msg": str(e.get("msg", "")),
            }
            for e in errs
        ]
        summary = "; ".join(
            f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}"
            for e in safe_errs[:5]
        )
        logger.warning("422 %s %s: %s", request.method, request.url.path, summary)
        if _should_persist_api_warning(request.url.path):
            _safe_append_system_log(
                request,
                level="warning",
                category="api",
                action=f"{request.method} {request.url.path}",
                message=f"请求参数校验失败：{summary}",
                detail=json.dumps(safe_errs, ensure_ascii=False),
            )
        return JSONResponse(status_code=422, content={"detail": safe_errs})

    @app.exception_handler(UpdateBusyError)
    async def handle_update_busy(request: Request, exc: UpdateBusyError) -> JSONResponse:
        logger.warning("409 update_busy %s %s: %s", request.method, request.url.path, exc)
        _safe_append_system_log(
            request,
            level="warning",
            category="updater",
            action=f"{request.method} {request.url.path}",
            message=str(exc),
            detail=f"blocking_job_ids={exc.job_ids}",
        )
        return JSONResponse(
            status_code=409,
            content={
                "detail": str(exc),
                "blocking_job_ids": exc.job_ids,
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
        tb = traceback.format_exc()
        logger.exception("500 %s %s: %s", request.method, request.url.path, exc)
        _safe_append_system_log(
            request,
            level="error",
            category="api",
            action=f"{request.method} {request.url.path}",
            error_code="engine_bug",
            message=f"{type(exc).__name__}: {exc}",
            detail=tb,
        )
        return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})

    @app.get("/health", response_model=HealthResponse)
    def health(request: Request) -> HealthResponse:
        db: Database = request.app.state.db
        preferred = detect_preferred_browser()
        updater = getattr(request.app.state, "updater", None)
        effective_version = (
            updater.build_info.version
            if updater is not None and getattr(updater, "build_info", None) is not None
            else __version__
        )
        return HealthResponse(
            status="ok",
            version=effective_version,
            db_journal_mode=db.journal_mode(),
            recovery_summary=request.app.state.recovery_summary,
            browser_detected=preferred is not None,
        )

    @app.post("/api/v1/daemon/shutdown")
    def shutdown_daemon(request: Request) -> dict[str, Any]:
        """Graceful shutdown hook for installers and desktop shell teardown."""
        callback = getattr(request.app.state, "shutdown_callback", None)

        def _stop() -> None:
            if callable(callback):
                try:
                    callback()
                    return
                except Exception:
                    logger.exception("Graceful shutdown callback failed")
            if os.name == "nt":
                os._exit(0)
            try:
                os.kill(os.getpid(), signal.SIGTERM)
            except OSError:
                os._exit(0)

        timer = threading.Timer(0.1, _stop)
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

    @app.get("/api/v1/system/selector-registry")
    def get_selector_registry(request: Request) -> dict[str, Any]:
        from sadou.upstream_bridge import VENDORED_SAU_DIR

        vendor_str = str(VENDORED_SAU_DIR)
        if vendor_str not in sys.path:
            sys.path.insert(0, vendor_str)
        from utils.selector_registry import inspect_selector_registry

        return inspect_selector_registry(
            request.app.state.settings.selector_registry_override_path
        )

    @app.get("/api/v1/system/storage")
    def get_storage(request: Request) -> dict[str, Any]:
        svc = _get_service(request)
        return svc.storage_summary(request.app.state.settings)

    @app.post("/api/v1/system/storage/clean-media")
    def clean_storage_media(request: Request) -> dict[str, Any]:
        svc = _get_service(request)
        return svc.clean_orphan_media(request.app.state.settings)

    @app.post("/api/v1/system/storage/open-dir")
    def open_storage_dir(request: Request, body: OpenStorageDirRequest | None = None) -> dict[str, Any]:
        target = body.target if body is not None else "home"
        settings = request.app.state.settings
        target_map = {
            "home": settings.home_dir,
            "logs": settings.logs_dir,
            "profiles": settings.profiles_dir,
        }
        target_dir = target_map[target]
        ensure_secure_dir(target_dir)
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(target_dir)])
        elif sys.platform == "win32":
            os.startfile(str(target_dir))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target_dir)])
        return {"ok": True, "path": str(target_dir)}

    @app.post("/api/v1/system/open-url")
    def open_external_url_endpoint(body: OpenUrlRequest) -> dict[str, Any]:
        raw = body.url.strip()
        if any(ch in raw for ch in ("\r", "\n", "\x00")):
            raise HTTPException(status_code=400, detail="链接包含非法字符")
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise HTTPException(status_code=400, detail="仅支持打开 http/https 链接")
        if sys.platform == "darwin":
            subprocess.Popen(["open", raw])
        elif sys.platform == "win32":
            os.startfile(raw)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", raw])
        return {"ok": True, "url": raw}

    @app.post("/api/v1/system/pick-files")
    async def system_pick_files(body: PickFilesRequest | None = None) -> dict[str, Any]:
        req = body or PickFilesRequest()
        return await asyncio.to_thread(
            pick_local_files,
            multiple=req.multiple,
            directory=req.directory,
            title=req.title,
            extensions=req.extensions or None,
        )

    @app.post("/api/v1/logs/prune")
    def prune_logs(request: Request, body: LogPruneRequest | None = None) -> dict[str, int]:
        days = body.retention_days if body is not None else default_retention_days()
        return prune_old_logs(
            request.app.state.settings.logs_dir,
            request.app.state.db,
            retention_days=days,
            engine_logs_dir=request.app.state.settings.engine_logs_dir,
        )

    @app.get("/api/v1/logs/export")
    def download_logs_zip(request: Request) -> Response:
        data = export_logs_zip(
            request.app.state.settings.logs_dir,
            request.app.state.db,
            retention_days=default_retention_days(),
            engine_logs_dir=request.app.state.settings.engine_logs_dir,
        )
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="sadou-logs.zip"'},
        )

    @app.get("/api/v1/logs/system", response_model=list[SystemLogResponse])
    def list_system_logs(
        request: Request,
        category: str | None = Query(default=None),
        account_id: str | None = Query(default=None),
        platform: str | None = Query(default=None),
        job_id: str | None = Query(default=None),
        level: str | None = Query(default=None),
        q: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> list[SystemLogResponse]:
        svc = _get_service(request)
        rows = svc.list_system_logs(
            category=category,
            account_id=account_id,
            platform=platform,
            job_id=job_id,
            level=level,
            q=q,
            limit=limit,
        )
        return [SystemLogResponse(**r) for r in rows]

    @app.post("/api/v1/logs/client-error")
    def report_client_error(
        request: Request, body: ClientErrorReportRequest
    ) -> dict[str, Any]:
        svc = _get_service(request)
        detail_parts: list[str] = []
        if body.context:
            detail_parts.append(f"context={json.dumps(body.context, ensure_ascii=False, default=str)}")
        if body.stack:
            detail_parts.append(body.stack)
        entry = svc.append_system_log(
            level="error",
            category="frontend",
            action=body.source[:80],
            message=body.message[:2000],
            detail="\n".join(detail_parts),
        )
        telemetry: TelemetryManager | None = getattr(request.app.state, "telemetry", None)
        if telemetry is not None:
            telemetry.report_crash(
                source="frontend",
                summary=f"{body.source}: {body.message}",
            )
        return {"recorded": True, "id": entry["id"]}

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
        update_proxy = bool(body.clear_proxy) or ("proxy_url" in fields)
        next_proxy = None if body.clear_proxy else body.proxy_url
        account = svc.update_account(
            account_id,
            display_name=body.display_name if "display_name" in fields else None,
            group_id=body.group_id,
            update_group="group_id" in fields,
            group_ids=body.group_ids,
            update_groups="group_ids" in fields,
            proxy_url=next_proxy,
            update_proxy=update_proxy,
            notes=body.notes if "notes" in fields else None,
        )
        request.app.state.event_bus.publish("account_updated", account)
        return AccountResponse(**account)

    @app.get("/api/v1/accounts/{account_id}/x-credentials", response_model=XCredentialsStatusResponse)
    def get_x_credentials(request: Request, account_id: str) -> XCredentialsStatusResponse:
        svc = _get_service(request)
        return XCredentialsStatusResponse(**svc.get_x_credentials_status(account_id))

    @app.put("/api/v1/accounts/{account_id}/x-credentials", response_model=XCredentialsStatusResponse)
    async def save_x_credentials(
        request: Request, account_id: str, body: XCredentialsUpdateRequest
    ) -> XCredentialsStatusResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="保存 X 凭证")
        lease = locks.try_acquire(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="x_credentials",
            owner_id=f"xcred_{uuid.uuid4().hex[:8]}",
            label="保存 X 凭证",
        )
        try:
            payload_dict = body.model_dump()
            has_token_update = bool(
                (body.oauth2_access_token or "").strip() or (body.oauth2_refresh_token or "").strip()
            )
            if has_token_update and not body.verify_now:
                # Quarantine account before installing unverified replacement tokens.
                frozen_acc, _paused_ids, _fts = svc.freeze_account_for_login(
                    account_id,
                    reason="手动更换 X 凭证，待在线验证通过后恢复",
                )
                request.app.state.event_bus.publish("account_updated", frozen_acc)
                status = svc.save_x_credentials(account_id, payload_dict)
                status["verified"] = False
                status["verify_message"] = "已保存凭证，但尚未在线验证；账号已暂时隔离，验证通过后恢复自动发布"
                return XCredentialsStatusResponse(**status)

            if has_token_update and body.verify_now:
                import tempfile

                cand_dir_obj = tempfile.TemporaryDirectory(
                    prefix=".x_cred_cand_",
                    dir=account["profile_dir"],
                )
                try:
                    cand_dir = Path(cand_dir_obj.name)
                    cand_creds = cand_dir / "x_credentials.json"
                    svc.save_x_credentials(account_id, payload_dict, target_path=cand_creds)
                    adapter: SauAdapter = request.app.state.adapter
                    runner_req = RunnerRequest(
                        action="check_account",
                        job_id=f"check_{account_id}",
                        account_id=account_id,
                        platform="x",
                        profile_dir=str(cand_dir),
                        chrome_executable=None,
                        proxy_url=svc.get_account_proxy_raw(account_id),
                        verify_online=True,
                        timeout_seconds=60,
                    )
                    events: list[dict[str, Any]] = []
                    ok = False
                    saw_error = False
                    receipt_message = ""
                    error_message = ""
                    message = ""
                    error_code: str | None = None
                    exit_code: int | None = None
                    stderr_tail = ""

                    async def _collect(evt: RunnerEvent) -> None:
                        nonlocal ok, saw_error, receipt_message, error_message, message, error_code
                        events.append(evt.model_dump(exclude_none=True))
                        if evt.event == "receipt" and evt.status == "success":
                            if not saw_error:
                                ok = True
                                receipt_message = evt.message or "X API 验证通过"
                        elif evt.event == "error":
                            saw_error = True
                            ok = False
                            error_code = evt.code
                            error_message = evt.message or "X API 验证失败"

                    try:
                        result = await adapter.run(runner_req, _collect)
                        exit_code = getattr(result, "exit_code", None)
                        stderr_tail = getattr(result, "stderr_tail", "") or ""
                        if bool(getattr(result, "saw_error", False)) or (exit_code is not None and exit_code != 0):
                            ok = False
                        message = (
                            receipt_message
                            if ok
                            else (error_message or f"X API 验证未通过（exit_code={exit_code}）")
                        )
                    except Exception as exc:
                        ok = False
                        tb = traceback.format_exc()
                        message = f"X API 验证异常：{exc}"
                        error_code = "engine_bug"
                        _safe_append_system_log(
                            request,
                            level="error",
                            category="account_check",
                            action="verify_x_credentials",
                            platform="x",
                            account_id=account_id,
                            error_code=error_code,
                            message=message,
                            detail=tb,
                        )
                    else:
                        transcript = _format_events_transcript(events, exit_code=exit_code, stderr_tail=stderr_tail)
                        _safe_append_system_log(
                            request,
                            level="info" if ok else "warning",
                            category="account_check",
                            action="verify_x_credentials",
                            platform="x",
                            account_id=account_id,
                            error_code=None if ok else (error_code or "auth_required"),
                            message=message or ("X API 验证通过" if ok else "X API 验证失败"),
                            detail=transcript,
                        )

                    if ok:
                        existing_uid = str(account.get("platform_uid") or "").strip()
                        cand_uid = ""
                        try:
                            cand_obj = json.loads(cand_creds.read_text(encoding="utf-8"))
                            if isinstance(cand_obj, dict):
                                cand_uid = str(cand_obj.get("user_id") or "").strip()
                        except (OSError, ValueError):
                            cand_uid = ""
                        if existing_uid and (not cand_uid or cand_uid != existing_uid):
                            frozen_acc, _pids, _fts = svc.freeze_account_for_login(
                                account_id,
                                reason="待验证 X 凭证身份与原绑定 UID 不一致或缺失，已阻止替换",
                            )
                            request.app.state.event_bus.publish("account_updated", frozen_acc)
                            status = svc.get_x_credentials_status(account_id)
                            status["verified"] = False
                            status["verify_message"] = (
                                f"新凭证身份（{cand_uid or '未知'}）与原绑定 UID（{existing_uid}）不一致，已拒绝替换并暂停待发任务"
                            )
                            return XCredentialsStatusResponse(**status)
                        live_creds = Path(account["profile_dir"]) / "x_credentials.json"
                        cand_creds.replace(live_creds)
                        id_res = svc.check_identity_change_and_apply(
                            account_id,
                            expected_previous_uid=existing_uid or None,
                        )
                        updated = id_res["account"]
                        if not id_res.get("ok"):
                            ok = False
                            message = str(id_res.get("message") or "检测到账号身份异常，已暂停任务")
                        request.app.state.event_bus.publish("account_updated", updated)
                    else:
                        status = svc.get_x_credentials_status(account_id)
                        status["verified"] = False
                        status["verify_message"] = message or "X API 验证失败，未覆盖原有凭证"
                        return XCredentialsStatusResponse(**status)
                    status = svc.get_x_credentials_status(account_id)
                    status["verified"] = ok
                    status["verify_message"] = message or ("X API 验证通过" if ok else "X API 验证失败")
                    return XCredentialsStatusResponse(**status)
                finally:
                    cand_dir_obj.cleanup()

            status = svc.save_x_credentials(account_id, payload_dict, reset_identity_on_token_change=False)
            return XCredentialsStatusResponse(**status)
        finally:
            locks.release(lease)

    @app.post("/api/v1/accounts/{account_id}/x-oauth2/authorize", response_model=XCredentialsStatusResponse)
    async def authorize_x_oauth2(
        request: Request, account_id: str, body: XOAuth2AuthorizeRequest
    ) -> XCredentialsStatusResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="X OAuth 2.0 授权")
        lease = locks.try_acquire(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="x_oauth2",
            owner_id=f"xo2_{uuid.uuid4().hex[:8]}",
            label="X OAuth 2.0 授权",
        )
        try:
            if body.oauth2_client_id or body.oauth2_client_secret:
                svc.save_x_credentials(
                    account_id,
                    {
                        "oauth2_client_id": body.oauth2_client_id,
                        "oauth2_client_secret": body.oauth2_client_secret,
                    },
                )
            creds_path, client_id, client_secret = svc.get_x_oauth2_client_raw(account_id)
            if not client_id:
                raise ValueError("请先填写 X OAuth 2.0 Client ID")

            frozen_acc, paused_ids, freeze_ts = svc.freeze_account_for_login(
                account_id,
                reason="正在进行 X OAuth 2.0 重新授权，待身份核验通过后恢复",
            )
            request.app.state.event_bus.publish("account_updated", frozen_acc)
            initial_uid = str(account.get("platform_uid") or "").strip() or None

            from sadou.upstream_bridge import VENDORED_SAU_DIR

            if str(VENDORED_SAU_DIR) not in sys.path:
                sys.path.insert(0, str(VENDORED_SAU_DIR))
            from uploader.x_uploader.main import run_oauth2_pkce_login
            import tempfile
            import threading

            proxy_url = svc.get_account_proxy_raw(account_id)
            cancel_evt = threading.Event()
            cand_dir_obj = tempfile.TemporaryDirectory(
                prefix=".x_cred_cand_",
                dir=account["profile_dir"],
            )
            worker_task: asyncio.Task[dict[str, Any]] | None = None
            keep_lease = False
            try:
                cand_creds = Path(cand_dir_obj.name) / "x_credentials.json"
                if creds_path.is_file():
                    try:
                        cand_creds.write_bytes(creds_path.read_bytes())
                    except OSError:
                        pass
                worker_task = asyncio.create_task(
                    asyncio.to_thread(
                        run_oauth2_pkce_login,
                        cand_creds,
                        client_id=client_id,
                        client_secret=client_secret,
                        port=body.port,
                        proxy=proxy_url,
                        timeout_seconds=body.timeout_seconds,
                        cancel_event=cancel_evt,
                    )
                )
                try:
                    res = await asyncio.shield(worker_task)
                except asyncio.CancelledError:
                    keep_lease = True
                    cancel_evt.set()
                    try:
                        await asyncio.wait_for(asyncio.shield(worker_task), timeout=5.0)
                    except (asyncio.TimeoutError, Exception):
                        pass
                    if worker_task.done():
                        keep_lease = False
                    raise
                except Exception as exc:
                    tb = traceback.format_exc()
                    _safe_append_system_log(
                        request,
                        level="error",
                        category="account_login",
                        action="x_oauth2_authorize",
                        platform="x",
                        account_id=account_id,
                        error_code="auth_required",
                        message=f"X OAuth 2.0 授权失败：{exc}",
                        detail=tb,
                    )
                    updated = svc.update_account_health(account_id, "auth_required", mark_ok=False)
                    request.app.state.event_bus.publish("account_updated", updated)
                    status = svc.get_x_credentials_status(account_id)
                    status["verified"] = False
                    status["verify_message"] = str(exc)
                    return XCredentialsStatusResponse(**status)

                cand_uid = str(res.get("user_id") or "").strip()
                if initial_uid and (not cand_uid or cand_uid != initial_uid):
                    err_msg = (
                        f"X OAuth 2.0 授权身份（{cand_uid or '未知'}）与原绑定 UID（{initial_uid}）不一致，"
                        "已拒绝替换凭证并暂停待发任务"
                    )
                    _safe_append_system_log(
                        request,
                        level="error",
                        category="account_login",
                        action="x_oauth2_authorize",
                        platform="x",
                        account_id=account_id,
                        error_code="platform_risk",
                        message=err_msg,
                    )
                    status = svc.get_x_credentials_status(account_id)
                    status["verified"] = False
                    status["verify_message"] = err_msg
                    return XCredentialsStatusResponse(**status)

                cand_creds.replace(creds_path)
                id_res = svc.check_identity_change_and_apply(
                    account_id,
                    expected_previous_uid=initial_uid,
                )
                updated = id_res["account"]
                request.app.state.event_bus.publish("account_updated", updated)
                status = svc.get_x_credentials_status(account_id)
                if not id_res.get("ok"):
                    err_msg = str(id_res.get("message") or "检测到账号身份异常，已暂停任务")
                    _safe_append_system_log(
                        request,
                        level="error",
                        category="account_login",
                        action="x_oauth2_authorize",
                        platform="x",
                        account_id=account_id,
                        error_code="platform_risk",
                        message=err_msg,
                    )
                    status["verified"] = False
                    status["verify_message"] = err_msg
                    return XCredentialsStatusResponse(**status)

                if str(updated.get("platform_uid") or "").strip():
                    for rjob in svc.unpause_jobs_after_login_verified(
                        account_id, paused_ids, expected_updated_at=freeze_ts
                    ):
                        request.app.state.event_bus.publish("job_updated", rjob)
                uname = res.get("username") or status.get("username")
                ok_msg = f"已完成 X OAuth 2.0 授权（@{uname}）" if uname else "已完成 X OAuth 2.0 授权"
                _safe_append_system_log(
                    request,
                    level="info",
                    category="account_login",
                    action="x_oauth2_authorize",
                    platform="x",
                    account_id=account_id,
                    message=ok_msg,
                )
                status["verified"] = True
                status["verify_message"] = ok_msg
                return XCredentialsStatusResponse(**status)
            finally:
                if keep_lease and worker_task is not None and not worker_task.done():
                    def _release_when_done(_t: asyncio.Future[Any], _l: Any = lease) -> None:
                        try:
                            cand_dir_obj.cleanup()
                        finally:
                            locks.release(_l)
                    worker_task.add_done_callback(_release_when_done)
                else:
                    keep_lease = False
                    cand_dir_obj.cleanup()
        finally:
            if not locals().get("keep_lease", False):
                locks.release(lease)

    @app.delete("/api/v1/accounts/{account_id}/x-credentials", response_model=XCredentialsStatusResponse)
    def delete_x_credentials(request: Request, account_id: str) -> XCredentialsStatusResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="删除 X 凭证")
        with locks.hold(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="x_credentials_delete",
            owner_id=f"xdel_{uuid.uuid4().hex[:8]}",
            label="删除 X 凭证",
        ):
            result = svc.delete_x_credentials(account_id)
        request.app.state.event_bus.publish("account_updated", result["account"])
        return XCredentialsStatusResponse(**result["status"])

    def _ensure_vendored_sau_on_path() -> None:
        from sadou.upstream_bridge import VENDORED_SAU_DIR

        if str(VENDORED_SAU_DIR) not in sys.path:
            sys.path.insert(0, str(VENDORED_SAU_DIR))

    # --- YouTube Data API v3 credentials & OAuth 2.0 PKCE ---

    @app.get("/api/v1/accounts/{account_id}/youtube-credentials", response_model=YouTubeCredentialsStatusResponse)
    def get_youtube_credentials(request: Request, account_id: str) -> YouTubeCredentialsStatusResponse:
        svc = _get_service(request)
        return YouTubeCredentialsStatusResponse(**svc.get_youtube_credentials_status(account_id))

    @app.put("/api/v1/accounts/{account_id}/youtube-credentials", response_model=YouTubeCredentialsStatusResponse)
    async def save_youtube_credentials(
        request: Request, account_id: str, body: YouTubeCredentialsUpdateRequest
    ) -> YouTubeCredentialsStatusResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="保存 YouTube API 凭据")
        lease = locks.try_acquire(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="youtube_credentials",
            owner_id=f"ytcred_{uuid.uuid4().hex[:8]}",
            label="保存 YouTube API 凭据",
        )
        try:
            payload_dict = body.model_dump()
            has_token_update = bool(
                (body.access_token or "").strip() or (body.refresh_token or "").strip()
            )
            if has_token_update and body.verify_now:
                import tempfile

                _ensure_vendored_sau_on_path()
                from uploader.youtube_uploader.api import youtube_api_check_auth

                cand_dir_obj = tempfile.TemporaryDirectory(
                    prefix=".yt_cred_cand_",
                    dir=account["profile_dir"],
                )
                try:
                    cand_creds = Path(cand_dir_obj.name) / "youtube_api_credentials.json"
                    svc.save_youtube_credentials(account_id, payload_dict, target_path=cand_creds)
                    proxy_url = svc.get_account_proxy_raw(account_id)
                    try:
                        info = await asyncio.to_thread(
                            youtube_api_check_auth,
                            cand_creds,
                            proxy=proxy_url,
                        )
                    except Exception as exc:
                        status = svc.get_youtube_credentials_status(account_id)
                        status["verified"] = False
                        status["verify_message"] = f"YouTube API 校验失败，未覆盖原凭据：{exc}"
                        return YouTubeCredentialsStatusResponse(**status)

                    existing_uid = str(account.get("platform_uid") or "").strip()
                    cand_cid = str(info.get("channel_id") or "").strip()
                    cand_uid = f"yt_channel:{cand_cid}" if cand_cid else ""
                    if existing_uid and cand_uid and cand_uid != existing_uid:
                        status = svc.get_youtube_credentials_status(account_id)
                        status["verified"] = False
                        status["verify_message"] = (
                            f"新凭据对应频道（{cand_uid}）与当前绑定频道（{existing_uid}）不一致，已阻止覆盖"
                        )
                        return YouTubeCredentialsStatusResponse(**status)

                    live_creds = Path(account["profile_dir"]) / "youtube_api_credentials.json"
                    cand_creds.replace(live_creds)
                    id_res = svc.check_identity_change_and_apply(
                        account_id,
                        expected_previous_uid=existing_uid or None,
                    )
                    updated = svc.update_account_health(account_id, "ok", mark_ok=True) if id_res.get("ok") else id_res["account"]
                    request.app.state.event_bus.publish("account_updated", updated)
                    status = svc.get_youtube_credentials_status(account_id)
                    status["verified"] = bool(id_res.get("ok"))
                    ctitle = info.get("channel_title") or cand_cid or "已验证"
                    status["verify_message"] = (
                        f"YouTube Data API v3 验证通过（{ctitle}）"
                        if id_res.get("ok")
                        else str(id_res.get("message") or "检测到频道身份异常")
                    )
                    return YouTubeCredentialsStatusResponse(**status)
                finally:
                    cand_dir_obj.cleanup()

            status = svc.save_youtube_credentials(account_id, payload_dict, reset_identity_on_token_change=False)
            return YouTubeCredentialsStatusResponse(**status)
        finally:
            locks.release(lease)

    @app.post("/api/v1/accounts/{account_id}/youtube-oauth2/authorize", response_model=YouTubeCredentialsStatusResponse)
    async def authorize_youtube_oauth2(
        request: Request, account_id: str, body: YouTubeOAuth2AuthorizeRequest
    ) -> YouTubeCredentialsStatusResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="YouTube OAuth 2.0 授权")
        lease = locks.try_acquire(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="youtube_oauth2",
            owner_id=f"yto2_{uuid.uuid4().hex[:8]}",
            label="YouTube OAuth 2.0 授权",
        )
        try:
            if body.client_id or body.client_secret or body.client_secret_json:
                svc.save_youtube_credentials(
                    account_id,
                    {
                        "client_id": body.client_id,
                        "client_secret": body.client_secret,
                        "client_secret_json": body.client_secret_json,
                    },
                )
            creds_path, client_id, client_secret = svc.get_youtube_oauth2_client_raw(account_id)
            if not client_id:
                raise ValueError("请先粘贴 Google Cloud OAuth 凭据 JSON 或填写 Client ID")

            _ensure_vendored_sau_on_path()
            from uploader.youtube_uploader.api import run_youtube_oauth2_pkce_login
            import tempfile

            proxy_url = svc.get_account_proxy_raw(account_id)
            cancel_evt = threading.Event()
            cand_dir_obj = tempfile.TemporaryDirectory(
                prefix=".yt_cred_cand_",
                dir=account["profile_dir"],
            )
            worker_task: asyncio.Task[dict[str, Any]] | None = None
            keep_lease = False
            try:
                cand_creds = Path(cand_dir_obj.name) / "youtube_api_credentials.json"
                if creds_path.is_file():
                    try:
                        cand_creds.write_bytes(creds_path.read_bytes())
                    except OSError:
                        pass
                worker_task = asyncio.create_task(
                    asyncio.to_thread(
                        run_youtube_oauth2_pkce_login,
                        cand_creds,
                        client_id=client_id,
                        client_secret=client_secret,
                        port=body.port,
                        proxy=proxy_url,
                        timeout_seconds=body.timeout_seconds,
                        cancel_event=cancel_evt,
                    )
                )
                try:
                    res = await asyncio.shield(worker_task)
                except asyncio.CancelledError:
                    keep_lease = True
                    cancel_evt.set()
                    try:
                        await asyncio.wait_for(asyncio.shield(worker_task), timeout=5.0)
                    except (asyncio.TimeoutError, Exception):
                        pass
                    if worker_task.done():
                        keep_lease = False
                    raise
                except Exception as exc:
                    _safe_append_system_log(
                        request,
                        level="error",
                        category="account_login",
                        action="youtube_oauth2_authorize",
                        platform="youtube",
                        account_id=account_id,
                        error_code="auth_required",
                        message=f"YouTube OAuth 2.0 授权失败：{exc}",
                        detail=traceback.format_exc(),
                    )
                    status = svc.get_youtube_credentials_status(account_id)
                    status["verified"] = False
                    status["verify_message"] = str(exc)
                    return YouTubeCredentialsStatusResponse(**status)

                existing_uid = str(account.get("platform_uid") or "").strip()
                cand_cid = str(res.get("channel_id") or "").strip()
                cand_uid = f"yt_channel:{cand_cid}" if cand_cid else ""
                if existing_uid and cand_uid and cand_uid != existing_uid:
                    status = svc.get_youtube_credentials_status(account_id)
                    status["verified"] = False
                    status["verify_message"] = (
                        f"授权频道（{cand_uid}）与当前绑定频道（{existing_uid}）不一致，已拒绝覆盖"
                    )
                    return YouTubeCredentialsStatusResponse(**status)

                cand_creds.replace(creds_path)
                id_res = svc.check_identity_change_and_apply(
                    account_id,
                    expected_previous_uid=existing_uid or None,
                )
                updated = svc.update_account_health(account_id, "ok", mark_ok=True) if id_res.get("ok") else id_res["account"]
                request.app.state.event_bus.publish("account_updated", updated)
                status = svc.get_youtube_credentials_status(account_id)
                ctitle = res.get("channel_title") or status.get("channel_title") or cand_cid
                ok_msg = f"已完成 YouTube Data API v3 授权（{ctitle}）" if ctitle else "已完成 YouTube Data API v3 授权"
                status["verified"] = bool(id_res.get("ok"))
                status["verify_message"] = ok_msg if id_res.get("ok") else str(id_res.get("message") or "频道身份校验失败")
                return YouTubeCredentialsStatusResponse(**status)
            finally:
                if keep_lease and worker_task is not None and not worker_task.done():
                    def _release_yt(_t: asyncio.Future[Any], _l: Any = lease) -> None:
                        try:
                            cand_dir_obj.cleanup()
                        finally:
                            locks.release(_l)
                    worker_task.add_done_callback(_release_yt)
                else:
                    keep_lease = False
                    cand_dir_obj.cleanup()
        finally:
            if not locals().get("keep_lease", False):
                locks.release(lease)

    @app.delete("/api/v1/accounts/{account_id}/youtube-credentials", response_model=YouTubeCredentialsStatusResponse)
    def delete_youtube_credentials(request: Request, account_id: str) -> YouTubeCredentialsStatusResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="删除 YouTube API 凭据")
        with locks.hold(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="youtube_credentials_delete",
            owner_id=f"ytdel_{uuid.uuid4().hex[:8]}",
            label="删除 YouTube API 凭据",
        ):
            result = svc.delete_youtube_credentials(account_id)
        request.app.state.event_bus.publish("account_updated", result["account"])
        return YouTubeCredentialsStatusResponse(**result["status"])

    # --- Threads official API credentials & OAuth exchange ---

    @app.get("/api/v1/accounts/{account_id}/threads-credentials", response_model=ThreadsCredentialsStatusResponse)
    def get_threads_credentials(request: Request, account_id: str) -> ThreadsCredentialsStatusResponse:
        svc = _get_service(request)
        return ThreadsCredentialsStatusResponse(**svc.get_threads_credentials_status(account_id))

    @app.put("/api/v1/accounts/{account_id}/threads-credentials", response_model=ThreadsCredentialsStatusResponse)
    async def save_threads_credentials(
        request: Request, account_id: str, body: ThreadsCredentialsUpdateRequest
    ) -> ThreadsCredentialsStatusResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="保存 Threads API 凭据")
        lease = locks.try_acquire(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="threads_credentials",
            owner_id=f"thcred_{uuid.uuid4().hex[:8]}",
            label="保存 Threads API 凭据",
        )
        try:
            payload_dict = body.model_dump()
            has_token_update = bool((body.access_token or "").strip())
            if has_token_update and body.verify_now:
                import tempfile

                _ensure_vendored_sau_on_path()
                from uploader.meta_uploader.threads_uploader.api import threads_api_check_auth

                cand_dir_obj = tempfile.TemporaryDirectory(
                    prefix=".threads_cred_cand_",
                    dir=account["profile_dir"],
                )
                try:
                    cand_creds = Path(cand_dir_obj.name) / "threads_api_credentials.json"
                    svc.save_threads_credentials(account_id, payload_dict, target_path=cand_creds)
                    proxy_url = svc.get_account_proxy_raw(account_id)
                    try:
                        info = await asyncio.to_thread(
                            threads_api_check_auth,
                            cand_creds,
                            proxy=proxy_url,
                        )
                    except Exception as exc:
                        status = svc.get_threads_credentials_status(account_id)
                        status["verified"] = False
                        status["verify_message"] = f"Threads API 校验失败，未覆盖原凭据：{exc}"
                        return ThreadsCredentialsStatusResponse(**status)

                    live_creds = Path(account["profile_dir"]) / "threads_api_credentials.json"
                    cand_creds.replace(live_creds)
                    id_res = svc.check_identity_change_and_apply(account_id)
                    updated = svc.update_account_health(account_id, "ok", mark_ok=True) if id_res.get("ok") else id_res["account"]
                    request.app.state.event_bus.publish("account_updated", updated)
                    status = svc.get_threads_credentials_status(account_id)
                    status["verified"] = bool(id_res.get("ok"))
                    label = f"@{info['username']}" if info.get("username") else (info.get("user_id") or "已验证")
                    status["verify_message"] = (
                        f"Threads 官方 API 验证通过（{label}）"
                        if id_res.get("ok")
                        else str(id_res.get("message") or "检测到账号身份异常")
                    )
                    return ThreadsCredentialsStatusResponse(**status)
                finally:
                    cand_dir_obj.cleanup()

            status = svc.save_threads_credentials(account_id, payload_dict, reset_identity_on_token_change=False)
            return ThreadsCredentialsStatusResponse(**status)
        finally:
            locks.release(lease)

    @app.post("/api/v1/accounts/{account_id}/threads-oauth/exchange", response_model=ThreadsCredentialsStatusResponse)
    async def exchange_threads_oauth(
        request: Request, account_id: str, body: ThreadsOAuthExchangeRequest
    ) -> ThreadsCredentialsStatusResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="Threads OAuth 换取 Token")
        lease = locks.try_acquire(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="threads_oauth",
            owner_id=f"tho_{uuid.uuid4().hex[:8]}",
            label="Threads OAuth 换取 Token",
        )
        try:
            if body.app_id or body.app_secret or body.media_base_url:
                svc.save_threads_credentials(
                    account_id,
                    {
                        "app_id": body.app_id,
                        "app_secret": body.app_secret,
                        "media_base_url": body.media_base_url,
                    },
                )
            creds_path, app_id, app_secret = svc.get_threads_app_raw(account_id)
            if not app_id or not app_secret:
                raise ValueError("换取 Threads 长期 Token 需要同时提供 App ID 和 App Secret")

            _ensure_vendored_sau_on_path()
            from uploader.meta_uploader.threads_uploader.api import (
                exchange_threads_long_lived_token,
                exchange_threads_oauth_code,
                threads_api_check_auth,
            )
            from datetime import datetime, timedelta, timezone

            proxy_url = svc.get_account_proxy_raw(account_id)
            try:
                short_res = await asyncio.to_thread(
                    exchange_threads_oauth_code,
                    app_id=app_id,
                    app_secret=app_secret,
                    code=body.code,
                    redirect_uri=body.redirect_uri,
                    proxy=proxy_url,
                )
                short_tok = str(short_res["access_token"]).strip()
                final_tok = short_tok
                expires_at: str | None = None
                try:
                    long_res = await asyncio.to_thread(
                        exchange_threads_long_lived_token,
                        app_secret=app_secret,
                        short_lived_token=short_tok,
                        proxy=proxy_url,
                    )
                    final_tok = str(long_res["access_token"]).strip()
                    if long_res.get("expires_in"):
                        expires_at = (
                            datetime.now(timezone.utc) + timedelta(seconds=int(long_res["expires_in"]))
                        ).isoformat()
                except Exception:
                    pass

                svc.save_threads_credentials(
                    account_id,
                    {"access_token": final_tok},
                    reset_identity_on_token_change=True,
                )
                if expires_at and creds_path.is_file():
                    raw = json.loads(creds_path.read_text(encoding="utf-8"))
                    raw["expires_at"] = expires_at
                    svc._atomic_write_json(creds_path, raw, "threads_api_credentials")
                info = await asyncio.to_thread(threads_api_check_auth, creds_path, proxy=proxy_url)
            except Exception as exc:
                status = svc.get_threads_credentials_status(account_id)
                status["verified"] = False
                status["verify_message"] = str(exc)
                return ThreadsCredentialsStatusResponse(**status)

            id_res = svc.check_identity_change_and_apply(account_id)
            updated = svc.update_account_health(account_id, "ok", mark_ok=True) if id_res.get("ok") else id_res["account"]
            request.app.state.event_bus.publish("account_updated", updated)
            status = svc.get_threads_credentials_status(account_id)
            label = f"@{info['username']}" if info.get("username") else (info.get("user_id") or "已授权")
            status["verified"] = bool(id_res.get("ok"))
            status["verify_message"] = (
                f"已换取并验证 Threads 官方 API Token（{label}）"
                if id_res.get("ok")
                else str(id_res.get("message") or "检测到账号身份异常")
            )
            return ThreadsCredentialsStatusResponse(**status)
        finally:
            locks.release(lease)

    @app.delete("/api/v1/accounts/{account_id}/threads-credentials", response_model=ThreadsCredentialsStatusResponse)
    def delete_threads_credentials(request: Request, account_id: str) -> ThreadsCredentialsStatusResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="删除 Threads API 凭据")
        with locks.hold(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="threads_credentials_delete",
            owner_id=f"thdel_{uuid.uuid4().hex[:8]}",
            label="删除 Threads API 凭据",
        ):
            result = svc.delete_threads_credentials(account_id)
        request.app.state.event_bus.publish("account_updated", result["account"])
        return ThreadsCredentialsStatusResponse(**result["status"])

    @app.post("/api/v1/accounts/{account_id}/clear-session")
    def clear_account_session(request: Request, account_id: str) -> dict[str, Any]:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        with locks.hold(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="clear_session",
            owner_id=f"clear_{uuid.uuid4().hex[:8]}",
            label="清除登录态",
        ):
            result = svc.clear_account_session(account_id)
        request.app.state.event_bus.publish("account_updated", result["account"])
        return result

    @app.put("/api/v1/accounts/{account_id}/groups", response_model=AccountResponse)
    def replace_account_groups(
        request: Request, account_id: str, body: AccountGroupsReplaceRequest
    ) -> AccountResponse:
        svc = _get_service(request)
        account = svc.set_account_groups(account_id, body.group_ids)
        request.app.state.event_bus.publish("account_updated", account)
        return AccountResponse(**account)

    @app.get("/api/v1/accounts/login-sessions", response_model=list[LoginSessionResponse])
    def list_login_sessions(request: Request) -> list[LoginSessionResponse]:
        mgr: LoginSessionManager = request.app.state.login_sessions
        return [LoginSessionResponse(**item) for item in mgr.list_sessions()]

    @app.get("/api/v1/accounts", response_model=list[AccountResponse])
    def list_accounts(request: Request) -> list[AccountResponse]:
        svc = _get_service(request)
        return [AccountResponse(**a) for a in svc.list_accounts()]

    @app.delete("/api/v1/accounts/{account_id}")
    def delete_account(request: Request, account_id: str) -> dict[str, Any]:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        with locks.hold(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="delete",
            owner_id=f"del_{uuid.uuid4().hex[:8]}",
            label="删除账号",
        ):
            result = svc.delete_account(account_id)
        request.app.state.login_sessions.purge_account(account_id)
        request.app.state.event_bus.publish("account_deleted", result)
        return result

    @app.post("/api/v1/accounts/{account_id}/check", response_model=AccountActionResponse)
    async def check_account(
        request: Request,
        account_id: str,
        online: bool = Query(default=False),
    ) -> AccountActionResponse:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        was_quarantined = account.get("health_status") == "auth_required"
        svc.assert_no_profile_dir_conflict(account_id, action_label="检测登录态")
        lease = locks.try_acquire(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="check",
            owner_id=f"chk_{uuid.uuid4().hex[:8]}",
            label="检测登录态",
        )
        try:
            adapter: SauAdapter = request.app.state.adapter
            preferred = detect_preferred_browser()
            chrome_exe = preferred.executable_path if preferred else None
            runner_req = RunnerRequest(
                action="check_account",
                job_id=f"check_{account_id}",
                account_id=account_id,
                platform=account["platform"],
                profile_dir=account["profile_dir"],
                chrome_executable=chrome_exe,
                headless_chrome_executable=resolve_headless_browser_executable(chrome_exe),
                proxy_url=svc.get_account_proxy_raw(account_id),
                verify_online=online,
                timeout_seconds=120,
            )
            events: list[dict[str, Any]] = []
            action_name = "check_account_online" if online else "check_account_local"

            async def _run_check_once() -> tuple[bool, bool, str, str, str | None, int | None, str, list[dict[str, Any]], bool]:
                step_ok = False
                step_saw_error = False
                step_receipt_message = ""
                step_error_message = ""
                step_error_code: str | None = None
                step_exit_code: int | None = None
                step_stderr_tail = ""
                step_events: list[dict[str, Any]] = []
                step_cancelled = False

                async def _collect(evt: RunnerEvent) -> None:
                    nonlocal step_ok, step_saw_error, step_receipt_message, step_error_message, step_error_code
                    dumped = evt.model_dump(exclude_none=True)
                    events.append(dumped)
                    step_events.append(dumped)
                    if evt.event == "receipt" and evt.status == "success":
                        if not step_saw_error:
                            step_ok = True
                            step_receipt_message = evt.message or "登录态正常"
                    elif evt.event == "error":
                        step_saw_error = True
                        step_ok = False
                        step_error_code = evt.code
                        step_error_message = evt.message or "需要重新登录"

                step_result = await adapter.run(runner_req, _collect)
                step_exit_code = getattr(step_result, "exit_code", None)
                step_stderr_tail = getattr(step_result, "stderr_tail", "") or ""
                step_cancelled = bool(getattr(step_result, "cancelled", False))
                if (
                    step_cancelled
                    or bool(getattr(step_result, "saw_error", False))
                    or (step_exit_code is not None and step_exit_code != 0)
                ):
                    step_ok = False
                return (
                    step_ok,
                    step_saw_error,
                    step_receipt_message,
                    step_error_message,
                    step_error_code,
                    step_exit_code,
                    step_stderr_tail,
                    step_events,
                    step_cancelled,
                )

            ok = False
            saw_error = False
            receipt_message = ""
            error_message = ""
            message = ""
            error_code: str | None = None
            exit_code: int | None = None
            stderr_tail = ""
            cancelled_flag = False
            step_events: list[dict[str, Any]] = []

            try:
                (
                    ok,
                    saw_error,
                    receipt_message,
                    error_message,
                    error_code,
                    exit_code,
                    stderr_tail,
                    step_events,
                    cancelled_flag,
                ) = await _run_check_once()
                message = (
                    receipt_message
                    if ok
                    else (
                        error_message
                        or (
                            f"账号检测进程异常退出（exit_code={exit_code}）"
                            if exit_code not in (None, 0)
                            else "需要重新登录"
                        )
                    )
                )
            except Exception as exc:
                ok = False
                tb = traceback.format_exc()
                message = f"账号登录态检测异常：{exc}"
                error_code = "engine_bug"
                _safe_append_system_log(
                    request,
                    level="error",
                    category="account_check",
                    action=action_name,
                    platform=account["platform"],
                    account_id=account_id,
                    error_code=error_code,
                    message=message,
                    detail=tb,
                )
            else:
                transcript = _format_events_transcript(step_events, exit_code=exit_code, stderr_tail=stderr_tail)
                final_msg = message or ("登录态正常" if ok else (stderr_tail[:300] or "未检测到有效登录态"))
                fail_level = "error" if (error_code in ("engine_bug", "network") or (not ok and stderr_tail)) else "warning"
                _safe_append_system_log(
                    request,
                    level="info" if ok else fail_level,
                    category="account_check",
                    action=action_name,
                    platform=account["platform"],
                    account_id=account_id,
                    error_code=None if ok else (error_code or "auth_required"),
                    message=final_msg,
                    detail=transcript,
                )
                if not message and not ok and stderr_tail:
                    message = stderr_tail[:300]

            if (
                online
                and not ok
                and error_code in (None, "auth_required")
                and not cancelled_flag
                and not is_account_mismatch_error(message)
                and has_syncable_local_cookies(account["platform"], account["profile_dir"])
            ):
                initial_msg = message or "未检测到有效登录态"
                seed_req = RunnerRequest(
                    action="seed_browser_profile",
                    job_id=f"recover_seed_{account_id}",
                    account_id=account_id,
                    platform=account["platform"],
                    profile_dir=account["profile_dir"],
                    chrome_executable=chrome_exe,
                    headless_chrome_executable=None,
                    proxy_url=svc.get_account_proxy_raw(account_id),
                    headless=True,
                    force_resync=True,
                    timeout_seconds=35,
                )
                seed_events: list[dict[str, Any]] = []
                seed_ok = False
                seed_error_msg = ""

                async def _collect_seed(evt: RunnerEvent) -> None:
                    nonlocal seed_error_msg
                    dumped = evt.model_dump(exclude_none=True)
                    events.append(dumped)
                    seed_events.append(dumped)
                    if evt.event == "error":
                        seed_error_msg = evt.message or "同步本地登录凭据失败"

                try:
                    seed_result = await adapter.run(seed_req, _collect_seed)
                    seed_ok = (
                        getattr(seed_result, "exit_code", None) == 0
                        and not bool(getattr(seed_result, "saw_error", False))
                        and not bool(getattr(seed_result, "cancelled", False))
                    )
                    if not seed_ok and not seed_error_msg:
                        seed_error_msg = (
                            getattr(seed_result, "stderr_tail", "")
                            or f"exit_code={getattr(seed_result, 'exit_code', None)}"
                        )
                except Exception as exc:
                    seed_ok = False
                    seed_error_msg = f"同步本地登录凭据异常：{exc}"

                retry_transcript = ""
                if seed_ok:
                    try:
                        (
                            ok,
                            saw_error,
                            receipt_message,
                            error_message,
                            error_code,
                            exit_code,
                            stderr_tail,
                            retry_events,
                            cancelled_flag,
                        ) = await _run_check_once()
                        retry_transcript = _format_events_transcript(
                            retry_events, exit_code=exit_code, stderr_tail=stderr_tail
                        )
                        if ok:
                            message = "已自动重新同步本地登录凭据，在线验证通过"
                        else:
                            retry_msg = (
                                error_message
                                or (
                                    f"账号检测进程异常退出（exit_code={exit_code}）"
                                    if exit_code not in (None, 0)
                                    else (stderr_tail[:300] or initial_msg)
                                )
                            )
                            message = f"已尝试自动同步本地登录凭据并复验，但登录态仍已失效，请重新扫码登录（{retry_msg}）"
                    except Exception as exc:
                        ok = False
                        error_code = "engine_bug"
                        message = f"已尝试自动同步本地登录凭据并复验，但登录态仍已失效，请重新扫码登录（复验异常：{exc}）"
                        retry_transcript = traceback.format_exc()
                else:
                    ok = False
                    error_code = "auth_required"
                    message = f"已尝试自动同步本地登录凭据并复验，但登录态仍已失效，请重新扫码登录（{seed_error_msg or initial_msg}）"
                    retry_transcript = _format_events_transcript(seed_events)

                _safe_append_system_log(
                    request,
                    level="info" if ok else "warning",
                    category="account_check",
                    action="check_account_auto_recover",
                    platform=account["platform"],
                    account_id=account_id,
                    error_code=None if ok else (error_code or "auth_required"),
                    message=message,
                    detail=retry_transcript,
                )

            if ok and not online and was_quarantined:
                # Local file checks MUST NOT release authentication quarantine!
                ok = False
                health_status = "auth_required"
                updated = account
                message = "账号当前处于待核验/隔离状态（auth_required），本地文件检查不能解除隔离，请执行在线检测或重新登录核验"
            elif ok:
                id_res = svc.check_identity_change_and_apply(
                    account_id,
                    require_uid_to_release_quarantine=was_quarantined,
                )
                updated = id_res["account"]
                if not id_res.get("ok"):
                    ok = False
                    health_status = "auth_required"
                    message = str(id_res.get("message") or "检测到账号身份异常，已暂停任务")
                else:
                    health_status = "ok"
            else:
                health_status = "auth_required"
                updated = svc.update_account_health(account_id, health_status, mark_ok=False)
            request.app.state.event_bus.publish("account_updated", updated)
            return AccountActionResponse(
                account_id=account_id,
                platform=account["platform"],
                ok=ok,
                health_status=health_status,
                message=message or ("登录态正常" if ok else "未检测到有效登录态"),
                events=events,
            )
        finally:
            locks.release(lease)

    @app.post("/api/v1/accounts/{account_id}/login/start", response_model=LoginSessionResponse)
    async def start_account_login(
        request: Request,
        account_id: str,
        body: LoginStartRequest | None = None,
    ) -> LoginSessionResponse:
        mgr: LoginSessionManager = request.app.state.login_sessions
        timeout_seconds = body.timeout_seconds if body is not None else DEFAULT_LOGIN_TIMEOUT_SECONDS
        login_mode = body.login_mode if body is not None else "auto"
        return LoginSessionResponse(
            **mgr.start(account_id, timeout_seconds=timeout_seconds, login_mode=login_mode)
        )

    @app.get("/api/v1/accounts/{account_id}/login/status", response_model=LoginSessionResponse)
    def get_account_login_status(request: Request, account_id: str) -> LoginSessionResponse:
        mgr: LoginSessionManager = request.app.state.login_sessions
        return LoginSessionResponse(**mgr.get(account_id))

    @app.post("/api/v1/accounts/{account_id}/login/focus", response_model=LoginFocusResponse)
    def focus_account_login(request: Request, account_id: str) -> LoginFocusResponse:
        mgr: LoginSessionManager = request.app.state.login_sessions
        return LoginFocusResponse(**mgr.focus(account_id))

    @app.post("/api/v1/accounts/{account_id}/login/complete", response_model=LoginSessionResponse)
    def complete_account_login(
        request: Request,
        account_id: str,
        body: LoginActionRequest | None = None,
    ) -> LoginSessionResponse:
        mgr: LoginSessionManager = request.app.state.login_sessions
        sid = body.session_id if body is not None else None
        return LoginSessionResponse(**mgr.complete(account_id, session_id=sid))

    @app.post("/api/v1/accounts/{account_id}/login/cancel", response_model=LoginSessionResponse)
    async def cancel_account_login(
        request: Request,
        account_id: str,
        body: LoginActionRequest | None = None,
    ) -> LoginSessionResponse:
        mgr: LoginSessionManager = request.app.state.login_sessions
        sid = body.session_id if body is not None else None
        return LoginSessionResponse(**(await mgr.cancel(account_id, session_id=sid)))

    @app.post("/api/v1/accounts/{account_id}/login", response_model=AccountActionResponse)
    async def login_account(request: Request, account_id: str) -> AccountActionResponse:
        mgr: LoginSessionManager = request.app.state.login_sessions
        result = await mgr.run_sync_login(account_id, timeout_seconds=180)
        return AccountActionResponse(**result)

    @app.get("/api/v1/accounts/open-browsers")
    def list_open_browsers(request: Request) -> list[dict[str, Any]]:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        return mgr.list_open()

    @app.post("/api/v1/accounts/open-browsers/close-all")
    async def close_all_open_browsers(request: Request) -> dict[str, Any]:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        res = await mgr.close_all()
        _safe_append_system_log(
            request,
            level="info",
            category="account_browser",
            action="close_all_browsers",
            message=res.get("message") or "已关闭全部后台窗口",
        )
        return res

    @app.post("/api/v1/accounts/embedded-browser/release-all")
    def release_all_embedded_browsers(request: Request) -> dict[str, Any]:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        return mgr.release_all_embedded()

    @app.post("/api/v1/accounts/{account_id}/embedded-browser/acquire")
    def acquire_embedded_browser(
        request: Request,
        account_id: str,
        body: _OpenBrowserRequest | None = None,
    ) -> dict[str, Any]:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        custom_url = body.url if body is not None else None
        try:
            return mgr.acquire_embedded(account_id, custom_url=custom_url)
        except AccountBusyError:
            raise
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/accounts/{account_id}/embedded-browser/release")
    def release_embedded_browser(
        request: Request,
        account_id: str,
        body: _EmbeddedReleaseRequest | None = None,
    ) -> dict[str, Any]:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        lease_id = body.lease_id if body is not None else None
        return mgr.release_embedded(account_id, lease_id=lease_id)

    @app.post("/api/v1/accounts/{account_id}/embedded-browser/sync-session")
    def sync_embedded_browser_session(
        request: Request,
        account_id: str,
        body: _EmbeddedSyncRequest,
    ) -> dict[str, Any]:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        try:
            return mgr.sync_embedded_session(
                account_id,
                lease_id=body.lease_id,
                base_injected_keys=body.base_injected_keys,
                cookies=body.cookies,
                origins=body.origins,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/accounts/{account_id}/open-browser", response_model=_OpenBrowserResponse)
    async def open_account_browser(
        request: Request,
        account_id: str,
        body: _OpenBrowserRequest | None = None,
    ) -> _OpenBrowserResponse:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        custom_url = body.url if body is not None else None
        try:
            res = await mgr.open(account_id, custom_url=custom_url)
        except AccountBusyError:
            raise
        except (ValueError, RuntimeError) as exc:
            _safe_append_system_log(
                request,
                level="error",
                category="account_browser",
                action="open_browser",
                account_id=account_id,
                error_code="user_input" if isinstance(exc, ValueError) else "engine_bug",
                message=str(exc),
            )
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _safe_append_system_log(
            request,
            level="info",
            category="account_browser",
            action="open_browser",
            platform=res.get("platform"),
            account_id=account_id,
            message=res.get("message") or "已打开独立浏览器",
        )
        return _OpenBrowserResponse(**res)

    @app.post("/api/v1/accounts/{account_id}/open-browser/focus")
    async def focus_account_browser(request: Request, account_id: str) -> dict[str, Any]:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        try:
            return await mgr.focus(account_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/v1/accounts/{account_id}/open-browser/refresh", response_model=_OpenBrowserResponse)
    async def refresh_account_browser(
        request: Request,
        account_id: str,
        body: _OpenBrowserRequest | None = None,
    ) -> _OpenBrowserResponse:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        custom_url = body.url if body is not None else None
        try:
            res = await mgr.refresh(account_id, custom_url=custom_url)
        except AccountBusyError:
            raise
        except (ValueError, RuntimeError) as exc:
            _safe_append_system_log(
                request,
                level="error",
                category="account_browser",
                action="refresh_browser",
                account_id=account_id,
                error_code="user_input" if isinstance(exc, ValueError) else "engine_bug",
                message=str(exc),
            )
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _safe_append_system_log(
            request,
            level="info",
            category="account_browser",
            action="refresh_browser",
            platform=res.get("platform"),
            account_id=account_id,
            message=res.get("message") or "已刷新独立浏览器窗口",
        )
        return _OpenBrowserResponse(**res)

    @app.post("/api/v1/accounts/{account_id}/open-browser/close")
    async def close_account_browser(request: Request, account_id: str) -> dict[str, Any]:
        mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
        res = await mgr.close(account_id)
        _safe_append_system_log(
            request,
            level="info",
            category="account_browser",
            action="close_browser",
            platform=res.get("platform"),
            account_id=account_id,
            message=res.get("message") or "已关闭独立浏览器窗口",
        )
        return res

    VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"})
    AUDIO_EXTS = frozenset({".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg"})
    IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
    ARTICLE_EXTS = frozenset({".md", ".markdown", ".html", ".htm", ".txt"})
    IMAGE_MIME_MAP = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }

    def _read_image_dimensions(path: Path) -> tuple[int, int] | None:
        """Read (width, height) from PNG, JPEG, or WebP headers using stdlib only."""
        try:
            with path.open("rb") as fh:
                head = fh.read(32)
                if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
                    w, h = struct.unpack(">II", head[16:24])
                    return (int(w), int(h)) if w > 0 and h > 0 else None
                if len(head) >= 30 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                    chunk = head[12:16]
                    if chunk == b"VP8X":
                        w = 1 + int.from_bytes(head[24:27], "little")
                        h = 1 + int.from_bytes(head[27:30], "little")
                        return (w, h) if w > 0 and h > 0 else None
                    if chunk == b"VP8L" and head[20] == 0x2F:
                        b0, b1, b2, b3 = head[21], head[22], head[23], head[24]
                        w = 1 + (((b1 & 0x3F) << 8) | b0)
                        h = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
                        return (w, h) if w > 0 and h > 0 else None
                    if chunk == b"VP8 " and len(head) >= 30 and head[23:26] == b"\x9d\x01\x2a":
                        w, h = struct.unpack("<HH", head[26:30])
                        w &= 0x3FFF
                        h &= 0x3FFF
                        return (int(w), int(h)) if w > 0 and h > 0 else None
                if head[:2] == b"\xff\xd8":
                    fh.seek(2)
                    while True:
                        byte = fh.read(1)
                        if not byte:
                            break
                        if byte != b"\xff":
                            continue
                        marker = fh.read(1)
                        while marker == b"\xff":
                            marker = fh.read(1)
                        if not marker:
                            break
                        m = marker[0]
                        if m in (0xD8, 0xD9) or (0xD0 <= m <= 0xD7):
                            continue
                        seg_len_raw = fh.read(2)
                        if len(seg_len_raw) < 2:
                            break
                        seg_len = struct.unpack(">H", seg_len_raw)[0]
                        if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                            data = fh.read(5)
                            if len(data) == 5:
                                h, w = struct.unpack(">HH", data[1:5])
                                return (int(w), int(h)) if w > 0 and h > 0 else None
                            break
                        fh.seek(max(0, seg_len - 2), 1)
        except OSError:
            return None
        return None

    def _classify_cover_ratio(w: int, h: int) -> str:
        ratio = w / max(1, h)
        if ratio >= 1.55:
            return "16:9"
        if ratio >= 1.15:
            return "4:3"
        if ratio >= 0.88:
            return "1:1"
        return "3:4"

    def _classify_media(filename: str) -> str:
        ext = Path(filename).suffix.lower()
        if ext in VIDEO_EXTS:
            return "video"
        if ext in AUDIO_EXTS:
            return "audio"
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

    def _probe_video_metadata(path: Path) -> dict[str, Any]:
        """Extract video width, height, and duration_sec via ffprobe when available."""
        ffprobe_bin = shutil.which("ffprobe")
        if not ffprobe_bin:
            return {}
        win_kwargs: dict[str, Any] = (
            {"creationflags": windows_no_window_flags()} if os.name == "nt" else {}
        )
        try:
            proc = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height:format=duration",
                    "-of",
                    "json",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
                **win_kwargs,
            )
            if proc.returncode != 0 or not proc.stdout:
                return {}
            parsed = json.loads(proc.stdout)
            out: dict[str, Any] = {}
            streams = parsed.get("streams") or []
            if streams and isinstance(streams[0], dict):
                w = streams[0].get("width")
                h = streams[0].get("height")
                if isinstance(w, int) and w > 0:
                    out["width"] = w
                if isinstance(h, int) and h > 0:
                    out["height"] = h
            fmt = parsed.get("format") or {}
            raw_dur = fmt.get("duration")
            if raw_dur is not None:
                dur = float(raw_dur)
                if dur > 0:
                    out["duration_sec"] = round(dur, 2)
            return out
        except (OSError, subprocess.SubprocessError, ValueError):
            return {}

    def _enrich_media_metadata(path: Path, kind: str, resp: dict[str, Any]) -> dict[str, Any]:
        if kind == "article":
            resp["text_content"] = _read_article_text(path) or ""
        elif kind == "image":
            dims = _read_image_dimensions(path)
            if dims is not None:
                resp["width"] = dims[0]
                resp["height"] = dims[1]
                resp["cover_ratio"] = _classify_cover_ratio(dims[0], dims[1])
        elif kind == "video":
            resp.update(_probe_video_metadata(path))
        elif kind == "audio":
            meta = _probe_video_metadata(path)
            if "duration_sec" in meta:
                resp["duration_sec"] = meta["duration_sec"]
        return resp

    @app.get("/api/v1/media/thumbnail")
    def read_video_thumbnail(
        request: Request,
        path: str = Query(min_length=1),
        at: float = Query(default=0.5, ge=0.0, le=36000.0),
        width: int = Query(default=320, ge=160, le=1280),
    ) -> Response:
        target = Path(path).expanduser().resolve()
        if not target.is_file():
            raise NotFoundError(f"Video file not found: {target}")
        if target.suffix.lower() not in VIDEO_EXTS:
            raise ValueError("仅支持为视频文件生成首帧缩略图")
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            raise NotFoundError("ffmpeg not available")
        stat = target.stat()
        at_key = f"{at:.2f}"
        cache_key = hashlib.sha256(
            f"{target}:{stat.st_size}:{stat.st_mtime_ns}:{at_key}:{width}".encode("utf-8")
        ).hexdigest()[:16]
        thumbs_dir = ensure_secure_dir(request.app.state.settings.media_dir / ".thumbs", mode=0o700)
        thumb_path = thumbs_dir / f"{cache_key}.jpg"
        if not thumb_path.is_file():
            win_kwargs: dict[str, Any] = (
                {"creationflags": windows_no_window_flags()} if os.name == "nt" else {}
            )
            try:
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-v",
                        "error",
                        "-ss",
                        at_key,
                        "-i",
                        str(target),
                        "-frames:v",
                        "1",
                        "-vf",
                        f"scale={width}:-2",
                        "-q:v",
                        "4",
                        str(thumb_path),
                    ],
                    capture_output=True,
                    timeout=6,
                    check=False,
                    **win_kwargs,
                )
                if proc.returncode != 0 or not thumb_path.is_file() or thumb_path.stat().st_size == 0:
                    thumb_path.unlink(missing_ok=True)
                    raise NotFoundError("Failed to generate thumbnail")
            except (OSError, subprocess.SubprocessError) as exc:
                thumb_path.unlink(missing_ok=True)
                raise NotFoundError(f"Thumbnail generation failed: {exc}") from exc
        return Response(
            content=thumb_path.read_bytes(),
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=600"},
        )

    @app.get("/api/v1/media/file")
    def read_media_file(path: str = Query(min_length=1)) -> Response:
        target = Path(path).expanduser().resolve()
        if not target.is_file():
            raise NotFoundError(f"Image file not found: {target}")
        ext = target.suffix.lower()
        if ext not in IMAGE_EXTS:
            raise ValueError("仅支持预览图片文件（JPG / PNG / WebP）")
        size = target.stat().st_size
        if size > 20 * 1024 * 1024:
            raise ValueError("图片超过 20MB 预览上限")
        return Response(
            content=target.read_bytes(),
            media_type=IMAGE_MIME_MAP.get(ext, "application/octet-stream"),
            headers={"Cache-Control": "private, max-age=300"},
        )

    @app.post("/api/v1/media/exists")
    def media_exists(body: dict[str, Any]) -> dict[str, Any]:
        """Lightweight file existence check that does not read or hash file bytes."""
        raw_path = str(body.get("path") or "").strip()
        if not raw_path:
            return {"path": "", "exists": False}
        try:
            exists = Path(raw_path).expanduser().is_file()
        except OSError:
            exists = False
        return {"path": raw_path, "exists": exists}

    @app.post("/api/v1/media/expand-paths")
    def expand_media_paths(body: dict[str, Any]) -> dict[str, Any]:
        """Recursively expand dropped folders into media/article files, skipping hidden entries."""
        raw_paths = body.get("paths")
        if not isinstance(raw_paths, list):
            raise ValueError("paths must be a list")
        allowed_exts = VIDEO_EXTS | AUDIO_EXTS | IMAGE_EXTS | ARTICLE_EXTS
        skip_dirs = {"__MACOSX", "node_modules"}
        files: list[str] = []
        seen: set[str] = set()
        had_directory = False
        directory_names: list[str] = []
        max_files = 500

        def _append_file(candidate: Path) -> None:
            if len(files) >= max_files:
                return
            resolved = str(candidate)
            if resolved not in seen:
                seen.add(resolved)
                files.append(resolved)

        for item in raw_paths:
            raw = str(item or "").strip()
            if not raw:
                continue
            try:
                target = Path(raw).expanduser().resolve()
            except OSError:
                continue
            if target.is_file():
                _append_file(target)
            elif target.is_dir():
                had_directory = True
                directory_names.append(target.name)
                found: list[Path] = []
                for current, dirnames, filenames in os.walk(target):
                    dirnames[:] = sorted(
                        d for d in dirnames if not d.startswith(".") and d not in skip_dirs
                    )
                    for fname in sorted(filenames):
                        if fname.startswith("."):
                            continue
                        p = Path(current) / fname
                        if p.suffix.lower() in allowed_exts and p.is_file():
                            found.append(p.resolve())
                for p in sorted(found):
                    _append_file(p)
                    if len(files) >= max_files:
                        break
            if len(files) >= max_files:
                break

        return {
            "files": files,
            "had_directory": had_directory,
            "directory_names": directory_names,
        }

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
        return _enrich_media_metadata(target, kind, resp)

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
        return await asyncio.to_thread(_enrich_media_metadata, final_path, kind, resp)

    @app.get("/api/v1/analytics/overview")
    def get_analytics_overview(
        request: Request,
        days: int | None = Query(default=None, ge=7, le=365),
        range: Literal["7d", "30d", "90d", "365d", "all"] | None = Query(default=None),
        month: str | None = Query(default=None),
        group_id: str | None = Query(default=None),
        content_type: str | None = Query(default=None),
        include_dry_run: bool = Query(default=False),
    ) -> dict[str, Any]:
        svc = _get_service(request)
        return svc.analytics_overview(
            days=days,
            trend_range=range,
            month=month,
            group_id=group_id,
            content_type=content_type,
            include_dry_run=include_dry_run,
        )

    @app.post("/api/v1/batches/validate")
    def validate_batch(request: Request, body: BatchValidateRequest) -> dict[str, Any]:
        svc = _get_service(request)
        return svc.validate_batch_preflight(
            content_type=body.content_type,
            video_path=body.video_path,
            media_paths=body.media_paths,
            content_body=body.content_body,
            title=body.title,
            short_title=body.short_title,
            description=body.description,
            tags=body.tags,
            tag_overflow_policy=body.tag_overflow_policy,
            cover_map=body.cover_map,
            publish_mode=body.publish_mode,
            save_draft=body.save_draft,
            ai_declaration=body.ai_declaration,
            channel_name=body.channel_name,
            paid_promotion=body.paid_promotion,
            schedule_strategy=body.schedule_strategy,
            scheduled_at=body.scheduled_at,
            platform_scheduled_at=body.platform_scheduled_at,
            per_account_overrides=body.per_account_overrides,
            dry_run=body.dry_run,
            allow_high_risk=body.allow_high_risk_auto_publish,
            check_file_exists=body.check_file_exists,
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
            title="撒豆自动投稿 通知测试",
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
            tag_overflow_policy=body.tag_overflow_policy,
            composer_snapshot=body.composer_snapshot,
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

    @app.post("/api/v1/batches/cleanup")
    def cleanup_batches(request: Request, body: BatchCleanupRequest) -> dict[str, Any]:
        svc = _get_service(request)
        result = svc.cleanup_batches(
            scope=body.scope,
            older_than_days=body.older_than_days,
            include_unknown=body.include_unknown,
            failures_dir=request.app.state.settings.failures_dir,
        )
        request.app.state.event_bus.publish("batches_cleaned", result)
        return result

    @app.delete("/api/v1/batches/{batch_id}")
    def delete_batch(request: Request, batch_id: str) -> dict[str, Any]:
        svc = _get_service(request)
        result = svc.delete_batch(
            batch_id,
            failures_dir=request.app.state.settings.failures_dir,
        )
        request.app.state.event_bus.publish("batch_deleted", result)
        return result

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

    @app.get("/api/v1/jobs/{job_id}/failure-snapshots")
    def get_job_failure_snapshots(request: Request, job_id: str) -> dict[str, Any]:
        from sadou.failure_snapshots import list_job_failure_snapshots

        svc = _get_service(request)
        svc.get_job(job_id)
        snapshots = list_job_failure_snapshots(
            request.app.state.settings.failures_dir,
            job_id,
        )
        return {"job_id": job_id, "snapshots": snapshots}

    @app.get("/api/v1/jobs/{job_id}/failure-snapshots/{filename}")
    def get_job_failure_snapshot_image(
        request: Request,
        job_id: str,
        filename: str,
    ) -> FileResponse:
        from sadou.failure_snapshots import resolve_job_failure_screenshot

        svc = _get_service(request)
        svc.get_job(job_id)
        image_path = resolve_job_failure_screenshot(
            request.app.state.settings.failures_dir,
            job_id,
            filename,
        )
        if image_path is None:
            raise HTTPException(status_code=404, detail="未找到该任务的脱敏失败截图")
        return FileResponse(
            path=image_path,
            media_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/api/v1/jobs/dismiss-attention", response_model=BulkDismissAttentionResponse)
    def bulk_dismiss_job_attention(
        request: Request,
        body: BulkDismissAttentionRequest,
    ) -> BulkDismissAttentionResponse:
        svc = _get_service(request)
        result = svc.bulk_dismiss_job_attention(
            job_ids=body.job_ids,
            batch_ids=body.batch_ids,
            all_attention=body.all_attention,
            reason=body.reason,
        )
        request.app.state.event_bus.publish("attention_dismissed", result)
        return BulkDismissAttentionResponse(**result)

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
    def retry_job(
        request: Request,
        job_id: str,
        body: _RetryJobRequest | None = None,
    ) -> JobResponse:
        svc = _get_service(request)
        updated = svc.retry_job(
            job_id,
            switch_to_immediate=bool(body is not None and body.switch_to_immediate),
        )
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
        cancelled = svc.cancel_job(job_id, reason=reason)
        request.app.state.scheduler.cancel_active(job_id)
        request.app.state.event_bus.publish("job_updated", cancelled)
        return JobResponse(**cancelled)

    @app.post("/api/v1/jobs/{job_id}/dismiss-attention", response_model=JobResponse)
    def dismiss_job_attention(
        request: Request,
        job_id: str,
        body: DismissAttentionRequest | None = None,
    ) -> JobResponse:
        svc = _get_service(request)
        reason = body.reason if body is not None else ""
        updated = svc.dismiss_job_attention(job_id, reason=reason)
        request.app.state.event_bus.publish("job_updated", updated)
        return JobResponse(**updated)

    @app.post("/api/v1/jobs/{job_id}/restore-attention", response_model=JobResponse)
    def restore_job_attention(request: Request, job_id: str) -> JobResponse:
        svc = _get_service(request)
        updated = svc.restore_job_attention(job_id)
        request.app.state.event_bus.publish("job_updated", updated)
        return JobResponse(**updated)

    @app.post("/api/v1/jobs/{job_id}/pause", response_model=JobResponse)
    def pause_job(
        request: Request,
        job_id: str,
        body: PauseJobRequest | None = None,
    ) -> JobResponse:
        svc = _get_service(request)
        reason = body.reason if body is not None else "用户暂停排期"
        paused = svc.pause_job(job_id, reason=reason)
        request.app.state.event_bus.publish("job_updated", paused)
        return JobResponse(**paused)

    @app.post("/api/v1/jobs/{job_id}/resume", response_model=JobResponse)
    def resume_job(request: Request, job_id: str) -> JobResponse:
        svc = _get_service(request)
        resumed = svc.resume_job(job_id)
        request.app.state.event_bus.publish("job_updated", resumed)
        request.app.state.scheduler.notify()
        return JobResponse(**resumed)

    async def _run_job_lifecycle_action(
        request: Request,
        job_id: str,
        action: str,
        *,
        permanent: bool = False,
        on_commit_point: Any | None = None,
    ) -> tuple[bool, str, str | None, list[dict[str, Any]], dict[str, Any], bool]:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        job = svc.get_job(job_id)
        account = svc.get_account(job["account_id"])
        if str(job["platform"]).lower() != str(account["platform"]).lower():
            raise ValueError("任务平台与账号所属平台不一致，已阻止执行作品操作")
        svc.assert_no_profile_dir_conflict(account["id"], action_label=f"执行 {action}")
        lease = locks.try_acquire(
            account["profile_dir"],
            account_id=account["id"],
            owner_kind="job_lifecycle",
            owner_id=f"jl_{uuid.uuid4().hex[:8]}",
            label=f"作品操作 ({action})",
        )
        try:
            payload = job.get("payload") or {}
            if not bool(payload.get("dry_run", False)):
                svc.assert_account_not_quarantined(account["id"], action_label=f"执行 {action}")
            adapter: SauAdapter = request.app.state.adapter
            preferred = detect_preferred_browser()
            batch_info: dict[str, Any] = {}
            try:
                batch_info = svc.get_batch(job["batch_id"])
            except Exception:
                batch_info = {}
            persisted_res = str(payload.get("result_json_path") or "").strip() or None
            if not persisted_res:
                cand_res = Path(account["profile_dir"]) / "results" / f"{job_id}.result.json"
                if cand_res.is_file():
                    persisted_res = str(cand_res.resolve())
            chrome_exe = preferred.executable_path if preferred else None
            runner_req = RunnerRequest(
                action=action,  # type: ignore[arg-type]
                job_id=job_id,
                account_id=account["id"],
                platform=job["platform"],
                profile_dir=account["profile_dir"],
                chrome_executable=chrome_exe,
                headless_chrome_executable=resolve_headless_browser_executable(chrome_exe),
                proxy_url=svc.get_account_proxy_raw(account["id"]),
                title=str(payload.get("title") or batch_info.get("title_hint") or ""),
                description=str(payload.get("description") or ""),
                channel_name=str(payload.get("channel_name") or "").strip() or None,
                result_json_path=persisted_res,
                work_id=job.get("work_id"),
                work_url=job.get("work_url"),
                permanent=permanent,
                dry_run=bool(payload.get("dry_run", False)),
                expected_platform_uid=account.get("platform_uid"),
                timeout_seconds=180,
            )
            events: list[dict[str, Any]] = []
            ok = False
            saw_error = False
            receipt_message = ""
            error_message = ""
            message = ""
            error_code: str | None = None
            work_url = job.get("work_url")
            saw_commit_point = False

            async def _collect(evt: RunnerEvent) -> None:
                nonlocal ok, saw_error, receipt_message, error_message, message, error_code, work_url, saw_commit_point
                events.append(evt.model_dump(exclude_none=True))
                try:
                    if evt.event == "log":
                        svc.append_job_log(job_id, evt.level or "info", f"[{action}] {evt.message or ''}")
                    elif evt.event == "waiting_human":
                        svc.append_job_log(
                            job_id,
                            "warning",
                            f"[{action}] waiting_human ({evt.reason or 'manual_action'}): {evt.message or ''}",
                        )
                    elif evt.event == "error":
                        svc.append_job_log(
                            job_id,
                            "error",
                            f"[{action}] error ({evt.code or 'engine_bug'}): {evt.message or '操作失败'}",
                        )
                    elif evt.event == "receipt":
                        svc.append_job_log(
                            job_id,
                            "info" if evt.status == "success" else "warning",
                            f"[{action}] receipt ({evt.status}): {evt.message or ''}",
                        )
                except NotFoundError:
                    pass
                if evt.event == "commit_point":
                    saw_commit_point = True
                    if on_commit_point is not None:
                        on_commit_point(evt.message or "即将点击发布草稿")
                elif evt.event == "receipt" and evt.status == "success":
                    if not saw_error:
                        ok = True
                        receipt_message = evt.message or "操作已完成"
                        if evt.work_url:
                            work_url = evt.work_url
                elif evt.event == "error":
                    saw_error = True
                    ok = False
                    error_code = evt.code
                    error_message = evt.message or "操作失败"

            try:
                result = await adapter.run(runner_req, _collect)
            except Exception as exc:
                tb = traceback.format_exc()
                try:
                    svc.append_job_log(job_id, "error", f"[{action}] 执行异常：{exc}\n{tb}")
                except NotFoundError:
                    pass
                _safe_append_system_log(
                    request,
                    level="error",
                    category="job_action",
                    action=action,
                    platform=job["platform"],
                    account_id=account["id"],
                    job_id=job_id,
                    error_code="engine_bug",
                    message=f"{action} 执行异常：{exc}",
                    detail=tb,
                )
                raise
            exit_code = getattr(result, "exit_code", None)
            if (
                bool(getattr(result, "cancelled", False))
                or bool(getattr(result, "saw_error", False))
                or (exit_code is not None and exit_code != 0)
            ):
                ok = False
            message = (
                receipt_message
                if ok
                else (error_message or f"{action} 执行失败（exit_code={exit_code}）")
            )
        finally:
            locks.release(lease)

        stderr_tail = getattr(result, "stderr_tail", "") or ""
        if stderr_tail:
            try:
                svc.append_job_log(
                    job_id,
                    "error" if not ok else "warning",
                    f"[{action} stderr] {stderr_tail}",
                )
            except NotFoundError:
                pass
        if getattr(result, "saw_commit_point", False):
            saw_commit_point = True
        if not ok:
            transcript = _format_events_transcript(
                events,
                exit_code=getattr(result, "exit_code", None),
                stderr_tail=stderr_tail,
            )
            _safe_append_system_log(
                request,
                level="error",
                category="job_action",
                action=action,
                platform=job["platform"],
                account_id=account["id"],
                job_id=job_id,
                error_code=error_code or "engine_bug",
                message=message or f"{action} 执行未成功",
                detail=transcript,
            )
        return ok, message, work_url, events, job, saw_commit_point

    @app.post("/api/v1/jobs/{job_id}/verify", response_model=JobActionResponse)
    async def verify_job_work(request: Request, job_id: str) -> JobActionResponse:
        ok, message, work_url, events, job, _saw_commit = await _run_job_lifecycle_action(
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
        # Atomically claim the draft publish BEFORE invoking the adapter so concurrent calls & crashes stay safe.
        claimed = svc.claim_draft_publish(job_id)
        attempt_id = (claimed.get("payload") or {}).get("draft_publish_attempt_id")
        request.app.state.event_bus.publish("job_updated", claimed)

        saw_commit_local = False

        def _persist_commit(msg: str) -> None:
            nonlocal saw_commit_local
            saw_commit_local = True
            updated_cp = svc.mark_draft_publish_commit_point(
                job_id,
                msg,
                attempt_id=attempt_id,
            )
            request.app.state.event_bus.publish("job_updated", updated_cp)

        try:
            ok, message, work_url, events, job, saw_commit_point = await _run_job_lifecycle_action(
                request,
                job_id,
                "publish_draft",
                on_commit_point=_persist_commit,
            )
        except BaseException as exc:
            err_msg = str(exc) or type(exc).__name__
            settled = svc.apply_publish_draft_result(
                job_id,
                ok=False,
                message=f"执行异常中断：{err_msg}",
                saw_commit_point=saw_commit_local,
                attempt_id=attempt_id,
            )
            request.app.state.event_bus.publish("job_updated", settled)
            raise

        svc.append_job_log(
            job_id,
            "info" if ok else "warning",
            f"草稿发布：{message or ('完成' if ok else '未完成')}",
        )
        updated = svc.apply_publish_draft_result(
            job_id,
            ok=ok,
            work_url=work_url,
            message=message,
            saw_commit_point=saw_commit_point or saw_commit_local,
            attempt_id=attempt_id,
        )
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

    @app.post("/api/v1/jobs/{job_id}/mark-draft-published", response_model=JobResponse)
    def mark_job_draft_published(
        request: Request,
        job_id: str,
        body: MarkDraftPublishedRequest | None = None,
    ) -> JobResponse:
        svc = _get_service(request)
        updated = svc.mark_draft_published_manual(
            job_id,
            work_url=body.work_url if body is not None else None,
            work_id=body.work_id if body is not None else None,
            note=body.note if body is not None else "",
        )
        request.app.state.event_bus.publish("job_updated", updated)
        return JobResponse(**updated)

    @app.post("/api/v1/jobs/{job_id}/delete-work", response_model=JobActionResponse)
    async def delete_job_work(
        request: Request,
        job_id: str,
        body: DeleteWorkRequest | None = None,
    ) -> JobActionResponse:
        permanent = bool(body.permanent) if body is not None else False
        ok, message, work_url, events, job, _saw_commit = await _run_job_lifecycle_action(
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
        try:
            provider = svc.upsert_ai_provider(
                provider_id=body.id,
                name=body.name,
                kind=body.kind,
                base_url=body.base_url,
                model=body.model,
                keychain_ref=body.keychain_ref,
                api_key=body.api_key,
                clear_api_key=body.clear_api_key,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return AIProviderResponse(**provider)

    @app.delete("/api/v1/ai-providers/{provider_id}")
    def delete_ai_provider(request: Request, provider_id: str) -> dict[str, Any]:
        svc = _get_service(request)
        svc.delete_ai_provider(provider_id)
        return {"ok": True, "id": provider_id}

    @app.post("/api/v1/ai-providers/test", response_model=AIProviderTestResponse)
    def test_ai_provider(
        request: Request, body: AIProviderTestRequest
    ) -> AIProviderTestResponse:
        svc = _get_service(request)
        result = svc.test_ai_provider(
            provider_id=body.provider_id,
            base_url=body.base_url,
            model=body.model,
            api_key=body.api_key,
        )
        return AIProviderTestResponse(**result)

    @app.post("/api/v1/ai/optimize-publish", response_model=AIOptimizePublishResponse)
    def optimize_publish(
        request: Request, body: AIOptimizePublishRequest
    ) -> AIOptimizePublishResponse:
        svc = _get_service(request)
        try:
            result = svc.optimize_publish_content(
                content_type=body.content_type,
                scope=body.scope,
                mode=body.mode,
                polish_common=body.polish_common,
                provider_id=body.provider_id,
                title=body.title,
                short_title=body.short_title,
                description=body.description,
                tags=body.tags,
                category=body.category,
                platforms=body.platforms,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return AIOptimizePublishResponse(**result)

    @app.post("/api/v1/jobs/{job_id}/reschedule", response_model=JobResponse)
    def reschedule_job(
        request: Request, job_id: str, body: RescheduleJobRequest
    ) -> JobResponse:
        svc = _get_service(request)
        updated = svc.reschedule_job(
            job_id,
            scheduled_at=body.scheduled_at,
            publish_mode=body.publish_mode,
        )
        request.app.state.event_bus.publish("job_updated", updated)
        request.app.state.scheduler.notify()
        return JobResponse(**updated)

    @app.post("/api/v1/batches/{batch_id}/relink-media", response_model=BatchResponse)
    def relink_batch_media(
        request: Request, batch_id: str, body: RelinkMediaRequest
    ) -> BatchResponse:
        svc = _get_service(request)
        updated = svc.relink_batch_media(
            batch_id,
            video_path=body.video_path,
            video_sha256=body.video_sha256,
            target_job_id=body.target_job_id,
        )
        request.app.state.event_bus.publish("batch_updated", updated)
        return BatchResponse(**updated)

    @app.get("/api/v1/templates", response_model=list[PublishTemplateResponse])
    def list_templates(request: Request) -> list[PublishTemplateResponse]:
        return [PublishTemplateResponse(**t) for t in _get_service(request).list_templates()]

    @app.post("/api/v1/templates", response_model=PublishTemplateResponse, status_code=201)
    def create_template(
        request: Request, body: PublishTemplateCreateRequest
    ) -> PublishTemplateResponse:
        tpl = _get_service(request).create_template(**body.model_dump())
        return PublishTemplateResponse(**tpl)

    @app.patch("/api/v1/templates/{template_id}", response_model=PublishTemplateResponse)
    def update_template(
        request: Request, template_id: str, body: PublishTemplateUpdateRequest
    ) -> PublishTemplateResponse:
        updates = body.model_dump(exclude_unset=True)
        tpl = _get_service(request).update_template(template_id, **updates)
        return PublishTemplateResponse(**tpl)

    @app.delete("/api/v1/templates/{template_id}")
    def delete_template(request: Request, template_id: str) -> dict[str, Any]:
        return _get_service(request).delete_template(template_id)

    @app.get("/api/v1/drafts", response_model=list[LocalDraftResponse])
    def list_drafts(request: Request) -> list[LocalDraftResponse]:
        return [LocalDraftResponse(**d) for d in _get_service(request).list_drafts()]

    @app.get("/api/v1/kv/{key}", response_model=AppKvResponse)
    def get_app_kv(request: Request, key: str) -> AppKvResponse:
        item = _get_service(request).get_kv(key)
        if item is None:
            raise NotFoundError(f"Key not found: {key}")
        return AppKvResponse(**item)

    @app.put("/api/v1/kv/{key}", response_model=AppKvResponse)
    def put_app_kv(request: Request, key: str, body: AppKvPutRequest) -> AppKvResponse:
        item = _get_service(request).set_kv(
            key,
            body.value,
            schema_version=body.schema_version,
        )
        return AppKvResponse(**item)

    @app.delete("/api/v1/kv/{key}")
    def delete_app_kv(request: Request, key: str) -> dict[str, Any]:
        return _get_service(request).delete_kv(key)

    @app.post("/api/v1/drafts", response_model=LocalDraftResponse, status_code=201)
    def create_draft(request: Request, body: LocalDraftSaveRequest) -> LocalDraftResponse:
        draft = _get_service(request).save_draft(
            draft_id=body.id,
            title=body.title,
            content_type=body.content_type,
            data=body.data,
            is_autosave=body.is_autosave,
            promote_autosave=body.promote_autosave,
        )
        return LocalDraftResponse(**draft)

    @app.put("/api/v1/drafts/{draft_id}", response_model=LocalDraftResponse)
    def update_draft(
        request: Request, draft_id: str, body: LocalDraftSaveRequest
    ) -> LocalDraftResponse:
        draft = _get_service(request).save_draft(
            draft_id=draft_id,
            title=body.title,
            content_type=body.content_type,
            data=body.data,
            is_autosave=body.is_autosave,
            promote_autosave=body.promote_autosave,
        )
        return LocalDraftResponse(**draft)

    @app.post("/api/v1/drafts/{draft_id}/duplicate", response_model=LocalDraftResponse, status_code=201)
    def duplicate_draft(request: Request, draft_id: str) -> LocalDraftResponse:
        draft = _get_service(request).duplicate_draft(draft_id)
        return LocalDraftResponse(**draft)

    @app.post("/api/v1/accounts/{account_id}/verify-identity")
    def verify_account_identity(
        request: Request,
        account_id: str,
        body: AccountIdentityVerifyRequest | None = None,
    ) -> dict[str, Any]:
        svc = _get_service(request)
        locks: AccountLockManager = request.app.state.account_locks
        account = svc.get_account(account_id)
        svc.assert_no_profile_dir_conflict(account_id, action_label="核验账号身份")
        req_body = body or AccountIdentityVerifyRequest()
        with locks.hold(
            account["profile_dir"],
            account_id=account_id,
            owner_kind="verify_identity",
            owner_id=f"vid_{uuid.uuid4().hex[:8]}",
            label="核验账号身份",
        ):
            result = svc.verify_account_identity(
                account_id,
                platform_nickname=req_body.platform_nickname,
                platform_uid=req_body.platform_uid,
                platform_avatar_url=req_body.platform_avatar_url,
                source=req_body.source,
            )
        request.app.state.event_bus.publish("account_updated", result["account"])
        return result

    @app.post("/api/v1/batch/parse-spreadsheet")
    async def parse_spreadsheet(request: Request) -> dict[str, Any]:
        raw_name = unquote(request.headers.get("x-file-name", "") or "plan.csv")
        max_bytes = 20 * 1024 * 1024
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("表格文件过大（上限 20 MB）")
            chunks.append(chunk)
        content = b"".join(chunks)
        if not content:
            raise ValueError("上传的表格文件为空")
        return parse_spreadsheet_bytes(raw_name, content)

    @app.post("/api/v1/media/extract-covers")
    def extract_multi_ratio_covers(
        request: Request,
        body: ExtractCoversRequest,
    ) -> dict[str, Any]:
        target = Path(body.video_path).expanduser().resolve()
        if not target.is_file():
            raise NotFoundError(f"Video file not found: {target}")
        if target.suffix.lower() not in VIDEO_EXTS:
            raise ValueError("仅支持从视频文件批量生成封面")
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            raise NotFoundError("未检测到 ffmpeg，无法自动抽帧生成封面")
        ratio_dims = {
            "16:9": (1280, 720),
            "4:3": (1200, 900),
            "3:4": (900, 1200),
        }
        media_dir = ensure_secure_dir(request.app.state.settings.media_dir, mode=0o700)
        stat = target.stat()
        at_key = f"{body.at:.2f}"
        base_hash = hashlib.sha256(
            f"{target}:{stat.st_size}:{stat.st_mtime_ns}:{at_key}".encode("utf-8")
        ).hexdigest()[:12]
        covers: dict[str, dict[str, Any]] = {}
        for raw_ratio in body.ratios:
            ratio = raw_ratio.strip()
            if ratio not in ratio_dims:
                continue
            tw, th = ratio_dims[ratio]
            safe_ratio = ratio.replace(":", "x")
            out_path = media_dir / f"autocover_{base_hash}_{safe_ratio}.jpg"
            if not out_path.is_file():
                vf = f"scale={tw}:{th}:force_original_aspect_ratio=increase,crop={tw}:{th}"
                win_kwargs: dict[str, Any] = (
                    {"creationflags": windows_no_window_flags()} if os.name == "nt" else {}
                )
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-v",
                        "error",
                        "-ss",
                        at_key,
                        "-i",
                        str(target),
                        "-frames:v",
                        "1",
                        "-vf",
                        vf,
                        "-q:v",
                        "3",
                        str(out_path),
                    ],
                    capture_output=True,
                    timeout=20,
                    check=False,
                    **win_kwargs,
                )
                if proc.returncode != 0 or not out_path.is_file():
                    err_text = proc.stderr.decode("utf-8", errors="replace").strip()
                    raise ValueError(f"生成 {ratio} 封面失败：{err_text or 'ffmpeg 退出异常'}")
                if os.name != "nt":
                    os.chmod(out_path, 0o600)
            covers[ratio] = {"path": str(out_path), "width": tw, "height": th}
        if not covers:
            raise ValueError("未指定有效的封面比例（支持 16:9 / 4:3 / 3:4）")
        return {"video_path": str(target), "at": body.at, "covers": covers}

    @app.get("/api/v1/jobs/{job_id}/evidence")
    def list_job_evidence(request: Request, job_id: str) -> list[dict[str, Any]]:
        svc = _get_service(request)
        return svc.list_job_evidence(job_id, request.app.state.settings)

    @app.post("/api/v1/jobs/{job_id}/evidence", response_model=JobResponse)
    async def attach_job_evidence(
        request: Request,
        job_id: str,
        verification_status: str | None = Query(default=None),
        note: str = Query(default=""),
    ) -> JobResponse:
        svc = _get_service(request)
        svc.get_job(job_id)  # Ensure job exists before writing any file.
        ctype = (request.headers.get("content-type") or "").lower()
        if "application/json" in ctype:
            raw_json = await request.json()
            body = JobEvidenceUpdateRequest(**(raw_json if isinstance(raw_json, dict) else {}))
            updated = svc.attach_job_evidence(
                job_id,
                verification_status=body.verification_status,
                note=body.note,
                evidence_path=body.evidence_path,
                evidence_label=body.evidence_label,
            )
        else:
            raw_name = unquote(request.headers.get("x-file-name", "") or "evidence.png")
            safe_name = _sanitize_media_name(raw_name)
            ev_path: str | None = None
            raw_bytes = await request.body()
            if raw_bytes:
                if len(raw_bytes) > 15 * 1024 * 1024:
                    raise ValueError("回执截图过大（上限 15 MB）")
                ev_dir = ensure_secure_dir(
                    request.app.state.settings.home_dir / "evidence" / job_id,
                    mode=0o700,
                )
                digest = hashlib.sha256(raw_bytes).hexdigest()[:10]
                dest = ev_dir / f"{digest}_{safe_name}"
                dest.write_bytes(raw_bytes)
                if os.name != "nt":
                    os.chmod(dest, 0o600)
                ev_path = str(dest.resolve())
            clean_status = verification_status.strip() if verification_status and verification_status.strip() else None
            updated = svc.attach_job_evidence(
                job_id,
                verification_status=clean_status,
                note=note,
                evidence_path=ev_path,
                evidence_label=safe_name if ev_path else "",
            )
        request.app.state.event_bus.publish("job_updated", updated)
        return JobResponse(**updated)

    @app.get("/api/v1/drafts/{draft_id}/versions", response_model=list[LocalDraftVersionResponse])
    def list_draft_versions(request: Request, draft_id: str) -> list[LocalDraftVersionResponse]:
        return [
            LocalDraftVersionResponse(**v)
            for v in _get_service(request).list_draft_versions(draft_id)
        ]

    @app.post("/api/v1/drafts/{draft_id}/versions/{version_id}/restore", response_model=LocalDraftResponse)
    def restore_draft_version(
        request: Request, draft_id: str, version_id: str
    ) -> LocalDraftResponse:
        draft = _get_service(request).restore_draft_version(draft_id, version_id)
        return LocalDraftResponse(**draft)

    @app.delete("/api/v1/drafts/{draft_id}")
    def delete_draft(request: Request, draft_id: str) -> dict[str, Any]:
        return _get_service(request).delete_draft(draft_id)

    @app.get("/api/v1/updates/state")
    def get_update_state(request: Request) -> dict[str, Any]:
        updater: UpdateManager = request.app.state.updater
        return updater.get_state()

    @app.put("/api/v1/updates/settings")
    def put_update_settings(request: Request, body: UpdateSettingsRequest) -> dict[str, Any]:
        svc = _get_service(request)
        updater: UpdateManager = request.app.state.updater
        prev = svc.get_update_settings()
        updated = svc.update_update_settings(
            auto_check=body.auto_check,
            auto_download_install=body.auto_download_install,
            channel=body.channel,
            skipped_version=body.skipped_version,
        )
        if body.channel is not None and updated["channel"] != prev["channel"]:
            updater.on_channel_changed(updated["channel"])
        else:
            request.app.state.event_bus.publish("update_status", updater.get_state())
        return updater.get_state()

    @app.post("/api/v1/updates/check")
    async def post_update_check(
        request: Request, body: UpdateCheckRequest | None = None
    ) -> dict[str, Any]:
        updater: UpdateManager = request.app.state.updater
        return await updater.check_for_updates(
            manual=True, channel=body.channel if body is not None else None
        )

    @app.post("/api/v1/updates/download")
    async def post_update_download(
        request: Request, body: UpdateDownloadRequest | None = None
    ) -> dict[str, Any]:
        updater: UpdateManager = request.app.state.updater
        if body is not None and body.wait:
            return await updater.download_update()
        return updater.start_background_download()

    @app.post("/api/v1/updates/install")
    async def post_update_install(
        request: Request, body: UpdateInstallRequest | None = None
    ) -> dict[str, Any]:
        updater: UpdateManager = request.app.state.updater
        return await updater.install_update(
            defer_if_busy=body.defer_if_busy if body is not None else False
        )

    @app.get("/api/v1/telemetry/state")
    def get_telemetry_state(request: Request) -> dict[str, Any]:
        telemetry: TelemetryManager = request.app.state.telemetry
        return telemetry.get_state()

    @app.put("/api/v1/telemetry/settings")
    def put_telemetry_settings(
        request: Request, body: TelemetrySettingsUpdateRequest
    ) -> dict[str, Any]:
        svc = _get_service(request)
        telemetry: TelemetryManager = request.app.state.telemetry
        prev = svc.get_telemetry_settings()
        updated = svc.update_telemetry_settings(
            check_platform_status=body.check_platform_status,
            share_anonymous_telemetry=body.share_anonymous_telemetry,
            endpoint_url=body.endpoint_url,
        )
        state = telemetry.get_state()
        request.app.state.event_bus.publish("telemetry_settings_updated", state)
        if updated["check_platform_status"] and not prev["check_platform_status"]:
            telemetry.trigger_background_refresh("24h")
        return state

    @app.get("/api/v1/platform-status")
    async def get_platform_status(
        request: Request,
        window: Literal["24h", "7d", "30d"] = Query(default="24h"),
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        telemetry: TelemetryManager = request.app.state.telemetry
        return await telemetry.get_platform_status(window=window, force_refresh=refresh)

    @app.post("/api/v1/telemetry/report-job")
    async def post_telemetry_report_job(
        request: Request, body: TelemetryJobReportRequest
    ) -> dict[str, Any]:
        svc = _get_service(request)
        telemetry: TelemetryManager = request.app.state.telemetry
        job = svc.get_job(body.job_id)
        batch = svc.get_batch(job["batch_id"])
        payload_dict = job.get("payload") or {}
        is_dry_run = bool(
            payload_dict.get("dry_run")
            or str(job.get("work_id") or "").startswith("dryrun_")
            or "dry-run.sadou.local" in str(job.get("work_url") or "")
            or "dry-run.sau-desktop.local" in str(job.get("work_url") or "")
        )
        if is_dry_run:
            raise ValueError("模拟演练任务不参与社区匿名上报")

        if body.enable_telemetry:
            svc.update_telemetry_settings(share_anonymous_telemetry=True)
            request.app.state.event_bus.publish(
                "telemetry_settings_updated", telemetry.get_state()
            )

        status_val = str(job.get("status") or "").lower()
        outcome = status_val if status_val in ("success", "failed", "unknown") else "unknown"
        err_code = job.get("error_code")
        pub_payload = telemetry.report_publish_outcome(
            platform=job["platform"],
            content_type=str(batch.get("content_type") or "video"),
            outcome=outcome,
            error_code=err_code,
            stage="manual_report",
            duration_ms=0,
            dry_run=False,
        )
        crash_payload = None
        if err_code == "engine_bug" or outcome == "failed":
            crash_payload = telemetry.report_crash(
                source="runner",
                platform=job["platform"],
                error_code=str(err_code or "engine_bug"),
                summary=str(job.get("error_detail") or "Publish failure"),
            )
        return {
            "reported": bool(pub_payload or crash_payload),
            "state": telemetry.get_state(),
            "preview": {
                "publish_event": pub_payload,
                "crash_event": crash_payload,
            },
        }

    return app
