/** Domain types, platform catalog, and pure helpers for Sadou desktop API. */

import type {
  OpenApiAccountMoveExportResponse,
  OpenApiAccountMoveImportResponse,
  OpenApiLoginImportApplyResponse,
  OpenApiLoginImportItem,
  OpenApiLoginImportState,
} from "./generated";

export type AccountMoveExportResult = OpenApiAccountMoveExportResponse;
export type AccountMoveImportResult = OpenApiAccountMoveImportResponse;
export type LoginImportApplyResult = OpenApiLoginImportApplyResponse;
export type LoginImportItem = OpenApiLoginImportItem;
export type LoginImportState = OpenApiLoginImportState;

export interface DaemonConnection {
  host: string;
  port: number;
  token: string;
}

export interface HealthInfo {
  status: string;
  version: string;
  db_journal_mode: string;
  recovery_summary: Record<string, number>;
  browser_detected: boolean;
}

export interface BrowserInfo {
  kind: string;
  name: string;
  executable_path: string;
  version?: string | null;
}

export interface BrowserListResponse {
  browsers: BrowserInfo[];
  preferred: BrowserInfo | null;
  custom_path?: string | null;
  install_links: Record<string, string>;
}

export interface GroupMemberSummary {
  id: string;
  platform: string;
  display_name: string;
  health_status: string;
  platform_nickname?: string | null;
  platform_avatar_url?: string | null;
}

export interface AccountGroupSummary {
  id: string;
  name: string;
}

export interface AccountGroup {
  id: string;
  name: string;
  default_tags: string[];
  default_ai_declaration: boolean;
  excluded_platforms: string[];
  account_ids: string[];
  accounts: GroupMemberSummary[];
  created_at: string;
}

export interface Account {
  id: string;
  platform: string;
  display_name: string;
  group_id: string | null;
  group_ids: string[];
  groups: AccountGroupSummary[];
  profile_dir: string;
  health_status: string;
  has_proxy: boolean;
  proxy_url_masked: string | null;
  notes: string;
  last_ok_at: string | null;
  last_checked_at: string | null;
  created_at: string;
  platform_uid?: string | null;
  platform_nickname?: string | null;
  platform_avatar_url?: string | null;
  identity_verified_at?: string | null;
  identity_source?: string | null;
  duplicate_uid_account_names?: string[];
  api_configured?: boolean;
  browser_configured?: boolean;
  auth_mode?: "api" | "browser" | "both" | null;
}

export interface LocalDraftVersion {
  id: string;
  draft_id: string;
  title: string;
  content_type: ContentType;
  data: Record<string, unknown>;
  reason: string;
  summary: {
    account_count?: number;
    media_count?: number;
    char_count?: number;
  };
  created_at: string;
}

export interface ParsedSpreadsheetResponse {
  filename: string;
  headers: string[];
  rows: string[][];
  row_count: number;
  csv_text: string;
}

export interface ExtractedCoversResponse {
  video_path: string;
  at: number;
  covers: Record<string, { path: string; width: number; height: number }>;
}

export interface JobEvidenceItem {
  path: string;
  label: string;
  uploaded_at: string;
  exists: boolean;
}

export interface StorageSummary {
  home_dir: string;
  db_path: string;
  db_schema_version?: number;
  db_size_bytes: number;
  media_size_bytes?: number;
  thumbs_size_bytes?: number;
  profiles_size_bytes?: number;
  profiles_cache_bytes?: number;
  profiles_core_bytes?: number;
  updates_size_bytes?: number;
  evidence_size_bytes?: number;
  engine_runtime_size_bytes?: number;
  backups_size_bytes?: number;
  orphan_media_count?: number;
  orphan_media_bytes?: number;
  profiles_dir: string;
  media_dir?: string;
  logs_dir: string;
  log_file_count: number;
  engine_log_file_count?: number;
  failure_artifact_count?: number;
  log_files: Array<{ name: string; size_bytes: number }>;
  logs_size_bytes: number;
  job_log_count: number;
  system_log_count?: number;
  log_retention_days: number;
  token_path: string;
  daemon_info_path: string;
  patchright_installed: boolean;
  upstream_sau_installed: boolean;
  upstream_sau_bin?: string | null;
  engine_vendored?: boolean;
  engine_deps_ok?: boolean;
  engine_missing_deps?: string[];
  python_executable?: string;
  bundled_cli_path?: string | null;
  bundled_mcp_path?: string | null;
  mcp_config?: { command: string; args: string[] };
}

export interface WebhookTarget {
  id: string;
  name: string;
  url: string;
  kind: string;
  enabled: boolean;
}

export interface NotificationSettings {
  desktop_enabled: boolean;
  webhook_url: string;
  webhook_kind: string;
  webhooks: WebhookTarget[];
  notify_on_complete: boolean;
  notify_on_waiting_human: boolean;
  notify_on_unknown: boolean;
  updated_at: string;
}

export type ContentType = "video" | "image_note" | "article" | "audio";

export const CONTENT_TYPE_LABELS: Record<ContentType, string> = {
  video: "视频",
  image_note: "图文",
  article: "文章",
  audio: "音频",
};

export interface MediaFileInfo {
  path: string;
  filename: string;
  sha256: string;
  size_bytes: number;
  kind: "video" | "audio" | "image" | "article" | "other";
  suggested_title: string;
  text_content?: string;
  width?: number;
  height?: number;
  duration_sec?: number;
  cover_ratio?: "16:9" | "4:3" | "3:4" | "1:1";
}

export interface ResolvedCoverInfo {
  path: string | null;
  slot: string;
  slot_label: string;
  source?: string;
  fallback: boolean;
  fallback_reason?: string | null;
  ready: boolean;
  effective_files?: Array<{ slot: string; slot_label: string; path: string; fallback?: boolean }>;
}

export interface FailureSnapshotDomClues {
  errors?: string[];
  dialogs?: Array<{ tag: string; cls: string; text: string }>;
  file_inputs?: Array<{ accept: string; visible: boolean }>;
  buttons?: string[];
}

export interface FailureSnapshotPage {
  index: number;
  url: string;
  title: string;
  text_snippet: string;
  dom_clues: FailureSnapshotDomClues;
  screenshot: string | null;
  redacted_reason: string | null;
}

export interface FailureSnapshotItem {
  snapshot_id: string;
  attempt_index: number;
  ts: string;
  platform: string;
  action: string;
  error_type: string;
  error_message: string;
  legacy_redacted: boolean;
  safe_screenshots: string[];
  pages: FailureSnapshotPage[];
}

export interface JobFailureSnapshotsResponse {
  job_id: string;
  snapshots: FailureSnapshotItem[];
}

export interface PreflightAccountResult {
  account_id: string;
  display_name: string;
  platform: string;
  health_status?: string;
  needs_login?: boolean;
  effective_title?: string;
  effective_description?: string;
  effective_tags?: string[];
  skipped_tags?: Array<{ tag: string; reason: string; detail?: string }>;
  effective_save_draft?: boolean;
  /** 超出平台建议的发布频率：要用户确认才继续。 */
  limit_warnings?: string[];
  ai_declaration_requested?: boolean;
  ai_declaration_status?: "off" | "auto" | "unsupported";
  effective_channel_name?: string | null;
  effective_paid_promotion?: boolean;
  supports_draft?: boolean;
  supports_ai_declaration?: boolean;
  resolved_cover?: ResolvedCoverInfo;
  schedule_strategy?: "platform" | "local" | null;
  effective_scheduled_at?: string | null;
  errors: string[];
  warnings: string[];
}

export type LoginSessionStatus =
  | "idle"
  | "starting"
  | "waiting_human"
  | "closing"
  | "verifying"
  | "cancelling"
  | "succeeded"
  | "failed"
  | "cancelled";

export interface LoginSessionInfo {
  session_id: string;
  daemon_epoch?: string;
  session_seq?: number;
  version?: number;
  account_id: string;
  platform: string;
  display_name: string;
  status: LoginSessionStatus;
  message: string;
  started_at: string;
  updated_at: string;
  expires_at?: string | null;
  timeout_seconds: number;
  login_mode?: "standard" | "clean_native" | "in_app_qr" | "terminal_fallback";
  qr_data_url?: string | null;
  qr_updated_at?: string | null;
  error_code?: string | null;
  health_status: string;
  can_focus: boolean;
  can_complete?: boolean;
}

export function isActiveLoginStatus(status?: string): boolean {
  return (
    status === "starting" ||
    status === "waiting_human" ||
    status === "closing" ||
    status === "verifying" ||
    status === "cancelling"
  );
}

export function getLoginSessionHeadline(
  session: Pick<LoginSessionInfo, "status" | "login_mode" | "platform">,
): string {
  switch (session.status) {
    case "starting":
      if (session.platform === "bilibili") {
        return session.login_mode === "terminal_fallback"
          ? "正在打开 B 站终端登录..."
          : "正在获取 B 站登录二维码...";
      }
      return "正在打开登录窗口...";
    case "closing":
      return "正在关闭登录窗口...";
    case "verifying":
      return "已登录，正在保存...";
    case "cancelling":
      return "正在取消登录...";
    default:
      if (session.login_mode === "clean_native") return "请在打开的浏览器中登录";
      if (session.platform === "bilibili") {
        return session.login_mode === "terminal_fallback"
          ? "请在终端完成 B 站登录"
          : "请用 B 站 App 扫码登录";
      }
      return "请扫码或在窗口中登录";
  }
}

export function getLoginSessionGuidance(
  session: Pick<LoginSessionInfo, "status" | "login_mode" | "platform" | "can_complete">,
): string {
  if (session.status === "cancelling") {
    return "正在关闭相关窗口，请稍候。";
  }
  if (session.status === "closing") {
    return "请稍候，马上保存登录信息。";
  }
  if (session.status === "verifying") {
    return "请稍候，无需其他操作。";
  }
  if (session.login_mode === "clean_native") {
    return "为降低风控，此平台使用独立浏览器登录。";
  }
  if (session.platform === "bilibili") {
    return session.login_mode === "terminal_fallback"
      ? "请在弹出的终端中选择扫码或其他登录方式，完成后会自动保存。"
      : "直接用 B 站 App 扫描下方二维码，过期会自动刷新，确认后自动保存。";
  }
  return "登录成功后稍等几秒，系统会自动保存并关闭窗口。";
}

export function getLoginSessionCaution(
  session: Pick<LoginSessionInfo, "status" | "login_mode" | "platform" | "can_complete">,
): string | null {
  if (session.status !== "starting" && session.status !== "waiting_human") {
    return null;
  }
  if (session.login_mode === "clean_native") {
    return session.can_complete
      ? "登录完成后，请点「我已登录」或手动关闭浏览器窗口"
      : "登录完成后，请手动关闭浏览器窗口以保存登录";
  }
  if (session.platform === "bilibili") {
    return session.login_mode === "terminal_fallback" ? "登录完成前，请勿关闭登录终端" : null;
  }
  return "登录完成前，请勿手动关闭登录窗口";
}

const ROUTINE_WAITING_HUMAN_PATTERNS: RegExp[] = [
  /^已启动\s*B\s*站.*登录终端/,
  /二维码已就绪/,
  /^正在打开.+登录窗口/,
  /^请在(?:弹出的|打开的)?.*(?:登录|浏览器)窗口.*完成(?:扫码|微信扫码|账号登录|登录)/,
];

const SIMPLIFIED_DETAIL_RULES: Array<[RegExp, string]> = [
  [/二维码已失效且自动刷新提取失败/, "二维码已失效，请点「唤起登录窗口」在浏览器中扫码"],
  [/未检测到微博二维码元素/, "未获取到二维码，请点「唤起登录窗口」在浏览器中扫码"],
  [/未能读取最新小红书二维码/, "未能更新二维码，请点「唤起登录窗口」在浏览器中扫码"],
  [/B 站二维码尺寸超出内联显示上限/, "请查看弹出的图片窗口扫码"],
  [/B 站二维码已移除，正在等待重新生成/, "二维码正在重新生成，请稍候..."],
];

export function getLoginSessionDetail(
  session: Pick<LoginSessionInfo, "status" | "login_mode" | "platform" | "message">,
): string | null {
  if (session.status !== "waiting_human") return null;
  if (session.login_mode === "clean_native") return null;
  const message = session.message?.trim();
  if (!message) return null;
  if (ROUTINE_WAITING_HUMAN_PATTERNS.some((pattern) => pattern.test(message))) {
    return null;
  }
  for (const [pattern, replacement] of SIMPLIFIED_DETAIL_RULES) {
    if (pattern.test(message)) {
      return replacement;
    }
  }
  const normalize = (text: string) => text.replace(/[\s。…!！.,，]+$/g, "").trim();
  const normalized = normalize(message);
  if (
    normalized === normalize(getLoginSessionHeadline(session)) ||
    normalized === normalize(getLoginSessionGuidance(session))
  ) {
    return null;
  }
  return message;
}

export function mergeLoginSession(
  prev: LoginSessionInfo | undefined,
  incoming: LoginSessionInfo,
): LoginSessionInfo {
  if (!prev || prev.status === "idle") return incoming;
  if (
    prev.daemon_epoch &&
    incoming.daemon_epoch &&
    prev.daemon_epoch !== incoming.daemon_epoch
  ) {
    return incoming;
  }
  if (!incoming.session_id) return prev;
  if (prev.session_id === incoming.session_id) {
    const prevVer = prev.version ?? 0;
    const nextVer = incoming.version ?? 0;
    if (nextVer > prevVer) return incoming;
    if (nextVer < prevVer) return prev;
    return Date.parse(incoming.updated_at || "") >= Date.parse(prev.updated_at || "")
      ? incoming
      : prev;
  }
  const prevSeq = prev.session_seq ?? 0;
  const nextSeq = incoming.session_seq ?? 0;
  if (prevSeq > 0 && nextSeq > 0 && prevSeq !== nextSeq) {
    return nextSeq > prevSeq ? incoming : prev;
  }
  const prevStart = Date.parse(prev.started_at || "");
  const nextStart = Date.parse(incoming.started_at || "");
  if (Number.isFinite(nextStart) && Number.isFinite(prevStart)) {
    return nextStart >= prevStart ? incoming : prev;
  }
  return Date.parse(incoming.updated_at || "") >= Date.parse(prev.updated_at || "")
    ? incoming
    : prev;
}

export interface PreflightResult {
  ok: boolean;
  accounts: PreflightAccountResult[];
}

export interface PublishTemplate {
  id: string;
  name: string;
  content_type: ContentType;
  group_ids: string[];
  account_ids: string[];
  category: string;
  tags: string[];
  description_suffix: string;
  originality: string;
  creation_statement: string;
  default_publish_mode: string;
  default_schedule_time: string;
  created_at: string;
  updated_at: string;
}

export interface LocalDraft {
  id: string;
  title: string;
  content_type: ContentType;
  data: Record<string, unknown>;
  is_autosave: boolean;
  created_at: string;
  updated_at: string;
}

export type JobStatus =
  | "draft"
  | "validating"
  | "queued"
  | "running"
  | "waiting_human"
  | "success"
  | "failed"
  | "unknown"
  | "cancelled";

export interface PublishJob {
  id: string;
  batch_id: string;
  account_id: string;
  platform: string;
  payload: Record<string, unknown>;
  status: JobStatus;
  paused?: boolean;
  attention_dismissed?: boolean;
  attention_dismissed_at?: string | null;
  idempotency_key: string;
  work_id: string | null;
  work_url: string | null;
  error_code: string | null;
  error_detail: string | null;
  clicked_publish: boolean;
  lease_until: string | null;
  created_at: string;
  updated_at: string;
}

export interface OpenBrowserItem {
  account_id: string;
  platform: string;
  display_name?: string;
  url: string;
  pid?: number | null;
  browser_name?: string;
  opened_at?: string;
}

/** 在等账号后台窗口关掉的投稿。deadline 之前不关掉就发不出去。 */
export interface BlockedPost {
  job_id: string;
  batch_id: string;
  account_id: string;
  platform: string;
  title: string;
  scheduled_at: string | null;
  deadline: string | null;
  /** false：还没到点，提前提醒 */
  overdue: boolean;
}

export interface BulkDismissAttentionResponse {
  dismissed_job_ids: string[];
  skipped_waiting_human: number;
  skipped_other: number;
}

export interface PublishBatch {
  id: string;
  title_hint: string;
  content_type: ContentType;
  video_path: string;
  video_sha256: string;
  media_paths: string[];
  content_body: string;
  article_theme: string;
  group_ids: string[];
  cover_map: Record<string, string>;
  scheduled_at: string | null;
  ai_declaration: boolean;
  composer_snapshot?: Record<string, unknown>;
  created_at: string;
  jobs: PublishJob[];
}

export type TrendRange = "7d" | "30d" | "90d" | "365d" | "all";

export interface AnalyticsTrendPoint {
  date: string;
  label: string;
  range_label?: string;
  total_works: number;
  total_jobs: number;
  success_works: number;
  success_jobs: number;
  by_group: Record<string, { works: number; jobs: number }>;
}

export interface AnalyticsCalendarItemJob {
  id: string;
  account_id: string;
  platform: string;
  status: JobStatus;
  error_detail: string | null;
  work_url: string | null;
  is_dry_run?: boolean;
  paused?: boolean;
  attention_dismissed?: boolean;
  scheduled_at?: string | null;
  schedule_strategy?: "platform" | "local" | null;
  save_draft?: boolean;
  draft_published?: boolean;
  publish_mode?: string;
}

export interface AnalyticsCalendarItem {
  batch_id: string;
  title_hint: string;
  content_type: ContentType;
  created_at: string | null;
  group_ids: string[];
  group_names: string[];
  total_jobs: number;
  success_jobs: number;
  failed_jobs: number;
  attention_jobs: number;
  jobs: AnalyticsCalendarItemJob[];
}

export interface AnalyticsCalendarDay {
  date: string;
  day: number;
  total_works: number;
  total_jobs: number;
  attention_jobs?: number;
  by_group: Array<{ group_id: string; group_name: string; works: number; jobs: number }>;
  by_content_type: Record<string, number>;
  items: AnalyticsCalendarItem[];
}

export interface AnalyticsOverview {
  groups: Array<{ id: string; name: string }>;
  today: string;
  kpi: {
    month_works: number;
    month_jobs: number;
    last_7d_works: number;
    last_7d_jobs: number;
    prev_7d_works: number;
    prev_7d_jobs: number;
    success_rate: number;
    has_terminal_jobs?: boolean;
    terminal_jobs_total?: number;
    success_jobs_total?: number;
    unknown_jobs?: number;
    attention_jobs: number;
    active_jobs: number;
    total_works: number;
    total_jobs: number;
    published_works?: number;
    published_jobs?: number;
    month_published_works?: number;
    month_published_jobs?: number;
    last_7d_published_works?: number;
    last_7d_published_jobs?: number;
    prev_7d_published_works?: number;
    prev_7d_published_jobs?: number;
    scheduled_jobs?: number;
    platform_draft_jobs?: number;
    cancelled_jobs?: number;
    failed_jobs?: number;
    paused_jobs?: number;
    dry_run_works?: number;
    dry_run_jobs?: number;
  };
  trend_range?: string;
  trend_granularity?: "day" | "week" | "month";
  trend: AnalyticsTrendPoint[];
  calendar: {
    month: string;
    year: number;
    month_num: number;
    days: AnalyticsCalendarDay[];
  };
}

export interface JobLogEntry {
  id: number;
  job_id: string;
  ts: string;
  level: string;
  message: string;
}

export interface SystemLogEntry {
  id: number;
  ts: string;
  level: string;
  category: string;
  action: string;
  platform?: string | null;
  account_id?: string | null;
  job_id?: string | null;
  error_code?: string | null;
  message: string;
  detail: string;
}


export interface AIProvider {
  id: string;
  name: string;
  kind: string;
  base_url: string;
  model: string;
  keychain_ref: string;
  has_api_key?: boolean;
  api_key_masked?: string | null;
  enabled: boolean;
}

export interface AIProviderUpsertInput {
  id?: string;
  name: string;
  kind: string;
  base_url?: string;
  model?: string;
  keychain_ref?: string;
  api_key?: string | null;
  clear_api_key?: boolean;
  enabled?: boolean;
}

export interface AIProviderTestResponse {
  ok: boolean;
  message: string;
  latency_ms?: number | null;
  model: string;
}

export interface AIOptimizePublishRequest {
  content_type: ContentType;
  scope: "all" | "account";
  mode?: "auto" | "ai" | "rule";
  polish_common?: boolean;
  provider_id?: string | null;
  title: string;
  short_title?: string;
  description: string;
  tags: string[];
  category?: string;
  platforms: string[];
}

export interface AIOptimizePlatformSuggestion {
  title?: string | null;
  short_title?: string | null;
  description?: string | null;
  tags?: string[] | null;
  category?: string | null;
  reason?: string;
  changes?: string[];
}

export interface AIOptimizePublishResponse {
  used_engine: "ai" | "rule";
  provider_name?: string | null;
  model?: string | null;
  fallback_reason?: string | null;
  common?: AIOptimizePlatformSuggestion | null;
  by_platform: Record<string, AIOptimizePlatformSuggestion>;
}

export interface EngineManifest {
  schema_version: number;
  adapter_version: string;
  upstream_repo: string;
  upstream_commit?: string;
  tested_chrome_major_range?: number[];
  platforms: Record<
    string,
    {
      display_name: string;
      login_url: string;
      creator_url: string;
      supported_in_v01: boolean;
      selectable?: boolean;
    }
  >;
}


export const DEFAULT_STATUS_PAGE_URL = "https://sadou-status.makergain.com";

export function buildStatusPageUrl(
  baseUrl?: string | null,
  clientVersion?: string | null,
  extra?: { window?: string; version?: string },
): string {
  const cleanBase = (baseUrl || DEFAULT_STATUS_PAGE_URL).trim().replace(/\/+$/, "");
  const qs = new URLSearchParams();
  if (extra?.window) qs.set("window", extra.window);
  if (extra?.version && extra.version !== "all") qs.set("version", extra.version);
  if (clientVersion && clientVersion.trim()) {
    qs.set("client", clientVersion.trim().replace(/^[vV]/, ""));
  }
  const suffix = qs.toString();
  return suffix ? `${cleanBase}/?${suffix}` : cleanBase;
}

export function buildGithubIssueUrl(params: {
  platform?: string;
  errorCode?: string | null;
  version?: string;
  title?: string;
  repo?: string;
}): string {
  const repo = params.repo ?? "makergain-labs/social-auto-upload-desktop";
  const plat = params.platform ?? "unknown";
  const err = params.errorCode ?? "unknown";
  const ver = params.version ?? "unknown";
  const title = params.title ?? `[反馈] ${plat} 投稿异常 (${err}) · v${ver}`;
  const body = [
    "## 环境信息",
    `- 应用版本：v${ver}`,
    `- 平台：${plat}`,
    `- 错误分类：${err}`,
    "",
    "## 复现步骤",
    "1. ",
    "",
    "## 脱敏诊断包",
    "请将本任务导出的「脱敏诊断包」JSON 或「设置 → 运行日志 → 导出脱敏日志包」ZIP 拖拽至此处。",
  ].join("\n");
  const qs = new URLSearchParams({ title, body });
  return `https://github.com/${repo}/issues/new?${qs.toString()}`;
}

export interface TelemetrySettings {
  check_platform_status: boolean;
  share_anonymous_telemetry: boolean;
  endpoint_url: string;
  last_status_fetched_at: string | null;
  last_report_sent_at: string | null;
  sent_publish_count: number;
  sent_crash_count: number;
  updated_at: string;
}

export interface TelemetryStateResponse {
  app_version?: string;
  settings: TelemetrySettings;
  effective_endpoint: string;
  status_page_url: string;
  github_worker_source_url: string;
  github_repo: string;
  preview: {
    publish_event: Record<string, unknown>;
    crash_event: Record<string, unknown>;
  };
  last_error: string | null;
}

export interface PlatformLiveStatusEntry {
  platform: string;
  display_name: string;
  region: "domestic" | "overseas";
  high_risk: boolean;
  status: "operational" | "degraded" | "outage" | "no_data" | "high_risk";
  total_count: number;
  effective_samples: number;
  success_count: number;
  failed_count: number;
  unknown_count: number;
  success_rate: number | null;
  health_rate: number | null;
  avg_duration_ms: number | null;
  top_error_code: string | null;
  errors: Record<string, number>;
  by_content_type: Record<
    string,
    { total_count: number; success_count: number; failed_count: number; unknown_count: number }
  >;
  versions_seen?: string[];
}

export interface PlatformLiveStatusResponse {
  enabled: boolean;
  offline: boolean;
  cached: boolean;
  window: "24h" | "7d" | "30d";
  selected_version?: string;
  available_versions?: string[];
  latest_release?: {
    version: string;
    release_url?: string;
    published_at?: string | null;
  } | null;
  client_version?: string | null;
  fetched_at: string | null;
  status_page_url: string;
  summary: {
    operational: number;
    degraded: number;
    outage: number;
    no_data: number;
    high_risk: number;
    total_samples: number;
    effective_samples: number;
    total_success: number;
    total_crashes_7d: number;
  };
  platforms: Record<string, PlatformLiveStatusEntry>;
  versions: Array<{
    app_version: string;
    platform: string;
    display_name: string;
    total_count: number;
    effective_samples: number;
    success_count: number;
    failed_count: number;
    unknown_count: number;
    success_rate: number | null;
    health_rate: number | null;
  }>;
  recent_crashes: Array<{
    day_bucket: string;
    app_version: string;
    source: string;
    platform: string | null;
    error_code: string | null;
    fingerprint: string;
    summary: string;
    os_arch: string;
    occurrences: number;
    last_seen_at: string;
  }>;
  error: string | null;
}

export type UpdateChannel = "stable" | "beta";

export type UpdateStatusKind =
  | "idle"
  | "checking"
  | "up_to_date"
  | "available"
  | "downloading"
  | "downloaded"
  | "waiting_idle"
  | "installing"
  | "error";

export interface BuildInfo {
  version: string;
  build_number: number;
  built_at: string;
  channel_hint: UpdateChannel;
  platform: string;
  arch: string;
  is_dev_build: boolean;
}

export interface UpdateSettings {
  auto_check: boolean;
  auto_download_install: boolean;
  channel: UpdateChannel;
  skipped_version: string;
  last_checked_at: string | null;
  updated_at: string;
}

export interface UpdateAsset {
  platform_key: string;
  filename: string;
  url: string;
  size_bytes: number;
  sha256: string;
  ed25519_signature: string;
}

export interface AvailableUpdate {
  version: string;
  build_number: number;
  built_at: string;
  channel: UpdateChannel;
  is_prerelease: boolean;
  published_at: string;
  notes: string;
  release_url: string;
  asset: UpdateAsset;
}

export interface DownloadProgress {
  downloaded_bytes: number;
  total_bytes: number;
  percent: number;
  file_path: string | null;
  verified_sha256: boolean;
  verified_signature: boolean;
}

export interface UpdateStateResponse {
  build: BuildInfo;
  settings: UpdateSettings;
  status: UpdateStatusKind;
  available_update: AvailableUpdate | null;
  download_progress: DownloadProgress;
  active_blocking_jobs: string[];
  deferred_install: boolean;
  last_error: string | null;
  github_repo: string;
}

export interface PlatformPolicyItem {
  key: string;
  label: string;
  title_min_chars?: number | null;
  title_max_chars: number | null;
  description_max_chars: number | null;
  tag_max_count: number | null;
  tag_max_chars?: number | null;
  disallow_bare_urls_in_desc?: boolean;
  required_covers?: string[];
  schedule_min_lead_seconds: number | null;
  schedule_max_lead_seconds: number | null;
  schedule_minute_step: number | null;
  schedule_max_calendar_months: number | null;
  supports_platform_schedule?: boolean;
  scheduled_content_types?: ContentType[] | null;
  engine_supported?: boolean;
  auto_publish_enabled: boolean;
  selectable?: boolean;
  disabled_reason?: string;
  supported_content_types?: ContentType[];
  supports_verify?: boolean;
  supports_draft?: boolean;
  draft_content_types?: ContentType[];
  ai_declaration_content_types?: ContentType[];
  ai_declaration_support?: "supported" | "unsupported" | "unknown";
  supports_channel_name?: boolean;
  supports_paid_promotion?: boolean;
  supports_publish_draft?: boolean;
  supports_delete?: boolean;
  categories?: string[];
  risk_level: string;
  notes: string;
}

export interface XCredentialsStatus {
  account_id: string;
  configured: boolean;
  has_oauth2_access_token: boolean;
  has_oauth2_refresh_token: boolean;
  oauth2_client_id_masked: string | null;
  has_oauth2_client_secret: boolean;
  callback_uri: string;
  username: string | null;
  user_id: string | null;
  updated_at: string | null;
  verified?: boolean | null;
  verify_message?: string | null;
  health_status?: string | null;
}

export interface XCredentialsUpdateRequest {
  oauth2_client_id?: string | null;
  oauth2_client_secret?: string | null;
  oauth2_access_token?: string | null;
  oauth2_refresh_token?: string | null;
  verify_now?: boolean;
}

export interface YouTubeCredentialsStatus {
  account_id: string;
  configured: boolean;
  browser_configured: boolean;
  has_access_token: boolean;
  has_refresh_token: boolean;
  client_id_masked: string | null;
  has_client_secret: boolean;
  callback_uri: string;
  channel_id: string | null;
  channel_title: string | null;
  custom_url: string | null;
  avatar_url: string | null;
  updated_at: string | null;
  verified?: boolean | null;
  verify_message?: string | null;
  health_status?: string | null;
}

export interface YouTubeCredentialsUpdateRequest {
  client_id?: string | null;
  client_secret?: string | null;
  client_secret_json?: string | null;
  access_token?: string | null;
  refresh_token?: string | null;
  verify_now?: boolean;
}

export interface ThreadsCredentialsStatus {
  account_id: string;
  configured: boolean;
  browser_configured: boolean;
  has_access_token: boolean;
  app_id_masked: string | null;
  has_app_secret: boolean;
  media_base_url: string | null;
  user_id: string | null;
  username: string | null;
  name: string | null;
  avatar_url: string | null;
  expires_at: string | null;
  updated_at: string | null;
  verified?: boolean | null;
  verify_message?: string | null;
  health_status?: string | null;
}

export interface ThreadsCredentialsUpdateRequest {
  app_id?: string | null;
  app_secret?: string | null;
  access_token?: string | null;
  media_base_url?: string | null;
  clear_media_base_url?: boolean;
  verify_now?: boolean;
}

export interface PlatformCatalogEntry {
  key: string;
  label: string;
  region: "domestic" | "overseas";
  supportedContentTypes: ContentType[];
  engineSupported?: boolean;
  selectable?: boolean;
  disabledReason?: string;
  highRisk?: boolean;
}

export const PLATFORM_CATALOG: PlatformCatalogEntry[] = [
  { key: "douyin", label: "抖音", region: "domestic", supportedContentTypes: ["video", "image_note"] },
  { key: "tencent", label: "视频号", region: "domestic", supportedContentTypes: ["video"] },
  { key: "bilibili", label: "B 站", region: "domestic", supportedContentTypes: ["video"] },
  { key: "kuaishou", label: "快手", region: "domestic", supportedContentTypes: ["video", "image_note"] },
  { key: "baijiahao", label: "百家号", region: "domestic", supportedContentTypes: ["video"] },
  { key: "toutiao", label: "今日头条", region: "domestic", supportedContentTypes: ["video", "article", "image_note"] },
  { key: "wechat", label: "微信公众号", region: "domestic", supportedContentTypes: ["article"] },
  { key: "weibo", label: "微博", region: "domestic", supportedContentTypes: ["video"] },
  { key: "dayu", label: "大鱼号", region: "domestic", supportedContentTypes: ["video", "article"] },
  { key: "zhihu", label: "知乎", region: "domestic", supportedContentTypes: ["video", "article"] },
  { key: "alipay", label: "支付宝生活号", region: "domestic", supportedContentTypes: ["video"] },
  { key: "hupu", label: "虎扑", region: "domestic", supportedContentTypes: ["video"] },
  { key: "xueqiu", label: "雪球", region: "domestic", supportedContentTypes: ["article"] },
  { key: "iqiyi", label: "爱奇艺", region: "domestic", supportedContentTypes: ["video"] },
  { key: "xiaoyuzhou", label: "小宇宙", region: "domestic", supportedContentTypes: ["audio"] },
  {
    key: "xiaohongshu",
    label: "小红书",
    region: "domestic",
    supportedContentTypes: ["video", "image_note"],
    selectable: false,
    disabledReason: "小红书对自动化工具限制很严，容易影响账号，所以暂不支持投稿",
    highRisk: true,
  },
  { key: "youtube", label: "YouTube", region: "overseas", supportedContentTypes: ["video"] },
  { key: "tiktok", label: "TikTok", region: "overseas", supportedContentTypes: ["video", "image_note"] },
  { key: "instagram", label: "Instagram", region: "overseas", supportedContentTypes: ["video", "image_note"] },
  { key: "facebook", label: "Facebook 个人", region: "overseas", supportedContentTypes: ["video", "image_note"] },
  { key: "facebook-page", label: "Facebook 专页", region: "overseas", supportedContentTypes: ["video", "image_note"] },
  { key: "x", label: "X / Twitter", region: "overseas", supportedContentTypes: ["video", "image_note"] },
  { key: "threads", label: "Threads", region: "overseas", supportedContentTypes: ["video", "image_note"] },
];

export const PLATFORM_LABELS: Record<string, string> = Object.fromEntries(
  PLATFORM_CATALOG.map((p) => [p.key, p.label]),
);

function escapeRegex(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function isPlaceholderAccountName(
  platform: string,
  displayName: string | null | undefined,
): boolean {
  const raw = (displayName ?? "").replace(/\s+/g, " ").trim();
  if (!raw) return true;
  const platKey = (platform ?? "").trim().toLowerCase();
  const platLabel = (PLATFORM_LABELS[platKey] ?? "").trim().toLowerCase();
  const prefixes = new Set<string>();
  for (const base of [platKey, platLabel]) {
    if (!base) continue;
    prefixes.add(base);
    const compact = base.replace(/\s+/g, "");
    if (compact) prefixes.add(compact);
  }
  for (const prefix of prefixes) {
    const pattern = new RegExp(`^${escapeRegex(prefix)}(?:\\s*账号|\\s+account)(?:\\s*#?\\d+)?$`, "i");
    if (pattern.test(raw)) return true;
  }
  return false;
}

export function getAccountDisplayName(
  acc: Pick<Account, "platform" | "display_name" | "platform_nickname">,
): string {
  const nick = (acc.platform_nickname ?? "").trim();
  if (
    nick &&
    !isPlaceholderAccountName(acc.platform, nick) &&
    isPlaceholderAccountName(acc.platform, acc.display_name)
  ) {
    return nick;
  }
  return acc.display_name;
}

const PLATFORM_CATALOG_MAP: Record<string, PlatformCatalogEntry> = Object.fromEntries(
  PLATFORM_CATALOG.map((p) => [p.key, p]),
);

export function isPlatformSelectable(
  platform: string,
  policies?: Record<string, PlatformPolicyItem>,
): boolean {
  const polSelectable = policies?.[platform]?.selectable;
  if (typeof polSelectable === "boolean") return polSelectable;
  const catSelectable = PLATFORM_CATALOG_MAP[platform]?.selectable;
  if (typeof catSelectable === "boolean") return catSelectable;
  return true;
}

export function getPlatformDisabledReason(
  platform: string,
  policies?: Record<string, PlatformPolicyItem>,
): string {
  const polReason = policies?.[platform]?.disabled_reason?.trim();
  if (polReason) return polReason;
  const catReason = PLATFORM_CATALOG_MAP[platform]?.disabledReason?.trim();
  if (catReason) return catReason;
  return "该平台暂不可选";
}

export const PLATFORM_SEARCH_ALIASES: Record<string, string[]> = {
  douyin: ["douyin", "抖音", "dy"],
  tencent: ["tencent", "视频号", "微信视频号", "channels", "sph"],
  bilibili: ["bilibili", "b站", "b 站", "哔哩哔哩", "bili"],
  kuaishou: ["kuaishou", "快手", "ks"],
  baijiahao: ["baijiahao", "百家号", "bjh", "百度"],
  toutiao: ["toutiao", "今日头条", "头条"],
  wechat: ["wechat", "公众号", "微信公众号", "mp"],
  weibo: ["weibo", "微博", "wb"],
  dayu: ["dayu", "大鱼号", "大鱼"],
  zhihu: ["zhihu", "知乎", "zh"],
  alipay: ["alipay", "支付宝", "生活号", "支付宝生活号"],
  hupu: ["hupu", "虎扑"],
  xueqiu: ["xueqiu", "雪球"],
  iqiyi: ["iqiyi", "爱奇艺", "爱奇艺号", "aqy"],
  xiaoyuzhou: ["xiaoyuzhou", "小宇宙", "播客", "xyz", "podcast"],
  xiaohongshu: ["xiaohongshu", "小红书", "xhs"],
  youtube: ["youtube", "油管", "yt"],
  tiktok: ["tiktok", "tt", "国际版抖音"],
  instagram: ["instagram", "ins", "ig"],
  facebook: ["facebook", "fb", "脸书", "facebook个人"],
  "facebook-page": ["facebook-page", "facebook 专页", "facebook专页", "fb专页", "meta"],
  x: ["x", "twitter", "推特", "x/twitter"],
  threads: ["threads", "脆"],
};

export function matchesPlatformOrAccountSearch(
  rawQuery: string,
  parts: {
    platform?: string;
    accountName?: string;
    title?: string;
    id?: string;
  },
): boolean {
  const q = rawQuery.trim().toLowerCase();
  if (!q) return true;
  const qCompact = q.replace(/\s+/g, "");
  const tokens: string[] = [];
  if (parts.title) tokens.push(parts.title);
  if (parts.id) tokens.push(parts.id);
  if (parts.accountName) tokens.push(parts.accountName);
  if (parts.platform) {
    tokens.push(parts.platform);
    const label = PLATFORM_LABELS[parts.platform];
    if (label) tokens.push(label);
    const aliases = PLATFORM_SEARCH_ALIASES[parts.platform] ?? [];
    tokens.push(...aliases);
  }
  return tokens.some((t) => {
    const low = t.toLowerCase();
    return low.includes(q) || low.replace(/\s+/g, "").includes(qCompact);
  });
}
