"""FastAPI application factory for the SAU Desktop local daemon."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from sau_desktop import __version__
from sau_desktop.browser import BROWSER_INSTALL_LINKS, detect_browsers, detect_preferred_browser
from sau_desktop.config import Settings, ensure_secure_dir
from sau_desktop.db import Database
from sau_desktop.schemas import (
    AccountCreateRequest,
    AccountGroupCreateRequest,
    AccountGroupResponse,
    AccountResponse,
    BatchCreateRequest,
    BatchResponse,
    BrowserInfoResponse,
    BrowserListResponse,
    CancelJobRequest,
    HealthResponse,
    JobLogResponse,
    JobResponse,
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


def create_app(
    settings: Settings,
    *,
    token: str,
    bound_port: int | None = None,
) -> FastAPI:
    """Create the authenticated FastAPI control plane application."""
    port = bound_port if bound_port is not None else settings.port
    allowed_host = f"127.0.0.1:{port}"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        ensure_secure_dir(settings.home_dir, mode=0o700)
        ensure_secure_dir(settings.profiles_dir, mode=0o700)
        db = Database(settings.db_path)
        db.init_schema()
        service = ControlPlaneService(db, settings.profiles_dir)
        recovery_summary = service.recover_stale_jobs()
        app.state.settings = settings
        app.state.db = db
        app.state.service = service
        app.state.recovery_summary = recovery_summary
        try:
            yield
        finally:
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

    @app.get("/api/v1/system/browsers", response_model=BrowserListResponse)
    def list_browsers() -> BrowserListResponse:
        detected = detect_browsers(probe_version=False)
        items = [BrowserInfoResponse(**asdict(b)) for b in detected]
        return BrowserListResponse(
            browsers=items,
            preferred=items[0] if items else None,
            install_links=BROWSER_INSTALL_LINKS,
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
        )
        return AccountGroupResponse(**group)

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
            account_id=body.account_id,
        )
        return AccountResponse(**account)

    @app.get("/api/v1/accounts", response_model=list[AccountResponse])
    def list_accounts(request: Request) -> list[AccountResponse]:
        svc = _get_service(request)
        return [AccountResponse(**a) for a in svc.list_accounts()]

    @app.post("/api/v1/batches", response_model=BatchResponse, status_code=201)
    def create_batch(request: Request, body: BatchCreateRequest) -> BatchResponse:
        svc = _get_service(request)
        batch = svc.create_batch_with_jobs(
            title_hint=body.title_hint,
            video_path=body.video_path,
            video_sha256=body.video_sha256,
            cover_map=body.cover_map,
            scheduled_at=body.scheduled_at,
            ai_declaration=body.ai_declaration,
            initial_status=JobStatus(body.initial_status),
            jobs_spec=[j.model_dump() for j in body.jobs],
        )
        return BatchResponse(**batch)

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

    @app.post("/api/v1/jobs/{job_id}/retry", response_model=JobResponse)
    def retry_job(request: Request, job_id: str) -> JobResponse:
        svc = _get_service(request)
        return JobResponse(**svc.retry_job(job_id))

    @app.post("/api/v1/batches/{batch_id}/retry-failed", response_model=RetryFailedBatchResponse)
    def retry_failed_in_batch(request: Request, batch_id: str) -> RetryFailedBatchResponse:
        svc = _get_service(request)
        return RetryFailedBatchResponse(**svc.retry_failed_in_batch(batch_id))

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
        return JobResponse(**resolved)

    @app.post("/api/v1/jobs/{job_id}/cancel", response_model=JobResponse)
    def cancel_job(
        request: Request,
        job_id: str,
        body: CancelJobRequest | None = None,
    ) -> JobResponse:
        svc = _get_service(request)
        reason = body.reason if body is not None else "Cancelled by user"
        return JobResponse(**svc.cancel_job(job_id, reason=reason))

    return app
