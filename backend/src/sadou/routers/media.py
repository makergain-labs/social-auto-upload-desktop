"""FastAPI router: media."""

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

@router.get("/api/v1/media/thumbnail")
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


@router.get("/api/v1/media/file")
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


@router.post("/api/v1/media/exists")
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


@router.post("/api/v1/media/expand-paths")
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


@router.post("/api/v1/media/inspect")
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


@router.post("/api/v1/media/intake")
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


@router.post("/api/v1/media/extract-covers")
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

