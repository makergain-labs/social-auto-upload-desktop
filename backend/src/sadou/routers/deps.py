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
        Path(__file__).resolve().parents[4] / "engine-manifest.json",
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


def _ensure_vendored_sau_on_path() -> None:
    from sadou.upstream_bridge import VENDORED_SAU_DIR

    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))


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
        preferred = detect_preferred_browser(home_dir=request.app.state.settings.home_dir)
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

