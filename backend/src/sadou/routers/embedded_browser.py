"""FastAPI router: embedded_browser."""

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

@router.post("/api/v1/accounts/embedded-browser/release-all")
def release_all_embedded_browsers(request: Request) -> dict[str, Any]:
    mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
    return mgr.release_all_embedded()


@router.post("/api/v1/accounts/{account_id}/embedded-browser/acquire")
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


@router.post("/api/v1/accounts/{account_id}/embedded-browser/release")
def release_embedded_browser(
    request: Request,
    account_id: str,
    body: _EmbeddedReleaseRequest | None = None,
) -> dict[str, Any]:
    mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
    lease_id = body.lease_id if body is not None else None
    return mgr.release_embedded(account_id, lease_id=lease_id)


@router.post("/api/v1/accounts/{account_id}/embedded-browser/sync-session")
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

