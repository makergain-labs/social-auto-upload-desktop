"""FastAPI router: system."""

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

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from sadou import __version__
from sadou.account_locks import AccountBusyError, AccountLockManager
from sadou.adapters.sau_adapter import SauAdapter
from sadou.browser import (
    BROWSER_INSTALL_LINKS,
    detect_browsers,
    detect_preferred_browser,
    get_configured_browser_path,
    resolve_headless_browser_executable,
    set_configured_browser_path,
    windows_no_window_flags,
)
from sadou.config import Settings, ensure_secure_dir, exclude_from_macos_backup
from pydantic import BaseModel
from sadou.browser_sessions import ManualBrowserSessionManager
from sadou.db import Database
from sadou.events import EventBus
from sadou.login_sessions import DEFAULT_LOGIN_TIMEOUT_SECONDS, LoginSessionManager
from sadou.log_export import logs_zip_filename, reveal_file, save_logs_zip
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
    BrowserCustomPathRequest,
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


from sadou.routers.deps import (
    ARTICLE_EXTS,
    AUDIO_EXTS,
    IMAGE_EXTS,
    IMAGE_MIME_MAP,
    VIDEO_EXTS,
    _EmbeddedReleaseRequest,
    _EmbeddedSyncRequest,
    _OpenBrowserRequest,
    _OpenBrowserResponse,
    _RetryJobRequest,
    _classify_cover_ratio,
    _classify_media,
    _enrich_media_metadata,
    _ensure_vendored_sau_on_path,
    _find_engine_manifest,
    _format_events_transcript,
    _get_service,
    _probe_video_metadata,
    _read_article_text,
    _read_image_dimensions,
    _run_job_lifecycle_action,
    _safe_append_system_log,
    _sanitize_media_name,
    _should_persist_api_warning,
)

router = APIRouter()

@router.get("/health", response_model=HealthResponse)
def health(request: Request) -> HealthResponse:
    db: Database = request.app.state.db
    preferred = detect_preferred_browser(home_dir=request.app.state.settings.home_dir)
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


@router.post("/api/v1/daemon/shutdown")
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


@router.get("/api/v1/events")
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


def _build_browser_list_response(home_dir: Path) -> BrowserListResponse:
    saved_custom = get_configured_browser_path(home_dir=home_dir)
    detected = detect_browsers(probe_version=False, home_dir=home_dir)
    items = [BrowserInfoResponse(**asdict(b)) for b in detected]
    return BrowserListResponse(
        browsers=items,
        preferred=items[0] if items else None,
        custom_path=saved_custom,
        install_links=BROWSER_INSTALL_LINKS,
    )


@router.get("/api/v1/system/browsers", response_model=BrowserListResponse)
def list_browsers(request: Request) -> BrowserListResponse:
    return _build_browser_list_response(request.app.state.settings.home_dir)


@router.put("/api/v1/system/browsers/custom-path", response_model=BrowserListResponse)
def update_custom_browser_path(
    request: Request,
    body: BrowserCustomPathRequest,
) -> BrowserListResponse:
    home_dir = request.app.state.settings.home_dir
    try:
        set_configured_browser_path(body.path, home_dir=home_dir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _build_browser_list_response(home_dir)


@router.get("/api/v1/system/manifest")
def get_manifest() -> dict[str, Any]:
    return _find_engine_manifest()


@router.get("/api/v1/system/policies")
def get_policies() -> dict[str, Any]:
    return {k: v.to_dict() for k, v in PLATFORM_POLICIES.items()}


@router.get("/api/v1/system/platforms")
def get_platforms() -> dict[str, Any]:
    from sadou.platforms import list_platform_specs

    items = []
    for spec in list_platform_specs():
        entry = spec.to_public_dict()
        policy = PLATFORM_POLICIES.get(spec.key)
        if policy is not None:
            entry["policy"] = policy.to_dict()
        items.append(entry)
    return {"platforms": items, "count": len(items)}


@router.get("/api/v1/system/selector-registry")
def get_selector_registry(request: Request) -> dict[str, Any]:
    from sadou.upstream_bridge import VENDORED_SAU_DIR

    vendor_str = str(VENDORED_SAU_DIR)
    if vendor_str not in sys.path:
        sys.path.insert(0, vendor_str)
    from utils.selector_registry import inspect_selector_registry

    return inspect_selector_registry(
        request.app.state.settings.selector_registry_override_path
    )


@router.get("/api/v1/system/storage")
def get_storage(request: Request) -> dict[str, Any]:
    svc = _get_service(request)
    return svc.storage_summary(request.app.state.settings)


@router.post("/api/v1/system/storage/clean-media")
def clean_storage_media(request: Request) -> dict[str, Any]:
    svc = _get_service(request)
    return svc.clean_orphan_media(request.app.state.settings)


@router.post("/api/v1/system/storage/open-dir")
def open_storage_dir(request: Request, body: OpenStorageDirRequest | None = None) -> dict[str, Any]:
    target = body.target if body is not None else "home"
    settings = request.app.state.settings
    target_map = {
        "home": request.app.state.settings.home_dir,
        "logs": request.app.state.settings.logs_dir,
        "profiles": request.app.state.settings.profiles_dir,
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


@router.post("/api/v1/system/open-url")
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


@router.post("/api/v1/system/pick-files")
async def system_pick_files(body: PickFilesRequest | None = None) -> dict[str, Any]:
    req = body or PickFilesRequest()
    return await asyncio.to_thread(
        pick_local_files,
        multiple=req.multiple,
        directory=req.directory,
        title=req.title,
        extensions=req.extensions or None,
    )


@router.post("/api/v1/logs/prune")
def prune_logs(request: Request, body: LogPruneRequest | None = None) -> dict[str, int]:
    days = body.retention_days if body is not None else default_retention_days()
    return prune_old_logs(
        request.app.state.settings.logs_dir,
        request.app.state.db,
        retention_days=days,
        engine_logs_dir=request.app.state.settings.engine_logs_dir,
    )


def _build_logs_zip(request: Request) -> bytes:
    return export_logs_zip(
        request.app.state.settings.logs_dir,
        request.app.state.db,
        retention_days=default_retention_days(),
        engine_logs_dir=request.app.state.settings.engine_logs_dir,
    )


@router.post("/api/v1/logs/export-to-downloads")
def export_logs_to_downloads(request: Request) -> dict[str, Any]:
    """存到“下载”文件夹，并在访达 / 文件资源管理器里选中。"""
    try:
        target = save_logs_zip(_build_logs_zip(request))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"日志包没有保存成功：{exc}") from exc
    # 只有最近导出的这一个文件可以用下面的接口再次打开
    request.app.state.last_logs_export = target
    return {"ok": True, "path": str(target), "filename": target.name, "revealed": reveal_file(target)}


@router.post("/api/v1/logs/reveal-export")
def reveal_logs_export(request: Request) -> dict[str, Any]:
    target = getattr(request.app.state, "last_logs_export", None)
    if target is None or not target.is_file():
        raise HTTPException(status_code=404, detail="日志包已经不在原来的位置，请重新导出")
    return {"ok": reveal_file(target)}


@router.get("/api/v1/logs/export")
def download_logs_zip(request: Request) -> Response:
    data = _build_logs_zip(request)
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{logs_zip_filename()}"'},
    )


@router.get("/api/v1/logs/system", response_model=list[SystemLogResponse])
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


@router.post("/api/v1/logs/client-error")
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


@router.get("/api/v1/kv/{key}", response_model=AppKvResponse)
def get_app_kv(request: Request, key: str) -> AppKvResponse:
    item = _get_service(request).get_kv(key)
    if item is None:
        raise NotFoundError(f"Key not found: {key}")
    return AppKvResponse(**item)


@router.put("/api/v1/kv/{key}", response_model=AppKvResponse)
def put_app_kv(request: Request, key: str, body: AppKvPutRequest) -> AppKvResponse:
    item = _get_service(request).set_kv(
        key,
        body.value,
        schema_version=body.schema_version,
    )
    return AppKvResponse(**item)


@router.delete("/api/v1/kv/{key}")
def delete_app_kv(request: Request, key: str) -> dict[str, Any]:
    return _get_service(request).delete_kv(key)


@router.get("/api/v1/platform-status")
async def get_platform_status(
    request: Request,
    window: Literal["24h", "7d", "30d"] = Query(default="24h"),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    telemetry: TelemetryManager = request.app.state.telemetry
    return await telemetry.get_platform_status(window=window, force_refresh=refresh)

