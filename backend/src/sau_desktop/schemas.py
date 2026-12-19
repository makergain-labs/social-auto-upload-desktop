"""Pydantic request and response schemas for the SAU Desktop HTTP API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from sau_desktop.state_machine import ErrorCode, JobStatus


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str
    db_journal_mode: str
    recovery_summary: dict[str, int]
    browser_detected: bool


class BrowserInfoResponse(BaseModel):
    kind: str
    name: str
    executable_path: str
    version: str | None = None


class BrowserListResponse(BaseModel):
    browsers: list[BrowserInfoResponse]
    preferred: BrowserInfoResponse | None = None
    install_links: dict[str, str]


class AccountGroupCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    default_tags: list[str] = Field(default_factory=list)
    default_ai_declaration: bool = False


class AccountGroupResponse(BaseModel):
    id: str
    name: str
    default_tags: list[str]
    default_ai_declaration: bool
    created_at: str


class AccountCreateRequest(BaseModel):
    platform: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=120)
    group_id: str | None = None
    account_id: str | None = None


class AccountResponse(BaseModel):
    id: str
    platform: str
    display_name: str
    group_id: str | None = None
    profile_dir: str
    health_status: str
    last_ok_at: str | None = None
    last_checked_at: str | None = None
    created_at: str


class JobSpecRequest(BaseModel):
    account_id: str
    platform: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class BatchCreateRequest(BaseModel):
    title_hint: str = ""
    video_path: str = Field(min_length=1)
    video_sha256: str = Field(min_length=1)
    cover_map: dict[str, str] = Field(default_factory=dict)
    scheduled_at: str | None = None
    ai_declaration: bool = False
    dry_run: bool = False
    initial_status: Literal["draft", "validating", "queued"] = "queued"
    jobs: list[JobSpecRequest] = Field(min_length=1)


class JobResponse(BaseModel):
    id: str
    batch_id: str
    account_id: str
    platform: str
    payload: dict[str, Any]
    status: JobStatus
    idempotency_key: str
    work_id: str | None = None
    work_url: str | None = None
    error_code: ErrorCode | None = None
    error_detail: str | None = None
    clicked_publish: bool
    lease_until: str | None = None
    created_at: str
    updated_at: str


class BatchResponse(BaseModel):
    id: str
    title_hint: str
    video_path: str
    video_sha256: str
    cover_map: dict[str, str]
    scheduled_at: str | None = None
    ai_declaration: bool
    created_at: str
    jobs: list[JobResponse]


class JobLogResponse(BaseModel):
    id: int
    job_id: str
    ts: str
    level: str
    message: str


class ResolveUnknownRequest(BaseModel):
    resolution: Literal["success", "failed"]
    work_id: str | None = None
    work_url: str | None = None
    error_code: ErrorCode | None = None
    error_detail: str | None = None
    note: str = ""


class CancelJobRequest(BaseModel):
    reason: str = "Cancelled by user"


class SkippedJobResponse(BaseModel):
    job_id: str
    status: str
    reason: str


class RetryFailedBatchResponse(BaseModel):
    batch_id: str
    retried_job_ids: list[str]
    skipped: list[SkippedJobResponse]


class AIProviderUpsertRequest(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    kind: str = Field(min_length=1, max_length=64)
    base_url: str = ""
    model: str = ""
    keychain_ref: str = ""
    enabled: bool = True


class AIProviderResponse(BaseModel):
    id: str
    name: str
    kind: str
    base_url: str
    model: str
    keychain_ref: str
    enabled: bool


class AccountActionResponse(BaseModel):
    account_id: str
    platform: str
    ok: bool
    health_status: str
    message: str
    events: list[dict[str, Any]] = Field(default_factory=list)


class DiagnosticBundleResponse(BaseModel):
    adapter_version: str
    exported_at: str
    job: dict[str, Any]
    logs: list[dict[str, Any]]
