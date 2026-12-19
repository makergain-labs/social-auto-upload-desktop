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


class GroupMemberAccountSummary(BaseModel):
    id: str
    platform: str
    display_name: str
    health_status: str


class AccountGroupSummary(BaseModel):
    id: str
    name: str


class AccountGroupCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    default_tags: list[str] = Field(default_factory=list)
    default_ai_declaration: bool = False
    excluded_platforms: list[str] = Field(default_factory=lambda: ["xiaohongshu"])
    account_ids: list[str] | None = None


class AccountGroupUpdateRequest(BaseModel):
    name: str | None = None
    default_tags: list[str] | None = None
    default_ai_declaration: bool | None = None
    excluded_platforms: list[str] | None = None


class AccountGroupResponse(BaseModel):
    id: str
    name: str
    default_tags: list[str]
    default_ai_declaration: bool
    excluded_platforms: list[str] = Field(default_factory=list)
    account_ids: list[str] = Field(default_factory=list)
    accounts: list[GroupMemberAccountSummary] = Field(default_factory=list)
    created_at: str


class GroupMembersReplaceRequest(BaseModel):
    account_ids: list[str] = Field(default_factory=list)


class GroupMemberAddRequest(BaseModel):
    account_id: str = Field(min_length=1)


class AccountGroupsReplaceRequest(BaseModel):
    group_ids: list[str] = Field(default_factory=list)


class AccountCreateRequest(BaseModel):
    platform: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=120)
    group_id: str | None = None
    group_ids: list[str] | None = None
    account_id: str | None = None
    proxy_url: str | None = None
    notes: str = ""


class AccountUpdateRequest(BaseModel):
    display_name: str | None = None
    group_id: str | None = None
    group_ids: list[str] | None = None
    proxy_url: str | None = None
    notes: str | None = None


class AccountResponse(BaseModel):
    id: str
    platform: str
    display_name: str
    group_id: str | None = None
    group_ids: list[str] = Field(default_factory=list)
    groups: list[AccountGroupSummary] = Field(default_factory=list)
    profile_dir: str
    health_status: str
    has_proxy: bool = False
    proxy_url_masked: str | None = None
    notes: str = ""
    last_ok_at: str | None = None
    last_checked_at: str | None = None
    created_at: str


class JobSpecRequest(BaseModel):
    account_id: str
    platform: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


ContentType = Literal["video", "image_note", "article"]


class BatchCreateRequest(BaseModel):
    title_hint: str = ""
    content_type: ContentType = "video"
    video_path: str = ""
    video_sha256: str = ""
    media_paths: list[str] = Field(default_factory=list)
    content_body: str = ""
    article_theme: str = "modern"
    group_ids: list[str] = Field(default_factory=list)
    cover_map: dict[str, str] = Field(default_factory=dict)
    scheduled_at: str | None = None
    ai_declaration: bool = False
    dry_run: bool = False
    allow_high_risk_auto_publish: bool = False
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
    content_type: str = "video"
    video_path: str
    video_sha256: str
    media_paths: list[str] = Field(default_factory=list)
    content_body: str = ""
    article_theme: str = "modern"
    group_ids: list[str] = Field(default_factory=list)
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


class JobActionResponse(BaseModel):
    job_id: str
    platform: str
    ok: bool
    status: str
    message: str
    work_url: str | None = None
    events: list[dict[str, Any]] = Field(default_factory=list)


class DeleteWorkRequest(BaseModel):
    permanent: bool = False


class DiagnosticBundleResponse(BaseModel):
    adapter_version: str
    exported_at: str
    job: dict[str, Any]
    logs: list[dict[str, Any]]


class BatchValidateRequest(BaseModel):
    content_type: ContentType = "video"
    media_paths: list[str] = Field(default_factory=list)
    content_body: str = ""
    title: str = ""
    short_title: str | None = None
    category: str | None = None
    originality: str | None = None
    creation_statement: str | None = None
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    cover_map: dict[str, str] = Field(default_factory=dict)
    scheduled_at: str | None = None
    platform_scheduled_at: dict[str, str] = Field(default_factory=dict)
    dry_run: bool = False
    allow_high_risk_auto_publish: bool = False
    account_ids: list[str] = Field(min_length=1)


class WebhookTargetModel(BaseModel):
    id: str = ""
    name: str = ""
    url: str = Field(min_length=1)
    kind: str = "auto"
    enabled: bool = True


class NotificationSettingsRequest(BaseModel):
    desktop_enabled: bool = True
    webhook_url: str = ""
    webhook_kind: str = "generic"
    webhooks: list[WebhookTargetModel] | None = None
    notify_on_complete: bool = True
    notify_on_waiting_human: bool = True
    notify_on_unknown: bool = True


class NotificationSettingsResponse(BaseModel):
    desktop_enabled: bool = True
    webhook_url: str = ""
    webhook_kind: str = "generic"
    webhooks: list[WebhookTargetModel] = Field(default_factory=list)
    notify_on_complete: bool = True
    notify_on_waiting_human: bool = True
    notify_on_unknown: bool = True
    updated_at: str = ""


class NotificationTestRequest(BaseModel):
    webhook_id: str | None = None


class LogPruneRequest(BaseModel):
    retention_days: int = Field(default=7, ge=1, le=365)
