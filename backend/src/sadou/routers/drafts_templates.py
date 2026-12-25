"""FastAPI router: drafts_templates."""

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

@router.get("/api/v1/templates", response_model=list[PublishTemplateResponse])
def list_templates(request: Request) -> list[PublishTemplateResponse]:
    return [PublishTemplateResponse(**t) for t in _get_service(request).list_templates()]


@router.post("/api/v1/templates", response_model=PublishTemplateResponse, status_code=201)
def create_template(
    request: Request, body: PublishTemplateCreateRequest
) -> PublishTemplateResponse:
    tpl = _get_service(request).create_template(**body.model_dump())
    return PublishTemplateResponse(**tpl)


@router.patch("/api/v1/templates/{template_id}", response_model=PublishTemplateResponse)
def update_template(
    request: Request, template_id: str, body: PublishTemplateUpdateRequest
) -> PublishTemplateResponse:
    updates = body.model_dump(exclude_unset=True)
    tpl = _get_service(request).update_template(template_id, **updates)
    return PublishTemplateResponse(**tpl)


@router.delete("/api/v1/templates/{template_id}")
def delete_template(request: Request, template_id: str) -> dict[str, Any]:
    return _get_service(request).delete_template(template_id)


@router.get("/api/v1/drafts", response_model=list[LocalDraftResponse])
def list_drafts(request: Request) -> list[LocalDraftResponse]:
    return [LocalDraftResponse(**d) for d in _get_service(request).list_drafts()]


@router.post("/api/v1/drafts", response_model=LocalDraftResponse, status_code=201)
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


@router.put("/api/v1/drafts/{draft_id}", response_model=LocalDraftResponse)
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


@router.post("/api/v1/drafts/{draft_id}/duplicate", response_model=LocalDraftResponse, status_code=201)
def duplicate_draft(request: Request, draft_id: str) -> LocalDraftResponse:
    draft = _get_service(request).duplicate_draft(draft_id)
    return LocalDraftResponse(**draft)


@router.get("/api/v1/drafts/{draft_id}/versions", response_model=list[LocalDraftVersionResponse])
def list_draft_versions(request: Request, draft_id: str) -> list[LocalDraftVersionResponse]:
    return [
        LocalDraftVersionResponse(**v)
        for v in _get_service(request).list_draft_versions(draft_id)
    ]


@router.post("/api/v1/drafts/{draft_id}/versions/{version_id}/restore", response_model=LocalDraftResponse)
def restore_draft_version(
    request: Request, draft_id: str, version_id: str
) -> LocalDraftResponse:
    draft = _get_service(request).restore_draft_version(draft_id, version_id)
    return LocalDraftResponse(**draft)


@router.delete("/api/v1/drafts/{draft_id}")
def delete_draft(request: Request, draft_id: str) -> dict[str, Any]:
    return _get_service(request).delete_draft(draft_id)

