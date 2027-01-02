"""FastAPI application factory for the 撒豆自动投稿 (Sadou) local daemon."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import traceback
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from sadou import __version__
from sadou.account_locks import AccountBusyError, AccountLockManager
from sadou.adapters.native_api import NativeApiAdapter
from sadou.adapters.router import CompositeAdapter
from sadou.adapters.sau_adapter import SauAdapter
from sadou.auto_check import AccountChecks, AutoAccountChecker
from sadou.browser_sessions import ManualBrowserSessionManager
from sadou.config import Settings, ensure_secure_dir, exclude_from_macos_backup
from sadou.db import Database
from sadou.events import EventBus
from sadou.logging_store import default_retention_days, prune_old_logs, setup_file_logging
from sadou.login_import import LoginImportManager
from sadou.login_sessions import LoginSessionManager
from sadou.notifier import Notifier
from sadou.routers import register_routers
from sadou.routers.deps import _safe_append_system_log, _should_persist_api_warning
from sadou.scheduler import JobScheduler
from sadou.security import LocalSecurityMiddleware
from sadou.service import ControlPlaneService
from sadou.state_machine import DuplicateJobError, InvalidTransitionError, NotFoundError
from sadou.telemetry import TelemetryManager
from sadou.updater import UpdateBusyError, UpdateManager

logger = logging.getLogger("sadou.api")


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
        if runner_command is not None:
            adapter = SauAdapter(runner_command=runner_command)
        else:
            adapter = CompositeAdapter(
                native_adapter=NativeApiAdapter(),
                browser_adapter=SauAdapter(),
            )
        account_locks = AccountLockManager()
        profile_conflicts = service.audit_profile_dir_conflicts()
        manual_browsers = ManualBrowserSessionManager(
            service=service,
            account_locks=account_locks,
            event_bus=event_bus,
            recheck_login=lambda account_id: app.state.account_checks.check_one(service.get_account(account_id)),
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
        app.state.login_import = LoginImportManager(
            on_received=lambda: event_bus.publish("login_import_received", {})
        )
        app.state.scheduler = scheduler
        app.state.account_checks = AccountChecks(app)
        auto_checker = AutoAccountChecker(
            service=service,
            checks=app.state.account_checks,
            notifier=notifier,
            posting_busy=scheduler.is_posting,
        )
        if enable_scheduler:
            scheduler.start()
            auto_checker.start()
            updater.start()
            telemetry.start()
        try:
            yield
        finally:
            logger.info("Daemon shutting down (v%s)", __version__)
            app.state.login_import.stop()
            await login_sessions.stop_all()
            await manual_browsers.shutdown()
            if enable_scheduler:
                await auto_checker.stop()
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

    register_routers(app)
    return app
