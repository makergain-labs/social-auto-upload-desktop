"""FastAPI router: publishing."""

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
    RiskFeedbackRequest,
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

@router.post("/api/v1/batches/validate")
def validate_batch(request: Request, body: BatchValidateRequest) -> dict[str, Any]:
    svc = _get_service(request)
    return svc.validate_batch_preflight(
        content_type=body.content_type,
        video_path=body.video_path,
        media_paths=body.media_paths,
        content_body=body.content_body,
        title=body.title,
        short_title=body.short_title,
        description=body.description,
        tags=body.tags,
        tag_overflow_policy=body.tag_overflow_policy,
        cover_map=body.cover_map,
        publish_mode=body.publish_mode,
        save_draft=body.save_draft,
        ai_declaration=body.ai_declaration,
        channel_name=body.channel_name,
        paid_promotion=body.paid_promotion,
        schedule_strategy=body.schedule_strategy,
        scheduled_at=body.scheduled_at,
        platform_scheduled_at=body.platform_scheduled_at,
        per_account_overrides=body.per_account_overrides,
        dry_run=body.dry_run,
        check_file_exists=body.check_file_exists,
        account_ids=body.account_ids,
    )


@router.post("/api/v1/batches", response_model=BatchResponse, status_code=201)
def create_batch(request: Request, body: BatchCreateRequest) -> BatchResponse:
    svc = _get_service(request)
    jobs_spec: list[dict[str, Any]] = []
    for j in body.jobs:
        spec = j.model_dump()
        if body.dry_run:
            spec["payload"] = {**(spec.get("payload") or {}), "dry_run": True}
        jobs_spec.append(spec)
    batch = svc.create_batch_with_jobs(
        title_hint=body.title_hint,
        content_type=body.content_type,
        video_path=body.video_path,
        video_sha256=body.video_sha256,
        media_paths=body.media_paths,
        content_body=body.content_body,
        article_theme=body.article_theme,
        group_ids=body.group_ids,
        cover_map=body.cover_map,
        scheduled_at=body.scheduled_at,
        ai_declaration=body.ai_declaration,
        tag_overflow_policy=body.tag_overflow_policy,
        composer_snapshot=body.composer_snapshot,
        initial_status=JobStatus(body.initial_status),
        jobs_spec=jobs_spec,
    )
    request.app.state.event_bus.publish("batch_created", batch)
    request.app.state.scheduler.notify()
    return BatchResponse(**batch)


@router.get("/api/v1/batches", response_model=list[BatchResponse])
def list_batches(request: Request) -> list[BatchResponse]:
    svc = _get_service(request)
    return [BatchResponse(**b) for b in svc.list_batches()]


@router.post("/api/v1/batches/cleanup")
def cleanup_batches(request: Request, body: BatchCleanupRequest) -> dict[str, Any]:
    svc = _get_service(request)
    result = svc.cleanup_batches(
        scope=body.scope,
        older_than_days=body.older_than_days,
        include_unknown=body.include_unknown,
        failures_dir=request.app.state.settings.failures_dir,
    )
    request.app.state.event_bus.publish("batches_cleaned", result)
    return result


@router.delete("/api/v1/batches/{batch_id}")
def delete_batch(request: Request, batch_id: str) -> dict[str, Any]:
    svc = _get_service(request)
    result = svc.delete_batch(
        batch_id,
        failures_dir=request.app.state.settings.failures_dir,
    )
    request.app.state.event_bus.publish("batch_deleted", result)
    return result


@router.get("/api/v1/batches/{batch_id}", response_model=BatchResponse)
def get_batch(request: Request, batch_id: str) -> BatchResponse:
    svc = _get_service(request)
    return BatchResponse(**svc.get_batch(batch_id))


@router.get("/api/v1/jobs", response_model=list[JobResponse])
def list_jobs(
    request: Request,
    batch_id: str | None = Query(default=None),
    status: JobStatus | None = Query(default=None),
) -> list[JobResponse]:
    svc = _get_service(request)
    return [JobResponse(**j) for j in svc.list_jobs(batch_id=batch_id, status=status)]


@router.get("/api/v1/jobs/{job_id}/failure-snapshots")
def get_job_failure_snapshots(request: Request, job_id: str) -> dict[str, Any]:
    from sadou.failure_snapshots import list_job_failure_snapshots

    svc = _get_service(request)
    svc.get_job(job_id)
    snapshots = list_job_failure_snapshots(
        request.app.state.settings.failures_dir,
        job_id,
    )
    return {"job_id": job_id, "snapshots": snapshots}


@router.get("/api/v1/jobs/{job_id}/failure-snapshots/{filename}")
def get_job_failure_snapshot_image(
    request: Request,
    job_id: str,
    filename: str,
) -> FileResponse:
    from sadou.failure_snapshots import resolve_job_failure_screenshot

    svc = _get_service(request)
    svc.get_job(job_id)
    image_path = resolve_job_failure_screenshot(
        request.app.state.settings.failures_dir,
        job_id,
        filename,
    )
    if image_path is None:
        raise HTTPException(status_code=404, detail="未找到该任务的脱敏失败截图")
    return FileResponse(
        path=image_path,
        media_type="image/png",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/api/v1/jobs/dismiss-attention", response_model=BulkDismissAttentionResponse)
def bulk_dismiss_job_attention(
    request: Request,
    body: BulkDismissAttentionRequest,
) -> BulkDismissAttentionResponse:
    svc = _get_service(request)
    result = svc.bulk_dismiss_job_attention(
        job_ids=body.job_ids,
        batch_ids=body.batch_ids,
        all_attention=body.all_attention,
        reason=body.reason,
    )
    request.app.state.event_bus.publish("attention_dismissed", result)
    return BulkDismissAttentionResponse(**result)


@router.get("/api/v1/jobs/{job_id}", response_model=JobResponse)
def get_job(request: Request, job_id: str) -> JobResponse:
    svc = _get_service(request)
    return JobResponse(**svc.get_job(job_id))


@router.get("/api/v1/jobs/{job_id}/logs", response_model=list[JobLogResponse])
def get_job_logs(request: Request, job_id: str) -> list[JobLogResponse]:
    svc = _get_service(request)
    return [JobLogResponse(**entry) for entry in svc.get_job_logs(job_id)]


@router.post("/api/v1/jobs/{job_id}/diagnostic-bundle", response_model=DiagnosticBundleResponse)
def export_diagnostic_bundle(request: Request, job_id: str) -> DiagnosticBundleResponse:
    svc = _get_service(request)
    return DiagnosticBundleResponse(**svc.build_diagnostic_bundle(job_id))


@router.post("/api/v1/jobs/{job_id}/retry", response_model=JobResponse)
def retry_job(
    request: Request,
    job_id: str,
    body: _RetryJobRequest | None = None,
) -> JobResponse:
    svc = _get_service(request)
    updated = svc.retry_job(
        job_id,
        switch_to_immediate=bool(body is not None and body.switch_to_immediate),
    )
    request.app.state.event_bus.publish("job_updated", updated)
    request.app.state.scheduler.notify()
    return JobResponse(**updated)


@router.post("/api/v1/batches/{batch_id}/retry-failed", response_model=RetryFailedBatchResponse)
def retry_failed_in_batch(request: Request, batch_id: str) -> RetryFailedBatchResponse:
    svc = _get_service(request)
    result = svc.retry_failed_in_batch(batch_id)
    request.app.state.event_bus.publish("batch_retried", result)
    request.app.state.scheduler.notify()
    return RetryFailedBatchResponse(**result)


@router.post("/api/v1/jobs/{job_id}/resolve-unknown", response_model=JobResponse)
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
    request.app.state.event_bus.publish("job_updated", resolved)
    return JobResponse(**resolved)


@router.post("/api/v1/jobs/{job_id}/cancel", response_model=JobResponse)
def cancel_job(
    request: Request,
    job_id: str,
    body: CancelJobRequest | None = None,
) -> JobResponse:
    svc = _get_service(request)
    reason = body.reason if body is not None else "Cancelled by user"
    cancelled = svc.cancel_job(job_id, reason=reason)
    request.app.state.scheduler.cancel_active(job_id)
    request.app.state.event_bus.publish("job_updated", cancelled)
    return JobResponse(**cancelled)


@router.get("/api/v1/blocked-posts")
def list_blocked_posts(request: Request) -> list[dict[str, Any]]:
    """在等账号后台窗口关掉的投稿。"""
    return request.app.state.scheduler.blocked_posts()


@router.post("/api/v1/jobs/waiting/focus-next")
def focus_next_waiting(request: Request) -> dict[str, Any]:
    """开始检查：把最先填好的窗口放到最前面。"""
    scheduler = request.app.state.scheduler
    job_id = scheduler.focus_next_waiting()
    return {"ok": job_id is not None, "job_id": job_id, "waiting": scheduler.waiting_job_ids()}


@router.post("/api/v1/jobs/{job_id}/focus-window")
def focus_job_window(request: Request, job_id: str) -> dict[str, Any]:
    _get_service(request).get_job(job_id)
    if not request.app.state.scheduler.focus_window(job_id):
        raise HTTPException(status_code=409, detail="这条投稿的窗口已经关闭")
    return {"ok": True, "job_id": job_id}


@router.post("/api/v1/jobs/{job_id}/confirm-publish")
def confirm_job_publish(request: Request, job_id: str) -> dict[str, Any]:
    """官方接口的平台没有网页窗口，由用户在撒豆里点“确认发布”。"""
    _get_service(request).get_job(job_id)
    if not request.app.state.scheduler.confirm_publish(job_id):
        raise HTTPException(status_code=409, detail="这条投稿现在不需要确认")
    return {"ok": True, "job_id": job_id}


@router.post("/api/v1/jobs/{job_id}/risk-feedback", response_model=JobResponse)
def report_job_risk_feedback(request: Request, job_id: str, body: RiskFeedbackRequest) -> JobResponse:
    svc = _get_service(request)
    job = svc.get_job(job_id)
    payload = job.get("payload") or {}
    if payload.get("dry_run"):
        raise ValueError("模拟演练没有真的发布，不需要反馈")
    if job["status"] != JobStatus.SUCCESS.value:
        raise ValueError("只有已经发布的投稿才能反馈发布后的情况")
    updated = svc.record_risk_feedback(job_id, body.signal)
    telemetry: TelemetryManager = request.app.state.telemetry
    if body.share == "always":
        svc.update_telemetry_settings(share_anonymous_telemetry=True)
        request.app.state.event_bus.publish("telemetry_settings_updated", telemetry.get_state())
    if body.share != "never":
        telemetry.report_risk_signal(
            platform=job["platform"],
            content_type=str(svc.get_batch(job["batch_id"]).get("content_type") or "video"),
            publish_mode=resolve_commit_mode(job["platform"], payload),
            risk_signal=body.signal,
            once=body.share == "once",
        )
    request.app.state.event_bus.publish("job_updated", updated)
    return JobResponse(**updated)


@router.post("/api/v1/jobs/{job_id}/dismiss-attention", response_model=JobResponse)
def dismiss_job_attention(
    request: Request,
    job_id: str,
    body: DismissAttentionRequest | None = None,
) -> JobResponse:
    svc = _get_service(request)
    reason = body.reason if body is not None else ""
    updated = svc.dismiss_job_attention(job_id, reason=reason)
    request.app.state.event_bus.publish("job_updated", updated)
    return JobResponse(**updated)


@router.post("/api/v1/jobs/{job_id}/restore-attention", response_model=JobResponse)
def restore_job_attention(request: Request, job_id: str) -> JobResponse:
    svc = _get_service(request)
    updated = svc.restore_job_attention(job_id)
    request.app.state.event_bus.publish("job_updated", updated)
    return JobResponse(**updated)


@router.post("/api/v1/jobs/{job_id}/pause", response_model=JobResponse)
def pause_job(
    request: Request,
    job_id: str,
    body: PauseJobRequest | None = None,
) -> JobResponse:
    svc = _get_service(request)
    reason = body.reason if body is not None else "用户暂停排期"
    paused = svc.pause_job(job_id, reason=reason)
    request.app.state.event_bus.publish("job_updated", paused)
    return JobResponse(**paused)


@router.post("/api/v1/jobs/{job_id}/resume", response_model=JobResponse)
def resume_job(request: Request, job_id: str) -> JobResponse:
    svc = _get_service(request)
    resumed = svc.resume_job(job_id)
    request.app.state.event_bus.publish("job_updated", resumed)
    request.app.state.scheduler.notify()
    return JobResponse(**resumed)


@router.post("/api/v1/jobs/{job_id}/verify", response_model=JobActionResponse)
async def verify_job_work(request: Request, job_id: str) -> JobActionResponse:
    ok, message, work_url, events, job, _saw_commit = await _run_job_lifecycle_action(
        request, job_id, "verify_work"
    )
    updated = _get_service(request).apply_verify_result(
        job_id, ok=ok, work_url=work_url, message=message
    )
    request.app.state.event_bus.publish("job_updated", updated)
    return JobActionResponse(
        job_id=job_id,
        platform=job["platform"],
        ok=ok,
        status=updated["status"],
        message=message or ("线上核验通过" if ok else "未能确认线上作品状态"),
        work_url=updated.get("work_url"),
        events=events,
    )


@router.post("/api/v1/jobs/{job_id}/publish-draft", response_model=JobActionResponse)
async def publish_job_draft(request: Request, job_id: str) -> JobActionResponse:
    svc = _get_service(request)
    # Atomically claim the draft publish BEFORE invoking the adapter so concurrent calls & crashes stay safe.
    claimed = svc.claim_draft_publish(job_id)
    attempt_id = (claimed.get("payload") or {}).get("draft_publish_attempt_id")
    request.app.state.event_bus.publish("job_updated", claimed)

    saw_commit_local = False

    def _persist_commit(msg: str) -> None:
        nonlocal saw_commit_local
        saw_commit_local = True
        updated_cp = svc.mark_draft_publish_commit_point(
            job_id,
            msg,
            attempt_id=attempt_id,
        )
        request.app.state.event_bus.publish("job_updated", updated_cp)

    try:
        ok, message, work_url, events, job, saw_commit_point = await _run_job_lifecycle_action(
            request,
            job_id,
            "publish_draft",
            on_commit_point=_persist_commit,
        )
    except BaseException as exc:
        err_msg = str(exc) or type(exc).__name__
        settled = svc.apply_publish_draft_result(
            job_id,
            ok=False,
            message=f"执行异常中断：{err_msg}",
            saw_commit_point=saw_commit_local,
            attempt_id=attempt_id,
        )
        request.app.state.event_bus.publish("job_updated", settled)
        raise

    svc.append_job_log(
        job_id,
        "info" if ok else "warning",
        f"草稿发布：{message or ('完成' if ok else '未完成')}",
    )
    updated = svc.apply_publish_draft_result(
        job_id,
        ok=ok,
        work_url=work_url,
        message=message,
        saw_commit_point=saw_commit_point or saw_commit_local,
        attempt_id=attempt_id,
    )
    request.app.state.event_bus.publish("job_updated", updated)
    return JobActionResponse(
        job_id=job_id,
        platform=job["platform"],
        ok=ok,
        status=updated["status"],
        message=message or ("草稿已发布" if ok else "草稿发布未完成"),
        work_url=updated.get("work_url"),
        events=events,
    )


@router.post("/api/v1/jobs/{job_id}/mark-draft-published", response_model=JobResponse)
def mark_job_draft_published(
    request: Request,
    job_id: str,
    body: MarkDraftPublishedRequest | None = None,
) -> JobResponse:
    svc = _get_service(request)
    updated = svc.mark_draft_published_manual(
        job_id,
        work_url=body.work_url if body is not None else None,
        work_id=body.work_id if body is not None else None,
        note=body.note if body is not None else "",
    )
    request.app.state.event_bus.publish("job_updated", updated)
    return JobResponse(**updated)


@router.post("/api/v1/jobs/{job_id}/delete-work", response_model=JobActionResponse)
async def delete_job_work(
    request: Request,
    job_id: str,
    body: DeleteWorkRequest | None = None,
) -> JobActionResponse:
    permanent = bool(body.permanent) if body is not None else False
    ok, message, work_url, events, job, _saw_commit = await _run_job_lifecycle_action(
        request, job_id, "delete_work", permanent=permanent
    )
    updated = _get_service(request).record_work_deleted(
        job_id,
        message=message or ("操作成功" if ok else "操作失败"),
        permanent=permanent,
    )
    request.app.state.event_bus.publish("job_updated", updated)
    return JobActionResponse(
        job_id=job_id,
        platform=job["platform"],
        ok=ok,
        status=updated["status"],
        message=message or ("已执行删除操作" if ok else "删除操作失败"),
        work_url=work_url,
        events=events,
    )


@router.post("/api/v1/jobs/{job_id}/reschedule", response_model=JobResponse)
def reschedule_job(
    request: Request, job_id: str, body: RescheduleJobRequest
) -> JobResponse:
    svc = _get_service(request)
    updated = svc.reschedule_job(
        job_id,
        scheduled_at=body.scheduled_at,
        publish_mode=body.publish_mode,
    )
    request.app.state.event_bus.publish("job_updated", updated)
    request.app.state.scheduler.notify()
    return JobResponse(**updated)


@router.post("/api/v1/batches/{batch_id}/relink-media", response_model=BatchResponse)
def relink_batch_media(
    request: Request, batch_id: str, body: RelinkMediaRequest
) -> BatchResponse:
    svc = _get_service(request)
    updated = svc.relink_batch_media(
        batch_id,
        video_path=body.video_path,
        video_sha256=body.video_sha256,
        target_job_id=body.target_job_id,
    )
    request.app.state.event_bus.publish("batch_updated", updated)
    return BatchResponse(**updated)


@router.post("/api/v1/batch/parse-spreadsheet")
async def parse_spreadsheet(request: Request) -> dict[str, Any]:
    raw_name = unquote(request.headers.get("x-file-name", "") or "plan.csv")
    max_bytes = 20 * 1024 * 1024
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise ValueError("表格文件过大（上限 20 MB）")
        chunks.append(chunk)
    content = b"".join(chunks)
    if not content:
        raise ValueError("上传的表格文件为空")
    return parse_spreadsheet_bytes(raw_name, content)


@router.get("/api/v1/jobs/{job_id}/evidence")
def list_job_evidence(request: Request, job_id: str) -> list[dict[str, Any]]:
    svc = _get_service(request)
    return svc.list_job_evidence(job_id, request.app.state.settings)


@router.post("/api/v1/jobs/{job_id}/evidence", response_model=JobResponse)
async def attach_job_evidence(
    request: Request,
    job_id: str,
    verification_status: str | None = Query(default=None),
    note: str = Query(default=""),
) -> JobResponse:
    svc = _get_service(request)
    svc.get_job(job_id)  # Ensure job exists before writing any file.
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        raw_json = await request.json()
        body = JobEvidenceUpdateRequest(**(raw_json if isinstance(raw_json, dict) else {}))
        updated = svc.attach_job_evidence(
            job_id,
            verification_status=body.verification_status,
            note=body.note,
            evidence_path=body.evidence_path,
            evidence_label=body.evidence_label,
        )
    else:
        raw_name = unquote(request.headers.get("x-file-name", "") or "evidence.png")
        safe_name = _sanitize_media_name(raw_name)
        ev_path: str | None = None
        raw_bytes = await request.body()
        if raw_bytes:
            if len(raw_bytes) > 15 * 1024 * 1024:
                raise ValueError("回执截图过大（上限 15 MB）")
            ev_dir = ensure_secure_dir(
                request.app.state.settings.home_dir / "evidence" / job_id,
                mode=0o700,
            )
            digest = hashlib.sha256(raw_bytes).hexdigest()[:10]
            dest = ev_dir / f"{digest}_{safe_name}"
            dest.write_bytes(raw_bytes)
            if os.name != "nt":
                os.chmod(dest, 0o600)
            ev_path = str(dest.resolve())
        clean_status = verification_status.strip() if verification_status and verification_status.strip() else None
        updated = svc.attach_job_evidence(
            job_id,
            verification_status=clean_status,
            note=note,
            evidence_path=ev_path,
            evidence_label=safe_name if ev_path else "",
        )
    request.app.state.event_bus.publish("job_updated", updated)
    return JobResponse(**updated)

