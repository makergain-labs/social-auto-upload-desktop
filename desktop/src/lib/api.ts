import { invoke } from "@tauri-apps/api/core";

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
  install_links: Record<string, string>;
}

export interface GroupMemberSummary {
  id: string;
  platform: string;
  display_name: string;
  health_status: string;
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
}

export interface StorageSummary {
  home_dir: string;
  db_path: string;
  db_size_bytes: number;
  profiles_dir: string;
  logs_dir: string;
  log_file_count: number;
  log_files: Array<{ name: string; size_bytes: number }>;
  logs_size_bytes: number;
  job_log_count: number;
  log_retention_days: number;
  token_path: string;
  daemon_info_path: string;
  patchright_installed: boolean;
  upstream_sau_installed: boolean;
}

export interface NotificationSettings {
  desktop_enabled: boolean;
  webhook_url: string;
  webhook_kind: string;
  notify_on_complete: boolean;
  notify_on_waiting_human: boolean;
  notify_on_unknown: boolean;
  updated_at: string;
}

export interface MediaFileInfo {
  path: string;
  filename: string;
  sha256: string;
  size_bytes: number;
  kind: "video" | "image" | "other";
  suggested_title: string;
}

export interface PreflightResult {
  ok: boolean;
  accounts: Array<{
    account_id: string;
    display_name: string;
    platform: string;
    errors: string[];
    warnings: string[];
  }>;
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

export interface PublishBatch {
  id: string;
  title_hint: string;
  video_path: string;
  video_sha256: string;
  cover_map: Record<string, string>;
  scheduled_at: string | null;
  ai_declaration: boolean;
  created_at: string;
  jobs: PublishJob[];
}

export interface JobLogEntry {
  id: number;
  job_id: string;
  ts: string;
  level: string;
  message: string;
}

export interface AIProvider {
  id: string;
  name: string;
  kind: string;
  base_url: string;
  model: string;
  keychain_ref: string;
  enabled: boolean;
}

export interface EngineManifest {
  schema_version: number;
  adapter_version: string;
  upstream_repo: string;
  upstream_commit?: string;
  tested_chrome_major_range?: number[];
  platforms: Record<
    string,
    { display_name: string; login_url: string; creator_url: string; supported_in_v01: boolean }
  >;
}

let cachedConn: DaemonConnection | null = null;

function isTauriRuntime(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function getDaemonConnection(): Promise<DaemonConnection> {
  if (cachedConn) return cachedConn;
  if (isTauriRuntime()) {
    const conn = await invoke<DaemonConnection>("get_daemon_connection");
    cachedConn = conn;
    return conn;
  }
  const url = import.meta.env.VITE_DAEMON_URL as string | undefined;
  const token = import.meta.env.VITE_DAEMON_TOKEN as string | undefined;
  if (!url || !token) {
    throw new Error("未检测到 Tauri 运行时，也未配置 VITE_DAEMON_URL / VITE_DAEMON_TOKEN");
  }
  const parsed = new URL(url);
  cachedConn = {
    host: parsed.hostname,
    port: Number(parsed.port || (parsed.protocol === "https:" ? 443 : 80)),
    token,
  };
  return cachedConn;
}

export function resetDaemonConnectionCache(): void {
  cachedConn = null;
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const conn = await getDaemonConnection();
  const res = await fetch(`http://${conn.host}:${conn.port}${path}`, {
    ...options,
    headers: {
      Authorization: `Bearer ${conn.token}`,
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers ?? {}),
    },
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const payload = (await res.json()) as { detail?: string };
      if (payload.detail) detail = payload.detail;
    } catch {
      // ignore non-JSON body
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export async function subscribeEvents(
  onEvent: (eventName: string, data: Record<string, unknown>) => void,
  onStatus: (connected: boolean) => void,
  signal: AbortSignal,
): Promise<void> {
  while (!signal.aborted) {
    try {
      const conn = await getDaemonConnection();
      const res = await fetch(`http://${conn.host}:${conn.port}/api/v1/events`, {
        headers: { Authorization: `Bearer ${conn.token}` },
        signal,
      });
      if (!res.ok || !res.body) {
        onStatus(false);
        await new Promise((r) => setTimeout(r, 2000));
        continue;
      }
      onStatus(true);
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let currentEvent = "message";

      while (!signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line || line.startsWith(":")) continue;
          if (line.startsWith("event:")) {
            currentEvent = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            try {
              const envelope = JSON.parse(line.slice(5).trim()) as {
                event?: string;
                data?: Record<string, unknown>;
              };
              onEvent(envelope.event ?? currentEvent, envelope.data ?? {});
            } catch {
              // ignore malformed chunk
            }
          }
        }
      }
    } catch {
      if (signal.aborted) return;
      onStatus(false);
      await new Promise((r) => setTimeout(r, 2000));
    }
  }
}

export const sauApi = {
  health: () => apiRequest<HealthInfo>("/health"),
  browsers: () => apiRequest<BrowserListResponse>("/api/v1/system/browsers"),
  manifest: () => apiRequest<EngineManifest>("/api/v1/system/manifest"),
  listGroups: () => apiRequest<AccountGroup[]>("/api/v1/account-groups"),
  createGroup: (body: {
    name: string;
    default_tags: string[];
    default_ai_declaration: boolean;
    excluded_platforms?: string[];
    account_ids?: string[];
  }) =>
    apiRequest<AccountGroup>("/api/v1/account-groups", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  setGroupMembers: (groupId: string, account_ids: string[]) =>
    apiRequest<AccountGroup>(`/api/v1/account-groups/${groupId}/members`, {
      method: "PUT",
      body: JSON.stringify({ account_ids }),
    }),
  removeGroupMember: (groupId: string, accountId: string) =>
    apiRequest<AccountGroup>(`/api/v1/account-groups/${groupId}/members/${accountId}`, {
      method: "DELETE",
    }),
  deleteGroup: (id: string) =>
    apiRequest<{ deleted: boolean }>(`/api/v1/account-groups/${id}`, { method: "DELETE" }),
  listAccounts: () => apiRequest<Account[]>("/api/v1/accounts"),
  createAccount: (body: {
    platform: string;
    display_name: string;
    group_id?: string | null;
    group_ids?: string[];
    proxy_url?: string | null;
    notes?: string;
  }) =>
    apiRequest<Account>("/api/v1/accounts", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateAccount: (
    id: string,
    body: {
      display_name?: string;
      group_id?: string | null;
      group_ids?: string[];
      proxy_url?: string | null;
      notes?: string;
    },
  ) =>
    apiRequest<Account>(`/api/v1/accounts/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  setAccountGroups: (accountId: string, group_ids: string[]) =>
    apiRequest<Account>(`/api/v1/accounts/${accountId}/groups`, {
      method: "PUT",
      body: JSON.stringify({ group_ids }),
    }),
  validateBatch: (body: {
    title: string;
    description: string;
    tags: string[];
    cover_map: Record<string, string>;
    scheduled_at: string | null;
    platform_scheduled_at?: Record<string, string>;
    dry_run?: boolean;
    allow_high_risk_auto_publish?: boolean;
    account_ids: string[];
  }) =>
    apiRequest<PreflightResult>("/api/v1/batches/validate", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getPolicies: () => apiRequest<Record<string, PlatformPolicyItem>>("/api/v1/system/policies"),
  inspectLocalMedia: (path: string) =>
    apiRequest<MediaFileInfo>("/api/v1/media/inspect", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  async intakeMediaFile(file: File): Promise<MediaFileInfo> {
    const conn = await getDaemonConnection();
    const res = await fetch(`http://${conn.host}:${conn.port}/api/v1/media/intake`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${conn.token}`,
        "X-File-Name": encodeURIComponent(file.name),
        "Content-Type": "application/octet-stream",
      },
      body: file,
    });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const payload = (await res.json()) as { detail?: string };
        if (payload.detail) detail = payload.detail;
      } catch {
        // ignore non-JSON body
      }
      throw new Error(detail);
    }
    return (await res.json()) as MediaFileInfo;
  },
  storage: () => apiRequest<StorageSummary>("/api/v1/system/storage"),
  pruneLogs: (retention_days = 7) =>
    apiRequest<{ deleted_log_files: number; deleted_job_log_rows: number; retention_days: number }>(
      "/api/v1/logs/prune",
      { method: "POST", body: JSON.stringify({ retention_days }) },
    ),
  async downloadLogsZip(): Promise<void> {
    const conn = await getDaemonConnection();
    const res = await fetch(`http://${conn.host}:${conn.port}/api/v1/logs/export`, {
      headers: { Authorization: `Bearer ${conn.token}` },
    });
    if (!res.ok) throw new Error(`导出日志失败: HTTP ${res.status}`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "sau-desktop-logs.zip";
    a.click();
    URL.revokeObjectURL(url);
  },
  getNotificationSettings: () => apiRequest<NotificationSettings>("/api/v1/notifications/settings"),
  saveNotificationSettings: (body: Omit<NotificationSettings, "updated_at">) =>
    apiRequest<NotificationSettings>("/api/v1/notifications/settings", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  testNotification: () =>
    apiRequest<{ desktop_sent: boolean; webhook_sent: boolean }>("/api/v1/notifications/test", {
      method: "POST",
    }),
  deleteAccount: (id: string) =>
    apiRequest<{ deleted: boolean }>(`/api/v1/accounts/${id}`, { method: "DELETE" }),
  checkAccount: (id: string) =>
    apiRequest<{ ok: boolean; health_status: string; message: string }>(
      `/api/v1/accounts/${id}/check`,
      { method: "POST" },
    ),
  loginAccount: (id: string) =>
    apiRequest<{ ok: boolean; health_status: string; message: string }>(
      `/api/v1/accounts/${id}/login`,
      { method: "POST" },
    ),
  listBatches: () => apiRequest<PublishBatch[]>("/api/v1/batches"),
  createBatch: (body: Record<string, unknown>) =>
    apiRequest<PublishBatch>("/api/v1/batches", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  retryFailedBatch: (batchId: string) =>
    apiRequest<{ batch_id: string; retried_job_ids: string[]; skipped: unknown[] }>(
      `/api/v1/batches/${batchId}/retry-failed`,
      { method: "POST" },
    ),
  getJobLogs: (jobId: string) => apiRequest<JobLogEntry[]>(`/api/v1/jobs/${jobId}/logs`),
  exportDiagnostic: (jobId: string) =>
    apiRequest<Record<string, unknown>>(`/api/v1/jobs/${jobId}/diagnostic-bundle`, {
      method: "POST",
    }),
  retryJob: (jobId: string) =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/retry`, { method: "POST" }),
  cancelJob: (jobId: string) =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/cancel`, {
      method: "POST",
      body: JSON.stringify({ reason: "用户从桌面端取消" }),
    }),
  resolveUnknown: (
    jobId: string,
    body: {
      resolution: "success" | "failed";
      work_id?: string;
      work_url?: string;
      error_code?: string;
      note?: string;
    },
  ) =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/resolve-unknown`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listAIProviders: () => apiRequest<AIProvider[]>("/api/v1/ai-providers"),
  upsertAIProvider: (body: Partial<AIProvider> & { name: string; kind: string }) =>
    apiRequest<AIProvider>("/api/v1/ai-providers", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  async keychainSet(account: string, secret: string): Promise<void> {
    if (isTauriRuntime()) {
      await invoke("keychain_set", { account, secret });
    }
  },
  async keychainDelete(account: string): Promise<void> {
    if (isTauriRuntime()) {
      await invoke("keychain_delete", { account });
    }
  },
};

export interface PlatformPolicyItem {
  key: string;
  label: string;
  title_max_chars: number | null;
  description_max_chars: number | null;
  tag_max_count: number | null;
  schedule_min_lead_seconds: number | null;
  schedule_max_lead_seconds: number | null;
  schedule_minute_step: number | null;
  schedule_max_calendar_months: number | null;
  auto_publish_enabled: boolean;
  risk_level: string;
  notes: string;
}

export interface PlatformCatalogEntry {
  key: string;
  label: string;
  region: "domestic" | "overseas";
  highRisk?: boolean;
}

export const PLATFORM_CATALOG: PlatformCatalogEntry[] = [
  { key: "douyin", label: "抖音", region: "domestic" },
  { key: "tencent", label: "视频号", region: "domestic" },
  { key: "bilibili", label: "B 站", region: "domestic" },
  { key: "kuaishou", label: "快手", region: "domestic" },
  { key: "baijiahao", label: "百家号", region: "domestic" },
  { key: "toutiao", label: "今日头条", region: "domestic" },
  { key: "wechat", label: "微信公众号", region: "domestic" },
  { key: "weibo", label: "微博", region: "domestic" },
  { key: "xiaohongshu", label: "小红书", region: "domestic", highRisk: true },
  { key: "youtube", label: "YouTube", region: "overseas" },
  { key: "tiktok", label: "TikTok", region: "overseas" },
  { key: "instagram", label: "Instagram", region: "overseas" },
  { key: "x", label: "X / Twitter", region: "overseas" },
  { key: "threads", label: "Threads", region: "overseas" },
];

export const PLATFORM_LABELS: Record<string, string> = Object.fromEntries(
  PLATFORM_CATALOG.map((p) => [p.key, p.label]),
);
