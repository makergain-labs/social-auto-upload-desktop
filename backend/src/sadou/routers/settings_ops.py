"""FastAPI router: settings_ops."""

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
from sadou.services.common import resolve_commit_mode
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

@router.get("/api/v1/analytics/overview")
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


@router.get("/api/v1/notifications/settings", response_model=NotificationSettingsResponse)
def get_notification_settings(request: Request) -> NotificationSettingsResponse:
    svc = _get_service(request)
    return NotificationSettingsResponse(**svc.get_notification_settings())


@router.put("/api/v1/notifications/settings", response_model=NotificationSettingsResponse)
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


@router.post("/api/v1/notifications/test")
def test_notification(
    request: Request, body: NotificationTestRequest | None = None
) -> dict[str, Any]:
    notifier: Notifier = request.app.state.notifier
    return notifier.notify(
        "complete",
        title="提醒已经能用了",
        subtitle="这是一条测试",
        message="发布成功、发布失败、平台要你验证时，都会这样提醒你。",
        target_webhook_id=body.webhook_id if body is not None else None,
    )


@router.get("/api/v1/updates/state")
def get_update_state(request: Request) -> dict[str, Any]:
    updater: UpdateManager = request.app.state.updater
    return updater.get_state()


@router.put("/api/v1/updates/settings")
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


@router.post("/api/v1/updates/check")
async def post_update_check(
    request: Request, body: UpdateCheckRequest | None = None
) -> dict[str, Any]:
    updater: UpdateManager = request.app.state.updater
    return await updater.check_for_updates(
        manual=True, channel=body.channel if body is not None else None
    )


@router.post("/api/v1/updates/download")
async def post_update_download(
    request: Request, body: UpdateDownloadRequest | None = None
) -> dict[str, Any]:
    updater: UpdateManager = request.app.state.updater
    if body is not None and body.wait:
        return await updater.download_update()
    return updater.start_background_download()


@router.post("/api/v1/updates/install")
async def post_update_install(
    request: Request, body: UpdateInstallRequest | None = None
) -> dict[str, Any]:
    updater: UpdateManager = request.app.state.updater
    return await updater.install_update(
        defer_if_busy=body.defer_if_busy if body is not None else False
    )


@router.get("/api/v1/telemetry/state")
def get_telemetry_state(request: Request) -> dict[str, Any]:
    telemetry: TelemetryManager = request.app.state.telemetry
    return telemetry.get_state()


@router.put("/api/v1/telemetry/settings")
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


@router.post("/api/v1/telemetry/report-job")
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
        publish_mode=resolve_commit_mode(job["platform"], payload_dict),
        risk_signal=payload_dict.get("risk_signal"),
        once=not body.enable_telemetry,
    )
    crash_payload = None
    # 风控情况只报固定名单里的信号；带文字摘要的只用于软件故障
    if err_code == "engine_bug" or (outcome == "failed" and not payload_dict.get("risk_signal")):
        crash_payload = telemetry.report_crash(
            source="runner",
            platform=job["platform"],
            error_code=str(err_code or "engine_bug"),
            summary=str(job.get("error_detail") or "Publish failure"),
            once=not body.enable_telemetry,
        )
    return {
        "reported": bool(pub_payload or crash_payload),
        "state": telemetry.get_state(),
        "preview": {
            "publish_event": pub_payload,
            "crash_event": crash_payload,
        },
    }

