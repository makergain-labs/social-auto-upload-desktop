"""FastAPI router: accounts."""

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
from types import SimpleNamespace
from typing import Any, Literal
from urllib.parse import unquote, urlparse

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from sadou import __version__
from sadou.account_locks import AccountBusyError, AccountLockManager
from sadou.adapters._engine_loader import load_engine_module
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
    AccountsCheckRequest,
    AccountsCheckResponse,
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

@router.post("/api/v1/account-groups", response_model=AccountGroupResponse, status_code=201)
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


@router.patch("/api/v1/account-groups/{group_id}", response_model=AccountGroupResponse)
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


@router.put("/api/v1/account-groups/{group_id}/members", response_model=AccountGroupResponse)
def replace_group_members(
    request: Request, group_id: str, body: GroupMembersReplaceRequest
) -> AccountGroupResponse:
    svc = _get_service(request)
    group = svc.set_group_members(group_id, body.account_ids)
    request.app.state.event_bus.publish("group_updated", group)
    return AccountGroupResponse(**group)


@router.post("/api/v1/account-groups/{group_id}/members", response_model=AccountGroupResponse)
def add_group_member(
    request: Request, group_id: str, body: GroupMemberAddRequest
) -> AccountGroupResponse:
    svc = _get_service(request)
    group = svc.add_group_member(group_id, body.account_id)
    request.app.state.event_bus.publish("group_updated", group)
    return AccountGroupResponse(**group)


@router.delete(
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


@router.delete("/api/v1/account-groups/{group_id}")
def delete_account_group(request: Request, group_id: str) -> dict[str, Any]:
    svc = _get_service(request)
    result = svc.delete_account_group(group_id)
    request.app.state.event_bus.publish("group_deleted", result)
    return result


@router.get("/api/v1/account-groups", response_model=list[AccountGroupResponse])
def list_account_groups(request: Request) -> list[AccountGroupResponse]:
    svc = _get_service(request)
    return [AccountGroupResponse(**g) for g in svc.list_account_groups()]


@router.post("/api/v1/accounts", response_model=AccountResponse, status_code=201)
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


@router.patch("/api/v1/accounts/{account_id}", response_model=AccountResponse)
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


@router.post("/api/v1/accounts/{account_id}/clear-session")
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


@router.put("/api/v1/accounts/{account_id}/groups", response_model=AccountResponse)
def replace_account_groups(
    request: Request, account_id: str, body: AccountGroupsReplaceRequest
) -> AccountResponse:
    svc = _get_service(request)
    account = svc.set_account_groups(account_id, body.group_ids)
    request.app.state.event_bus.publish("account_updated", account)
    return AccountResponse(**account)


@router.get("/api/v1/accounts/login-sessions", response_model=list[LoginSessionResponse])
def list_login_sessions(request: Request) -> list[LoginSessionResponse]:
    mgr: LoginSessionManager = request.app.state.login_sessions
    return [LoginSessionResponse(**item) for item in mgr.list_sessions()]


@router.get("/api/v1/accounts", response_model=list[AccountResponse])
def list_accounts(request: Request) -> list[AccountResponse]:
    svc = _get_service(request)
    return [AccountResponse(**a) for a in svc.list_accounts()]


@router.delete("/api/v1/accounts/{account_id}")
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


def _is_inconclusive(error_code: str | None, message: str, *, cancelled: bool) -> bool:
    if is_account_mismatch_error(message):
        return False
    return cancelled or error_code in ("network", "engine_bug") or "被占用" in message


@router.post("/api/v1/accounts/{account_id}/check", response_model=AccountActionResponse)
async def check_account(
    request: Request,
    account_id: str,
    online: bool = Query(default=False),
) -> AccountActionResponse:
    return await run_account_check(request.app, account_id, online=online)


@router.post("/api/v1/accounts/check-many", response_model=AccountsCheckResponse)
async def check_many_accounts(request: Request, body: AccountsCheckRequest) -> AccountsCheckResponse:
    """在线检测多个账号：不同平台同时查，同一个平台一个一个查。"""
    items = await request.app.state.account_checks.check_many(body.account_ids)
    return AccountsCheckResponse(items=items)


async def run_account_check(
    app: FastAPI,
    account_id: str,
    *,
    online: bool,
    apply_failure: bool = True,
) -> AccountActionResponse:
    """检测一个账号。``apply_failure=False`` 时，没通过只返回结果，不改账号状态（登录的是别的账号时除外）。"""
    request = SimpleNamespace(app=app)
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
        preferred = detect_preferred_browser(home_dir=request.app.state.settings.home_dir)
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
            if online and not ok and error_code == "auth_required":
                login_check = load_engine_module("utils.login_check")
                if login_check.window_confirmed_recently(account["profile_dir"]):
                    # 按“没查清”处理，保留原来的状态
                    error_code = "network"
                    message = f"后台检测没认出登录，但最近一天打开的后台窗口里是登录着的，账号状态不变（{message}）"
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

        inconclusive = False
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
                quarantine_on_failure=apply_failure,
            )
            updated = id_res["account"]
            if not id_res.get("ok"):
                ok = False
                health_status = "auth_required"
                message = str(id_res.get("message") or "检测到账号身份异常，已暂停任务")
                # 上面那条日志写的是“登录态校验通过”，不补这一条就看不出账号为什么还要重新登录
                _safe_append_system_log(
                    request,
                    level="warning",
                    category="account_check",
                    action="check_account_identity",
                    platform=account["platform"],
                    account_id=account_id,
                    error_code="platform_risk" if id_res.get("identity_changed") else "auth_required",
                    message=message,
                )
            else:
                health_status = "ok"
        elif _is_inconclusive(error_code, message, cancelled=cancelled_flag):
            # 页面没加载出来、浏览器正被占用等，不代表登录失效，保留原来的账号状态
            inconclusive = True
            updated = account
            health_status = str(account["health_status"])
        elif not apply_failure and not is_account_mismatch_error(message):
            health_status = "auth_required"
            updated = account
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
            inconclusive=inconclusive,
            events=events,
        )
    finally:
        locks.release(lease)


@router.post("/api/v1/accounts/{account_id}/login/start", response_model=LoginSessionResponse)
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


@router.get("/api/v1/accounts/{account_id}/login/status", response_model=LoginSessionResponse)
def get_account_login_status(request: Request, account_id: str) -> LoginSessionResponse:
    mgr: LoginSessionManager = request.app.state.login_sessions
    return LoginSessionResponse(**mgr.get(account_id))


@router.post("/api/v1/accounts/{account_id}/login/focus", response_model=LoginFocusResponse)
def focus_account_login(request: Request, account_id: str) -> LoginFocusResponse:
    mgr: LoginSessionManager = request.app.state.login_sessions
    return LoginFocusResponse(**mgr.focus(account_id))


@router.post("/api/v1/accounts/{account_id}/login/complete", response_model=LoginSessionResponse)
def complete_account_login(
    request: Request,
    account_id: str,
    body: LoginActionRequest | None = None,
) -> LoginSessionResponse:
    mgr: LoginSessionManager = request.app.state.login_sessions
    sid = body.session_id if body is not None else None
    return LoginSessionResponse(**mgr.complete(account_id, session_id=sid))


@router.post("/api/v1/accounts/{account_id}/login/cancel", response_model=LoginSessionResponse)
async def cancel_account_login(
    request: Request,
    account_id: str,
    body: LoginActionRequest | None = None,
) -> LoginSessionResponse:
    mgr: LoginSessionManager = request.app.state.login_sessions
    sid = body.session_id if body is not None else None
    return LoginSessionResponse(**(await mgr.cancel(account_id, session_id=sid)))


@router.post("/api/v1/accounts/{account_id}/login", response_model=AccountActionResponse)
async def login_account(request: Request, account_id: str) -> AccountActionResponse:
    mgr: LoginSessionManager = request.app.state.login_sessions
    result = await mgr.run_sync_login(account_id, timeout_seconds=180)
    return AccountActionResponse(**result)


@router.get("/api/v1/accounts/open-browsers")
def list_open_browsers(request: Request) -> list[dict[str, Any]]:
    mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
    return mgr.list_open()


@router.post("/api/v1/accounts/open-browsers/close-all")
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


@router.post("/api/v1/accounts/{account_id}/open-browser", response_model=_OpenBrowserResponse)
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


@router.post("/api/v1/accounts/{account_id}/open-browser/focus")
async def focus_account_browser(request: Request, account_id: str) -> dict[str, Any]:
    mgr: ManualBrowserSessionManager = request.app.state.manual_browsers
    try:
        return await mgr.focus(account_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/v1/accounts/{account_id}/open-browser/refresh", response_model=_OpenBrowserResponse)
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


@router.post("/api/v1/accounts/{account_id}/open-browser/close")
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


@router.post("/api/v1/accounts/{account_id}/verify-identity")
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

