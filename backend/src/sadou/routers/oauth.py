"""FastAPI router: oauth."""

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

@router.get("/api/v1/accounts/{account_id}/x-credentials", response_model=XCredentialsStatusResponse)
def get_x_credentials(request: Request, account_id: str) -> XCredentialsStatusResponse:
    svc = _get_service(request)
    return XCredentialsStatusResponse(**svc.get_x_credentials_status(account_id))


@router.put("/api/v1/accounts/{account_id}/x-credentials", response_model=XCredentialsStatusResponse)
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


@router.post("/api/v1/accounts/{account_id}/x-oauth2/authorize", response_model=XCredentialsStatusResponse)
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


@router.delete("/api/v1/accounts/{account_id}/x-credentials", response_model=XCredentialsStatusResponse)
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


@router.get("/api/v1/accounts/{account_id}/youtube-credentials", response_model=YouTubeCredentialsStatusResponse)
def get_youtube_credentials(request: Request, account_id: str) -> YouTubeCredentialsStatusResponse:
    svc = _get_service(request)
    return YouTubeCredentialsStatusResponse(**svc.get_youtube_credentials_status(account_id))


@router.put("/api/v1/accounts/{account_id}/youtube-credentials", response_model=YouTubeCredentialsStatusResponse)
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


@router.post("/api/v1/accounts/{account_id}/youtube-oauth2/authorize", response_model=YouTubeCredentialsStatusResponse)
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


@router.delete("/api/v1/accounts/{account_id}/youtube-credentials", response_model=YouTubeCredentialsStatusResponse)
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


@router.get("/api/v1/accounts/{account_id}/threads-credentials", response_model=ThreadsCredentialsStatusResponse)
def get_threads_credentials(request: Request, account_id: str) -> ThreadsCredentialsStatusResponse:
    svc = _get_service(request)
    return ThreadsCredentialsStatusResponse(**svc.get_threads_credentials_status(account_id))


@router.put("/api/v1/accounts/{account_id}/threads-credentials", response_model=ThreadsCredentialsStatusResponse)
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


@router.post("/api/v1/accounts/{account_id}/threads-oauth/exchange", response_model=ThreadsCredentialsStatusResponse)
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


@router.delete("/api/v1/accounts/{account_id}/threads-credentials", response_model=ThreadsCredentialsStatusResponse)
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

