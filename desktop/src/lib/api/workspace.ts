/** Domain API client module: workspace. */

import { getDesktopHost } from "../desktopBridge";
import { apiRequest, getDaemonConnection } from "./http";
import {
  type AIOptimizePublishRequest,
  type AIOptimizePublishResponse,
  type AIProvider,
  type AIProviderTestResponse,
  type AIProviderUpsertInput,
  type AnalyticsOverview,
  type ContentType,
  type EngineManifest,
  type HealthInfo,
  type LocalDraft,
  type LocalDraftVersion,
  type NotificationSettings,
  type PlatformLiveStatusResponse,
  type PlatformPolicyItem,
  type PublishJob,
  type PublishTemplate,
  type StorageSummary,
  type TelemetryStateResponse,
  type TrendRange,
  type UpdateChannel,
  type UpdateStateResponse,
} from "./types";

const _recentClientErrors = new Map<string, number>();

export const workspaceApi = {
  health: () => apiRequest<HealthInfo>("/health"),
  manifest: () => apiRequest<EngineManifest>("/api/v1/system/manifest"),
  getAnalyticsOverview: (params?: {
    days?: number;
    range?: TrendRange;
    month?: string;
    group_id?: string;
    content_type?: string;
    include_dry_run?: boolean;
  }) => {
    const qs = new URLSearchParams();
    if (params?.range) qs.set("range", params.range);
    else if (params?.days) qs.set("days", String(params.days));
    if (params?.month) qs.set("month", params.month);
    if (params?.group_id && params.group_id !== "all") qs.set("group_id", params.group_id);
    if (params?.content_type && params.content_type !== "all") {
      qs.set("content_type", params.content_type);
    }
    if (params?.include_dry_run) qs.set("include_dry_run", "true");
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest<AnalyticsOverview>(`/api/v1/analytics/overview${suffix}`);
  },
  getPolicies: () => apiRequest<Record<string, PlatformPolicyItem>>("/api/v1/system/policies"),
  expandLocalPaths: (paths: string[]) =>
    apiRequest<{
      files: string[];
      had_directory: boolean;
      directory_names: string[];
    }>("/api/v1/media/expand-paths", {
      method: "POST",
      body: JSON.stringify({ paths }),
    }),
  pickLocalFiles: (opts?: {
    multiple?: boolean;
    directory?: boolean;
    title?: string;
    extensions?: string[];
  }) =>
    apiRequest<{
      supported: boolean;
      cancelled: boolean;
      paths: string[];
      root_dir?: string | null;
    }>("/api/v1/system/pick-files", {
      method: "POST",
      body: JSON.stringify({
        multiple: opts?.multiple ?? true,
        directory: opts?.directory ?? false,
        title: opts?.title ?? "选择本地文件",
        extensions: opts?.extensions ?? [],
      }),
    }),
  storage: () => apiRequest<StorageSummary>("/api/v1/system/storage"),
  openStorageDir: (target: "home" | "logs" | "profiles" = "home") =>
    apiRequest<{ ok: boolean; path: string }>("/api/v1/system/storage/open-dir", {
      method: "POST",
      body: JSON.stringify({ target }),
    }),
  reportClientError: (payload: {
    source: string;
    message: string;
    stack?: string;
    context?: Record<string, unknown>;
  }) => {
    const key = `${payload.source}:${payload.message}`.slice(0, 300);
    const now = Date.now();
    const prev = _recentClientErrors.get(key) ?? 0;
    if (now - prev < 2000) return;
    _recentClientErrors.set(key, now);
    if (_recentClientErrors.size > 100) {
      const firstKey = _recentClientErrors.keys().next().value;
      if (firstKey !== undefined) _recentClientErrors.delete(firstKey);
    }
    void apiRequest<{ recorded: boolean }>("/api/v1/logs/client-error", {
      method: "POST",
      body: JSON.stringify({
        source: payload.source,
        message: payload.message.slice(0, 4000),
        stack: (payload.stack ?? "").slice(0, 16000),
        context: payload.context ?? {},
      }),
    }).catch(() => {
      // Never throw from client error reporter.
    });
  },
  getNotificationSettings: () => apiRequest<NotificationSettings>("/api/v1/notifications/settings"),
  saveNotificationSettings: (body: Omit<NotificationSettings, "updated_at">) =>
    apiRequest<NotificationSettings>("/api/v1/notifications/settings", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  testNotification: (webhookId?: string) =>
    apiRequest<{
      desktop_sent: boolean;
      webhook_sent: boolean;
      webhook_results?: Array<{ id: string; name: string; kind: string; ok: boolean; detail: string }>;
    }>("/api/v1/notifications/test", {
      method: "POST",
      body: JSON.stringify(webhookId ? { webhook_id: webhookId } : {}),
    }),
  markDraftPublished: (jobId: string, body: { work_url?: string; work_id?: string; note?: string }) =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/mark-draft-published`, {
      method: "POST",
      body: JSON.stringify(body),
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
  listTemplates: () => apiRequest<PublishTemplate[]>("/api/v1/templates"),
  createTemplate: (body: Omit<PublishTemplate, "id" | "created_at" | "updated_at">) =>
    apiRequest<PublishTemplate>("/api/v1/templates", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateTemplate: (
    id: string,
    body: Partial<Omit<PublishTemplate, "id" | "created_at" | "updated_at">>,
  ) =>
    apiRequest<PublishTemplate>(`/api/v1/templates/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteTemplate: (id: string) =>
    apiRequest<{ deleted: boolean }>(`/api/v1/templates/${id}`, { method: "DELETE" }),
  listDrafts: () => apiRequest<LocalDraft[]>("/api/v1/drafts"),
  saveDraft: (body: {
    id?: string | null;
    title: string;
    content_type: ContentType;
    data: Record<string, unknown>;
    is_autosave?: boolean;
    promote_autosave?: boolean;
  }) =>
    apiRequest<LocalDraft>(body.id ? `/api/v1/drafts/${body.id}` : "/api/v1/drafts", {
      method: body.id ? "PUT" : "POST",
      body: JSON.stringify(body),
    }),
  duplicateDraft: (id: string) =>
    apiRequest<LocalDraft>(`/api/v1/drafts/${id}/duplicate`, { method: "POST" }),
  listDraftVersions: (id: string) =>
    apiRequest<LocalDraftVersion[]>(`/api/v1/drafts/${id}/versions`),
  restoreDraftVersion: (id: string, versionId: string) =>
    apiRequest<LocalDraft>(`/api/v1/drafts/${id}/versions/${versionId}/restore`, {
      method: "POST",
    }),
  deleteDraft: (id: string) =>
    apiRequest<{ deleted: boolean }>(`/api/v1/drafts/${id}`, { method: "DELETE" }),
  async getKv<T = unknown>(key: string): Promise<{ key: string; value: T; schema_version: number; updated_at: string } | null> {
    const conn = await getDaemonConnection();
    const res = await fetch(`http://${conn.host}:${conn.port}/api/v1/kv/${encodeURIComponent(key)}`, {
      headers: { Authorization: `Bearer ${conn.token}` },
    });
    if (res.status === 404) return null;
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
    return (await res.json()) as { key: string; value: T; schema_version: number; updated_at: string };
  },
  setKv: <T = unknown>(key: string, value: T, schemaVersion = 1) =>
    apiRequest<{ key: string; value: T; schema_version: number; updated_at: string }>(
      `/api/v1/kv/${encodeURIComponent(key)}`,
      {
        method: "PUT",
        body: JSON.stringify({ value, schema_version: schemaVersion }),
      },
    ),
  deleteKv: (key: string) =>
    apiRequest<{ deleted: boolean; key: string }>(`/api/v1/kv/${encodeURIComponent(key)}`, {
      method: "DELETE",
    }),
  listAIProviders: () => apiRequest<AIProvider[]>("/api/v1/ai-providers"),
  upsertAIProvider: (body: AIProviderUpsertInput) =>
    apiRequest<AIProvider>("/api/v1/ai-providers", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  deleteAIProvider: (providerId: string) =>
    apiRequest<{ ok: boolean; id: string }>(`/api/v1/ai-providers/${encodeURIComponent(providerId)}`, {
      method: "DELETE",
    }),
  testAIProvider: (body: { provider_id?: string; base_url?: string; model?: string; api_key?: string }) =>
    apiRequest<AIProviderTestResponse>("/api/v1/ai-providers/test", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  optimizePublish: (body: AIOptimizePublishRequest) =>
    apiRequest<AIOptimizePublishResponse>("/api/v1/ai/optimize-publish", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  async keychainSupported(): Promise<boolean> {
    try {
      return await getDesktopHost().keychainSupported();
    } catch {
      return false;
    }
  },
  async keychainSet(account: string, secret: string): Promise<void> {
    const host = getDesktopHost();
    if (host.capabilities.keychain) {
      await host.keychainSet(account, secret);
    }
  },
  async keychainDelete(account: string): Promise<void> {
    const host = getDesktopHost();
    if (host.capabilities.keychain) {
      await host.keychainDelete(account);
    }
  },
  getUpdateState: () => apiRequest<UpdateStateResponse>("/api/v1/updates/state"),
  saveUpdateSettings: (body: {
    auto_check?: boolean;
    auto_download_install?: boolean;
    channel?: UpdateChannel;
    skipped_version?: string;
  }) =>
    apiRequest<UpdateStateResponse>("/api/v1/updates/settings", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  checkForUpdates: (channel?: UpdateChannel) =>
    apiRequest<UpdateStateResponse>("/api/v1/updates/check", {
      method: "POST",
      body: JSON.stringify(channel ? { channel } : {}),
    }),
  downloadUpdate: (wait = false) =>
    apiRequest<UpdateStateResponse>("/api/v1/updates/download", {
      method: "POST",
      body: JSON.stringify({ wait }),
    }),
  installUpdate: (deferIfBusy = false) =>
    apiRequest<{
      launched: boolean;
      deferred: boolean;
      mode?: string;
      should_quit_app?: boolean;
      blocking_job_ids?: string[];
      state: UpdateStateResponse;
    }>("/api/v1/updates/install", {
      method: "POST",
      body: JSON.stringify({ defer_if_busy: deferIfBusy }),
    }),
  async quitApp(): Promise<void> {
    await getDesktopHost().quitApp();
  },
  async openExternalUrl(rawUrl: string): Promise<void> {
    const url = rawUrl.trim();
    if (!/^https?:\/\//i.test(url)) return;
    const host = getDesktopHost();
    if (host.runtime === "tauri") {
      try {
        await host.openExternalUrl(url);
        return;
      } catch {
        // Fallback to local daemon
      }
      try {
        await apiRequest<{ ok: boolean; url: string }>("/api/v1/system/open-url", {
          method: "POST",
          body: JSON.stringify({ url }),
        });
        return;
      } catch {
        // Fall through to window.open
      }
    }
    window.open(url, "_blank", "noopener,noreferrer");
  },
  getTelemetryState: () => apiRequest<TelemetryStateResponse>("/api/v1/telemetry/state"),
  saveTelemetrySettings: (body: {
    check_platform_status?: boolean;
    share_anonymous_telemetry?: boolean;
    endpoint_url?: string;
  }) =>
    apiRequest<TelemetryStateResponse>("/api/v1/telemetry/settings", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  getPlatformStatus: (opts?: { window?: "24h" | "7d" | "30d"; refresh?: boolean }) => {
    const q = new URLSearchParams();
    if (opts?.window) q.set("window", opts.window);
    if (opts?.refresh) q.set("refresh", "true");
    const suffix = q.toString() ? `?${q.toString()}` : "";
    return apiRequest<PlatformLiveStatusResponse>(`/api/v1/platform-status${suffix}`);
  },
};
