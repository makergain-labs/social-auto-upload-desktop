/** Domain API client module: publishing. */

import { apiRequest, getDaemonConnection } from "./http";
import {
  type BlockedPost,
  type BulkDismissAttentionResponse,
  type ContentType,
  type ExtractedCoversResponse,
  type JobEvidenceItem,
  type JobFailureSnapshotsResponse,
  type JobLogEntry,
  type MediaFileInfo,
  type ParsedSpreadsheetResponse,
  type PreflightResult,
  type PublishBatch,
  type PublishJob,
  type SystemLogEntry,
  type TelemetryStateResponse,
} from "./types";

export const publishingApi = {
  validateBatch: (body: {
    content_type?: ContentType;
    video_path?: string;
    media_paths?: string[];
    content_body?: string;
    title: string;
    short_title?: string | null;
    category?: string | null;
    originality?: string | null;
    creation_statement?: string | null;
    description: string;
    tags: string[];
    tag_overflow_policy?: "strict" | "auto_fit";
    cover_map: Record<string, string>;
    publish_mode?: string;
    save_draft?: boolean;
    ai_declaration?: boolean;
    channel_name?: string | null;
    paid_promotion?: boolean;
    schedule_strategy?: string | null;
    scheduled_at: string | null;
    platform_scheduled_at?: Record<string, string>;
    per_account_overrides?: Record<string, Record<string, unknown>>;
    dry_run?: boolean;
    check_file_exists?: boolean;
    account_ids: string[];
  }) =>
    apiRequest<PreflightResult>("/api/v1/batches/validate", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  checkMediaExists: (path: string) =>
    apiRequest<{ path: string; exists: boolean }>("/api/v1/media/exists", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  deleteBatch: (batchId: string) =>
    apiRequest<{
      deleted_batch_id: string;
      deleted_jobs: number;
      removed_artifacts?: number;
    }>(`/api/v1/batches/${encodeURIComponent(batchId)}`, {
      method: "DELETE",
    }),
  cleanupBatches: (body: {
    scope: "dry_run" | "older_than_days" | "finished";
    older_than_days?: number;
    include_unknown?: boolean;
  }) =>
    apiRequest<{
      deleted_batches: number;
      deleted_jobs: number;
      skipped_active: number;
      skipped_unknown: number;
      removed_artifacts?: number;
    }>("/api/v1/batches/cleanup", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  inspectLocalMedia: (path: string) =>
    apiRequest<MediaFileInfo>("/api/v1/media/inspect", {
      method: "POST",
      body: JSON.stringify({ path }),
    }),
  async parseSpreadsheet(file: File): Promise<ParsedSpreadsheetResponse> {
    const conn = await getDaemonConnection();
    const res = await fetch(`http://${conn.host}:${conn.port}/api/v1/batch/parse-spreadsheet`, {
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
        const parsed = (await res.json()) as { detail?: string };
        if (parsed.detail) detail = parsed.detail;
      } catch {
        // ignore non-JSON
      }
      throw new Error(detail);
    }
    return (await res.json()) as ParsedSpreadsheetResponse;
  },
  extractMultiRatioCovers: (body: {
    video_path: string;
    at?: number;
    ratios?: string[];
  }) =>
    apiRequest<ExtractedCoversResponse>("/api/v1/media/extract-covers", {
      method: "POST",
      body: JSON.stringify(body),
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
  cleanOrphanMedia: () =>
    apiRequest<{
      deleted_files: number;
      deleted_thumbs: number;
      cleaned_profile_caches?: number;
      freed_profile_cache_bytes?: number;
      skipped_locked_profiles?: number;
      freed_bytes: number;
    }>("/api/v1/system/storage/clean-media", { method: "POST" }),
  pruneLogs: (retention_days = 7) =>
    apiRequest<{
      deleted_log_files: number;
      deleted_daemon_log_files?: number;
      deleted_engine_log_files?: number;
      deleted_failure_files?: number;
      deleted_job_log_rows: number;
      deleted_system_log_rows?: number;
      retention_days: number;
    }>("/api/v1/logs/prune", { method: "POST", body: JSON.stringify({ retention_days }) }),
  listSystemLogs: (params?: {
    category?: string;
    account_id?: string;
    platform?: string;
    job_id?: string;
    level?: string;
    q?: string;
    limit?: number;
  }) => {
    const sp = new URLSearchParams();
    if (params?.category && params.category !== "all") sp.set("category", params.category);
    if (params?.account_id) sp.set("account_id", params.account_id);
    if (params?.platform) sp.set("platform", params.platform);
    if (params?.job_id) sp.set("job_id", params.job_id);
    if (params?.level && params.level !== "all") sp.set("level", params.level);
    if (params?.q && params.q.trim()) sp.set("q", params.q.trim());
    if (params?.limit) sp.set("limit", String(params.limit));
    const qs = sp.toString();
    return apiRequest<SystemLogEntry[]>(`/api/v1/logs/system${qs ? `?${qs}` : ""}`);
  },
  async downloadLogsZip(): Promise<void> {
    const conn = await getDaemonConnection();
    const res = await fetch(`http://${conn.host}:${conn.port}/api/v1/logs/export`, {
      headers: { Authorization: `Bearer ${conn.token}` },
    });
    if (!res.ok) throw new Error(`导出脱敏日志包失败: HTTP ${res.status}`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "sadou-logs.zip";
    a.click();
    URL.revokeObjectURL(url);
  },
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
  retryJob: (jobId: string, options?: { switch_to_immediate?: boolean }) =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/retry`, {
      method: "POST",
      body: options?.switch_to_immediate ? JSON.stringify({ switch_to_immediate: true }) : undefined,
    }),
  /** 开始检查：把最先填好的窗口放到最前面。 */
  listBlockedPosts: () => apiRequest<BlockedPost[]>("/api/v1/blocked-posts"),
  focusNextWaiting: () =>
    apiRequest<{ ok: boolean; job_id: string | null; waiting: string[] }>(
      "/api/v1/jobs/waiting/focus-next",
      { method: "POST" },
    ),
  focusJobWindow: (jobId: string) =>
    apiRequest<{ ok: boolean; job_id: string }>(`/api/v1/jobs/${jobId}/focus-window`, { method: "POST" }),
  confirmJobPublish: (jobId: string) =>
    apiRequest<{ ok: boolean; job_id: string }>(`/api/v1/jobs/${jobId}/confirm-publish`, { method: "POST" }),
  sendRiskFeedback: (jobId: string, signal: string, share: "always" | "once" | "never") =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/risk-feedback`, {
      method: "POST",
      body: JSON.stringify({ signal, share }),
    }),
  cancelJob: (jobId: string, reason = "用户从桌面端取消") =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/cancel`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  dismissJobAttention: (jobId: string, reason = "") =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/dismiss-attention`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  restoreJobAttention: (jobId: string) =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/restore-attention`, {
      method: "POST",
    }),
  bulkDismissJobAttention: (body: {
    job_ids?: string[];
    batch_ids?: string[];
    all_attention?: boolean;
    reason?: string;
  }) =>
    apiRequest<BulkDismissAttentionResponse>(`/api/v1/jobs/dismiss-attention`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  pauseJob: (jobId: string, reason = "用户暂停排期") =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/pause`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  resumeJob: (jobId: string) =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/resume`, {
      method: "POST",
    }),
  listJobEvidence: (jobId: string) =>
    apiRequest<JobEvidenceItem[]>(`/api/v1/jobs/${jobId}/evidence`),
  async uploadJobEvidence(
    jobId: string,
    opts: { file?: File | null; verification_status?: string; note?: string },
  ): Promise<PublishJob> {
    const conn = await getDaemonConnection();
    if (opts.file) {
      const params = new URLSearchParams();
      if (opts.verification_status) params.set("verification_status", opts.verification_status);
      if (opts.note) params.set("note", opts.note);
      const qs = params.toString() ? `?${params.toString()}` : "";
      const res = await fetch(`http://${conn.host}:${conn.port}/api/v1/jobs/${jobId}/evidence${qs}`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${conn.token}`,
          "X-File-Name": encodeURIComponent(opts.file.name),
          "Content-Type": "application/octet-stream",
        },
        body: opts.file,
      });
      if (!res.ok) {
        let detail = `HTTP ${res.status}`;
        try {
          const parsed = (await res.json()) as { detail?: string };
          if (parsed.detail) detail = parsed.detail;
        } catch {
          // ignore
        }
        throw new Error(detail);
      }
      return (await res.json()) as PublishJob;
    }
    return apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/evidence`, {
      method: "POST",
      body: JSON.stringify({
        verification_status: opts.verification_status || null,
        note: opts.note || "",
      }),
    });
  },
  verifyJob: (jobId: string) =>
    apiRequest<{
      job_id: string;
      platform: string;
      ok: boolean;
      status: string;
      message: string;
      work_url?: string | null;
    }>(`/api/v1/jobs/${jobId}/verify`, { method: "POST" }),
  publishDraftJob: (jobId: string) =>
    apiRequest<{
      job_id: string;
      platform: string;
      ok: boolean;
      status: string;
      message: string;
      work_url?: string | null;
    }>(`/api/v1/jobs/${jobId}/publish-draft`, { method: "POST" }),
  deleteJobWork: (jobId: string, permanent = false) =>
    apiRequest<{
      job_id: string;
      platform: string;
      ok: boolean;
      status: string;
      message: string;
      work_url?: string | null;
    }>(`/api/v1/jobs/${jobId}/delete-work`, {
      method: "POST",
      body: JSON.stringify({ permanent }),
    }),
  async getJobFailureSnapshots(
    jobId: string,
    signal?: AbortSignal,
  ): Promise<JobFailureSnapshotsResponse> {
    return apiRequest<JobFailureSnapshotsResponse>(
      `/api/v1/jobs/${encodeURIComponent(jobId)}/failure-snapshots`,
      { signal },
    );
  },
  async fetchFailureSnapshotBlobUrl(
    jobId: string,
    filename: string,
    signal?: AbortSignal,
  ): Promise<string | null> {
    if (!jobId || !filename) return null;
    try {
      const conn = await getDaemonConnection();
      const res = await fetch(
        `http://${conn.host}:${conn.port}/api/v1/jobs/${encodeURIComponent(jobId)}/failure-snapshots/${encodeURIComponent(filename)}`,
        {
          headers: { Authorization: `Bearer ${conn.token}` },
          signal,
        },
      );
      if (!res.ok) return null;
      const blob = await res.blob();
      if (signal?.aborted) return null;
      return URL.createObjectURL(blob);
    } catch {
      return null;
    }
  },
  async fetchMediaBlobUrl(path: string): Promise<string | null> {
    if (!path) return null;
    try {
      const conn = await getDaemonConnection();
      const res = await fetch(
        `http://${conn.host}:${conn.port}/api/v1/media/file?path=${encodeURIComponent(path)}`,
        { headers: { Authorization: `Bearer ${conn.token}` } },
      );
      if (!res.ok) return null;
      const blob = await res.blob();
      return URL.createObjectURL(blob);
    } catch {
      return null;
    }
  },
  async fetchVideoThumbBlobUrl(
    path: string,
    opts?: { at?: number; width?: number },
  ): Promise<string | null> {
    if (!path) return null;
    try {
      const conn = await getDaemonConnection();
      const qs = new URLSearchParams({ path });
      if (typeof opts?.at === "number" && Number.isFinite(opts.at)) {
        qs.set("at", String(Math.max(0, opts.at)));
      }
      if (typeof opts?.width === "number" && Number.isFinite(opts.width)) {
        qs.set("width", String(Math.max(160, Math.min(1280, Math.round(opts.width)))));
      }
      const res = await fetch(
        `http://${conn.host}:${conn.port}/api/v1/media/thumbnail?${qs.toString()}`,
        { headers: { Authorization: `Bearer ${conn.token}` } },
      );
      if (!res.ok) return null;
      const blob = await res.blob();
      return URL.createObjectURL(blob);
    } catch {
      return null;
    }
  },
  rescheduleJob: (
    jobId: string,
    body: { scheduled_at: string | null; publish_mode?: "automatic" | "scheduled" },
  ) =>
    apiRequest<PublishJob>(`/api/v1/jobs/${jobId}/reschedule`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  relinkBatchMedia: (
    batchId: string,
    body: { video_path: string; video_sha256?: string; target_job_id?: string },
  ) =>
    apiRequest<PublishBatch>(`/api/v1/batches/${batchId}/relink-media`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  reportJobTelemetry: (jobId: string, enableTelemetry = true) =>
    apiRequest<{
      reported: boolean;
      state: TelemetryStateResponse;
      preview: {
        publish_event: Record<string, unknown> | null;
        crash_event: Record<string, unknown> | null;
      };
    }>("/api/v1/telemetry/report-job", {
      method: "POST",
      body: JSON.stringify({ job_id: jobId, enable_telemetry: enableTelemetry }),
    }),
};
