"""Pydantic request and response schemas for the Sadou HTTP API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from sadou.state_machine import ErrorCode, JobStatus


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
    custom_path: str | None = None
    install_links: dict[str, str]


class BrowserCustomPathRequest(BaseModel):
    path: str | None = Field(default=None, max_length=1024)


class GroupMemberAccountSummary(BaseModel):
    id: str
    platform: str
    display_name: str
    health_status: str
    platform_nickname: str | None = None
    platform_avatar_url: str | None = None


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
    clear_proxy: bool = False
    notes: str | None = None


class AccountResponse(BaseModel):
    id: str
    platform: str
    display_name: str
    group_id: str | None = None
    group_ids: list[str] = Field(default_factory=list)
    groups: list[AccountGroupSummary] = Field(default_factory=list)
    profile_dir: str
    profile_key: str | None = None
    health_status: str
    has_proxy: bool = False
    proxy_url_masked: str | None = None
    notes: str = ""
    last_ok_at: str | None = None
    last_checked_at: str | None = None
    created_at: str
    platform_uid: str | None = None
    platform_nickname: str | None = None
    platform_avatar_url: str | None = None
    identity_verified_at: str | None = None
    identity_source: str | None = None
    duplicate_uid_account_names: list[str] = Field(default_factory=list)
    api_configured: bool = False
    browser_configured: bool = False
    auth_mode: Literal["api", "browser", "both"] | None = None


class JobSpecRequest(BaseModel):
    account_id: str
    platform: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


ContentType = Literal["video", "image_note", "article", "audio"]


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
    tag_overflow_policy: Literal["strict", "auto_fit"] = "strict"
    composer_snapshot: dict[str, Any] = Field(default_factory=dict)
    initial_status: Literal["draft", "validating", "queued"] = "queued"
    jobs: list[JobSpecRequest] = Field(min_length=1)


class JobResponse(BaseModel):
    id: str
    batch_id: str
    account_id: str
    platform: str
    payload: dict[str, Any]
    status: JobStatus
    paused: bool = False
    attention_dismissed: bool = False
    attention_dismissed_at: str | None = None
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
    composer_snapshot: dict[str, Any] = Field(default_factory=dict)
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


class RiskFeedbackRequest(BaseModel):
    """发布之后用户发现的情况，只能从固定选项里选，没有文字输入。"""

    signal: Literal["no_views", "removed", "warned", "account_limited"]
    share: Literal["always", "once", "never"] = "never"


class CancelJobRequest(BaseModel):
    reason: str = "Cancelled by user"


class DismissAttentionRequest(BaseModel):
    reason: str = ""


class BulkDismissAttentionRequest(BaseModel):
    job_ids: list[str] | None = None
    batch_ids: list[str] | None = None
    all_attention: bool = False
    reason: str = ""


class BulkDismissAttentionResponse(BaseModel):
    dismissed_job_ids: list[str] = Field(default_factory=list)
    skipped_waiting_human: int = 0
    skipped_other: int = 0


class PauseJobRequest(BaseModel):
    reason: str = "用户暂停排期"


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
    api_key: str | None = None
    clear_api_key: bool = False
    enabled: bool = True


class AIProviderResponse(BaseModel):
    id: str
    name: str
    kind: str
    base_url: str
    model: str
    keychain_ref: str
    has_api_key: bool = False
    api_key_masked: str | None = None
    enabled: bool


class AIProviderTestRequest(BaseModel):
    provider_id: str | None = None
    base_url: str = ""
    model: str = ""
    api_key: str | None = None


class AIProviderTestResponse(BaseModel):
    ok: bool
    message: str
    latency_ms: int | None = None
    model: str = ""


class AIOptimizePublishRequest(BaseModel):
    content_type: ContentType = "video"
    scope: Literal["all", "account"] = "all"
    mode: Literal["auto", "ai", "rule"] = "auto"
    polish_common: bool = True
    provider_id: str | None = None
    title: str = ""
    short_title: str = ""
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    category: str = ""
    platforms: list[str] = Field(default_factory=list)


class AIOptimizePlatformSuggestion(BaseModel):
    title: str | None = None
    short_title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    category: str | None = None
    reason: str = ""
    changes: list[str] = Field(default_factory=list)


class AIOptimizePublishResponse(BaseModel):
    used_engine: Literal["ai", "rule"]
    provider_name: str | None = None
    model: str | None = None
    fallback_reason: str | None = None
    common: AIOptimizePlatformSuggestion | None = None
    by_platform: dict[str, AIOptimizePlatformSuggestion] = Field(default_factory=dict)


class AccountActionResponse(BaseModel):
    account_id: str
    platform: str
    ok: bool
    health_status: str
    message: str
    inconclusive: bool = False
    events: list[dict[str, Any]] = Field(default_factory=list)


class AccountsCheckRequest(BaseModel):
    account_ids: list[str] = Field(min_length=1, max_length=500)


class AccountsCheckItem(BaseModel):
    account_id: str
    ok: bool
    health_status: str
    message: str
    inconclusive: bool = False


class AccountsCheckResponse(BaseModel):
    items: list[AccountsCheckItem]


class LoginStartRequest(BaseModel):
    timeout_seconds: int = Field(default=1200, ge=30, le=1200)
    login_mode: Literal["auto", "terminal_fallback"] = "auto"


class LoginActionRequest(BaseModel):
    session_id: str | None = None


class LoginSessionResponse(BaseModel):
    session_id: str
    daemon_epoch: str = ""
    session_seq: int = 0
    version: int = 1
    account_id: str
    platform: str
    display_name: str
    status: Literal[
        "idle",
        "starting",
        "waiting_human",
        "closing",
        "verifying",
        "cancelling",
        "succeeded",
        "failed",
        "cancelled",
    ]
    message: str
    started_at: str
    updated_at: str
    expires_at: str | None = None
    timeout_seconds: int
    login_mode: Literal["standard", "clean_native", "in_app_qr", "terminal_fallback"] = "standard"
    qr_data_url: str | None = None
    qr_updated_at: str | None = None
    error_code: str | None = None
    health_status: str = "unknown"
    can_focus: bool = False
    can_complete: bool = False


class LoginFocusResponse(BaseModel):
    ok: bool
    focused: bool
    message: str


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
    system_logs: list[dict[str, Any]] = Field(default_factory=list)
    environment: dict[str, Any] = Field(default_factory=dict)


class SystemLogResponse(BaseModel):
    id: int
    ts: str
    level: str
    category: str
    action: str = ""
    platform: str | None = None
    account_id: str | None = None
    job_id: str | None = None
    error_code: str | None = None
    message: str
    detail: str = ""


class ClientErrorReportRequest(BaseModel):
    source: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=4000)
    stack: str = ""
    context: dict[str, Any] = Field(default_factory=dict)


class BatchValidateRequest(BaseModel):
    content_type: ContentType = "video"
    video_path: str = ""
    media_paths: list[str] = Field(default_factory=list)
    content_body: str = ""
    title: str = ""
    short_title: str | None = None
    category: str | None = None
    originality: str | None = None
    creation_statement: str | None = None
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    tag_overflow_policy: Literal["strict", "auto_fit"] = "strict"
    cover_map: dict[str, str] = Field(default_factory=dict)
    publish_mode: str | None = None
    save_draft: bool = False
    ai_declaration: bool = False
    channel_name: str | None = None
    paid_promotion: bool = False
    schedule_strategy: str | None = None
    scheduled_at: str | None = None
    platform_scheduled_at: dict[str, str] = Field(default_factory=dict)
    per_account_overrides: dict[str, dict[str, Any]] = Field(default_factory=dict)
    dry_run: bool = False
    check_file_exists: bool = True
    account_ids: list[str] = Field(min_length=1)


class RescheduleJobRequest(BaseModel):
    scheduled_at: str | None = None
    publish_mode: Literal["automatic", "scheduled"] = "scheduled"


class RelinkMediaRequest(BaseModel):
    video_path: str = Field(min_length=1)
    video_sha256: str = ""
    target_job_id: str | None = None


class PublishTemplateCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    content_type: ContentType = "video"
    group_ids: list[str] = Field(default_factory=list)
    account_ids: list[str] = Field(default_factory=list)
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    description_suffix: str = ""
    originality: str = ""
    creation_statement: str = ""
    default_publish_mode: str = "keep"
    default_schedule_time: str = "18:00"


class PublishTemplateUpdateRequest(BaseModel):
    name: str | None = None
    content_type: ContentType | None = None
    group_ids: list[str] | None = None
    account_ids: list[str] | None = None
    category: str | None = None
    tags: list[str] | None = None
    description_suffix: str | None = None
    originality: str | None = None
    creation_statement: str | None = None
    default_publish_mode: str | None = None
    default_schedule_time: str | None = None


class PublishTemplateResponse(BaseModel):
    id: str
    name: str
    content_type: str
    group_ids: list[str] = Field(default_factory=list)
    account_ids: list[str] = Field(default_factory=list)
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    description_suffix: str = ""
    originality: str = ""
    creation_statement: str = ""
    default_publish_mode: str = "keep"
    default_schedule_time: str = "18:00"
    created_at: str
    updated_at: str


class LocalDraftSaveRequest(BaseModel):
    id: str | None = None
    title: str = ""
    content_type: ContentType = "video"
    data: dict[str, Any] = Field(default_factory=dict)
    is_autosave: bool = False
    promote_autosave: bool = False


class LocalDraftResponse(BaseModel):
    id: str
    title: str
    content_type: str
    data: dict[str, Any] = Field(default_factory=dict)
    is_autosave: bool = False
    created_at: str
    updated_at: str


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


UpdateChannel = Literal["stable", "beta"]


class UpdateSettingsRequest(BaseModel):
    auto_check: bool | None = None
    auto_download_install: bool | None = None
    channel: UpdateChannel | None = None
    skipped_version: str | None = None


class TelemetrySettingsUpdateRequest(BaseModel):
    check_platform_status: bool | None = None
    share_anonymous_telemetry: bool | None = None
    endpoint_url: str | None = None


class TelemetryJobReportRequest(BaseModel):
    job_id: str = Field(min_length=1)
    enable_telemetry: bool = True


class UpdateCheckRequest(BaseModel):
    channel: UpdateChannel | None = None


class UpdateDownloadRequest(BaseModel):
    wait: bool = False


class MarkDraftPublishedRequest(BaseModel):
    work_url: str | None = None
    work_id: str | None = None
    note: str = ""


class AccountIdentityVerifyRequest(BaseModel):
    platform_nickname: str | None = None
    platform_uid: str | None = None
    platform_avatar_url: str | None = None
    source: str | None = None


class ExtractCoversRequest(BaseModel):
    video_path: str = Field(min_length=1)
    at: float = Field(default=0.5, ge=0.0, le=36000.0)
    ratios: list[str] = Field(default_factory=lambda: ["16:9", "4:3", "3:4"])


class LocalDraftVersionResponse(BaseModel):
    id: str
    draft_id: str
    title: str
    content_type: str
    data: dict[str, Any] = Field(default_factory=dict)
    reason: str = "save"
    summary: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class JobEvidenceUpdateRequest(BaseModel):
    verification_status: Literal["confirmed", "under_review", "scheduled", "unconfirmed"] | None = None
    note: str = ""
    evidence_path: str | None = None
    evidence_label: str = ""


class UpdateInstallRequest(BaseModel):
    defer_if_busy: bool = False


class XCredentialsStatusResponse(BaseModel):
    account_id: str
    configured: bool = False
    has_oauth2_access_token: bool = False
    has_oauth2_refresh_token: bool = False
    oauth2_client_id_masked: str | None = None
    has_oauth2_client_secret: bool = False
    callback_uri: str = "http://127.0.0.1:8787/callback"
    username: str | None = None
    user_id: str | None = None
    updated_at: str | None = None
    verified: bool | None = None
    verify_message: str | None = None
    health_status: str | None = None


class XCredentialsUpdateRequest(BaseModel):
    oauth2_client_id: str | None = None
    oauth2_client_secret: str | None = None
    oauth2_access_token: str | None = None
    oauth2_refresh_token: str | None = None
    verify_now: bool = True


class XOAuth2AuthorizeRequest(BaseModel):
    oauth2_client_id: str | None = None
    oauth2_client_secret: str | None = None
    port: int = Field(default=8787, ge=1024, le=65535)
    timeout_seconds: int = Field(default=300, ge=30, le=900)


class YouTubeCredentialsStatusResponse(BaseModel):
    account_id: str
    configured: bool = False
    browser_configured: bool = False
    has_access_token: bool = False
    has_refresh_token: bool = False
    client_id_masked: str | None = None
    has_client_secret: bool = False
    callback_uri: str = "http://127.0.0.1:8788/callback"
    channel_id: str | None = None
    channel_title: str | None = None
    custom_url: str | None = None
    avatar_url: str | None = None
    updated_at: str | None = None
    verified: bool | None = None
    verify_message: str | None = None
    health_status: str | None = None


class YouTubeCredentialsUpdateRequest(BaseModel):
    client_id: str | None = None
    client_secret: str | None = None
    client_secret_json: str | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    verify_now: bool = True


class YouTubeOAuth2AuthorizeRequest(BaseModel):
    client_id: str | None = None
    client_secret: str | None = None
    client_secret_json: str | None = None
    port: int = Field(default=8788, ge=1024, le=65535)
    timeout_seconds: int = Field(default=300, ge=30, le=900)


class ThreadsCredentialsStatusResponse(BaseModel):
    account_id: str
    configured: bool = False
    browser_configured: bool = False
    has_access_token: bool = False
    app_id_masked: str | None = None
    has_app_secret: bool = False
    media_base_url: str | None = None
    user_id: str | None = None
    username: str | None = None
    name: str | None = None
    avatar_url: str | None = None
    expires_at: str | None = None
    updated_at: str | None = None
    verified: bool | None = None
    verify_message: str | None = None
    health_status: str | None = None


class ThreadsCredentialsUpdateRequest(BaseModel):
    app_id: str | None = None
    app_secret: str | None = None
    access_token: str | None = None
    media_base_url: str | None = None
    clear_media_base_url: bool = False
    verify_now: bool = True


class ThreadsOAuthExchangeRequest(BaseModel):
    app_id: str | None = None
    app_secret: str | None = None
    code: str = Field(min_length=1)
    redirect_uri: str = Field(min_length=1)
    media_base_url: str | None = None


class PickFilesRequest(BaseModel):
    multiple: bool = True
    directory: bool = False
    title: str = "选择本地文件"
    extensions: list[str] = Field(default_factory=list)


class BatchCleanupRequest(BaseModel):
    scope: Literal["dry_run", "older_than_days", "finished"] = "finished"
    older_than_days: int | None = Field(default=None, ge=0, le=3650)
    include_unknown: bool = False


class OpenStorageDirRequest(BaseModel):
    target: Literal["home", "logs", "profiles"] = "home"


class OpenUrlRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=4096)


class AppKvPutRequest(BaseModel):
    value: Any
    schema_version: int = Field(default=1, ge=1, le=1000)


class AppKvResponse(BaseModel):
    key: str
    value: Any
    schema_version: int = 1
    updated_at: str


