import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import {
  ArrowDown,
  ArrowUp,
  Bell,
  BellOff,
  Check,
  ChevronDown,
  Copy,
  Download,
  ExternalLink,
  FileText,
  Film,
  Headphones,
  FolderOpen,
  Images,
  Loader2,
  Pause,
  Play,
  QrCode,
  RefreshCw,
  Send,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { AccountIdentity } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FailureSnapshotPanel } from "@/components/tasks/FailureSnapshotPanel";
import { formatLogMessage, stripAnsi } from "@/lib/logFormat";
import {
  CONTENT_TYPE_LABELS,
  PLATFORM_LABELS,
  type Account,
  type ContentType,
  type EngineManifest,
  type JobLogEntry,
  type PlatformPolicyItem,
  type PublishBatch,
  type PublishJob,
  type TelemetryStateResponse,
} from "@/lib/api";
import {
  effectivePublishMode,
  effectiveScheduleStrategy,
  explainJobError,
  formatBeijingTime,
  formatProgressPhase,
  humanStatusBadge,
  isJobAttention,
  isJobAttentionDismissed,
  isJobDismissibleAttention,
  isJobDraftSaved,
  isJobDryRun,
  scheduleStrategyLabel,
  summarizeBatch,
  type BatchSummary,
} from "@/components/tasks/taskStatus";

export type DrawerFilterTab = "all" | "attention" | "running" | "success";

function contentIcon(ct: ContentType) {
  if (ct === "image_note") return Images;
  if (ct === "article") return FileText;
  if (ct === "audio") return Headphones;
  return Film;
}

function publishModeText(summary: BatchSummary): string {
  switch (summary.publishModeKind) {
    case "scheduled":
      if (summary.scheduleStrategyKind === "platform") return "平台定时";
      if (summary.scheduleStrategyKind === "local") return "本机定时";
      if (summary.scheduleStrategyKind === "mixed") {
        return `混合定时（平台 ${summary.platformScheduledCount} · 本机 ${summary.localScheduledCount}）`;
      }
      return "定时发布";
    case "draft":
      return "平台草稿";
    case "mixed":
      if (summary.scheduleStrategyKind === "platform") return "混合方式（含平台定时）";
      if (summary.scheduleStrategyKind === "local") return "混合方式（含本机定时）";
      if (summary.scheduleStrategyKind === "mixed") {
        return `混合方式（平台定时 ${summary.platformScheduledCount} · 本机定时 ${summary.localScheduledCount}）`;
      }
      return "混合方式";
    default:
      return "立即发布";
  }
}

function jobSortRank(job: PublishJob): number {
  if (isJobAttentionDismissed(job)) return 7;
  if (job.status === "waiting_human") return 0;
  if (job.status === "unknown") return 1;
  if (job.status === "failed") return 2;
  if (isJobAttention(job)) return 3;
  if (job.status === "running" || job.status === "validating") return 4;
  if (job.status === "queued") return 5;
  if (job.status === "success") return 6;
  return 8;
}

export function BatchDetailDrawer({
  batch,
  currentIndex,
  totalCount,
  initialFilterTab = "all",
  accounts,
  groupNameMap,
  accountNameMap,
  policies,
  manifest,
  telemetryState,
  progressMap,
  latestJobLogMap,
  selectedJobId,
  onSelectJobId,
  showTechDetails,
  onToggleTechDetails,
  levelFilter,
  onLevelFilterChange,
  logs,
  loadingLogs,
  copied,
  onCopyLogs,
  onExportDiagnostic,
  actionBusy,
  openingBrowserJobId,
  disabledShortcuts = false,
  onClose,
  onStepBatch,
  onRetryFailedBatch,
  onReuseDryRun,
  onDeleteBatch,
  onRelinkPick,
  onReloginAndRetry,
  onRetryJob,
  onReportTelemetry,
  onOpenAccountBackend,
  onOpenResolve: _onOpenResolve,
  onPauseJob,
  onResumeJob,
  onCancelJob,
  onVerifyJob: _onVerifyJob,
  onOpenMarkDraft,
  onOpenDeleteWork,
  onDismissJobAttention,
  onRestoreJobAttention,
  onDismissBatchAttention,
}: {
  batch: PublishBatch | null;
  currentIndex: number;
  totalCount: number;
  initialFilterTab?: DrawerFilterTab;
  accounts: Account[];
  groupNameMap: Record<string, string>;
  accountNameMap: Record<string, string>;
  policies?: Record<string, PlatformPolicyItem>;
  manifest: EngineManifest | null;
  telemetryState?: TelemetryStateResponse | null;
  progressMap?: Record<string, { percent: number; phase: string; message?: string }>;
  latestJobLogMap?: Record<string, string>;
  selectedJobId: string | null;
  onSelectJobId: (jobId: string) => void;
  showTechDetails: boolean;
  onToggleTechDetails: () => void;
  levelFilter: string;
  onLevelFilterChange: (level: string) => void;
  logs: JobLogEntry[];
  loadingLogs: boolean;
  copied: boolean;
  onCopyLogs: () => void;
  onExportDiagnostic: () => void;
  actionBusy: boolean;
  openingBrowserJobId: string | null;
  disabledShortcuts?: boolean;
  onClose: () => void;
  onStepBatch: (delta: -1 | 1) => void;
  onRetryFailedBatch: (batch: PublishBatch) => void;
  onReuseDryRun?: (batch: PublishBatch) => void;
  onDeleteBatch: (batch: PublishBatch) => void;
  onRelinkPick: (target: { batchId: string; jobId: string; origSha: string; title: string }) => void;
  onReloginAndRetry: (job: PublishJob) => void;
  onRetryJob: (job: PublishJob, options?: { switch_to_immediate?: boolean }) => void;
  onReportTelemetry: (job: PublishJob) => void;
  onOpenAccountBackend: (job: PublishJob, targetUrl?: string) => void;
  onOpenResolve?: (job: PublishJob) => void;
  onPauseJob: (job: PublishJob) => void;
  onResumeJob: (job: PublishJob) => void;
  onCancelJob: (job: PublishJob) => void;
  onVerifyJob?: (job: PublishJob) => void;
  onOpenMarkDraft: (job: PublishJob) => void;
  onOpenDeleteWork: (job: PublishJob) => void;
  onDismissJobAttention?: (job: PublishJob) => void;
  onRestoreJobAttention?: (job: PublishJob) => void;
  onDismissBatchAttention?: (batch: PublishBatch) => void;
}) {
  const [filterTab, setFilterTab] = useState<DrawerFilterTab>(initialFilterTab);

  useEffect(() => {
    setFilterTab(initialFilterTab);
  }, [batch?.id, initialFilterTab]);

  useEffect(() => {
    if (!batch || disabledShortcuts) return;
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName;
      const isEditable =
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        tag === "SELECT" ||
        Boolean(target?.isContentEditable);
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      if (isEditable) return;
      if (e.key === "ArrowUp") {
        e.preventDefault();
        onStepBatch(-1);
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        onStepBatch(1);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [batch, disabledShortcuts, onClose, onStepBatch]);

  const summary = useMemo(
    () => (batch ? summarizeBatch(batch, policies) : null),
    [batch, policies],
  );

  const accountById = useMemo(
    () => Object.fromEntries(accounts.map((a) => [a.id, a])),
    [accounts],
  );

  const sortedFilteredJobs = useMemo(() => {
    if (!batch) return [];
    const list = batch.jobs.filter((job) => {
      if (filterTab === "attention") return isJobAttention(job);
      if (filterTab === "running") {
        return ["running", "validating", "queued"].includes(job.status);
      }
      if (filterTab === "success") {
        return job.status === "success" && !isJobAttention(job);
      }
      return true;
    });
    return [...list].sort((a, b) => jobSortRank(a) - jobSortRank(b));
  }, [batch, filterTab]);

  const selectedJob = useMemo(() => {
    if (!batch) return null;
    return batch.jobs.find((j) => j.id === selectedJobId) ?? batch.jobs[0] ?? null;
  }, [batch, selectedJobId]);

  const visibleLogs = useMemo(
    () => (levelFilter === "all" ? logs : logs.filter((e) => e.level.toLowerCase() === levelFilter)),
    [levelFilter, logs],
  );

  if (typeof document === "undefined") return null;

  const canPrev = currentIndex > 0;
  const canNext = currentIndex >= 0 && currentIndex < totalCount - 1;

  return createPortal(
    <AnimatePresence>
      {batch && summary && (
        <div className="fixed inset-0 z-40 flex justify-end">
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.16 }}
            onClick={onClose}
            className="absolute inset-0 bg-foreground/20 backdrop-blur-[1px]"
            aria-hidden="true"
          />
          <motion.aside
            role="dialog"
            aria-modal="true"
            aria-label="批次详情"
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", stiffness: 360, damping: 36 }}
            className="relative z-10 flex h-full w-[min(68vw,1120px)] min-w-[min(100vw,640px)] max-w-full flex-col border-l border-border bg-card shadow-2xl max-md:w-full max-md:min-w-0"
          >
            {/* Sticky Header */}
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border px-5 py-3.5">
              <div className="flex min-w-0 items-center gap-2.5">
                <h2 className="text-sm font-semibold text-foreground">批次详情</h2>
                <span className="truncate rounded border border-border bg-surface-subtle px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                  {batch.id}
                </span>
                <span className="hidden text-xs text-muted-foreground tabular-nums sm:inline">
                  创建于 {formatBeijingTime(batch.created_at)}
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                {totalCount > 0 && currentIndex >= 0 && (
                  <span className="mr-1 text-xs tabular-nums text-muted-foreground">
                    {currentIndex + 1} / {totalCount}
                  </span>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  disabled={!canPrev}
                  onClick={() => onStepBatch(-1)}
                  title="上一条批次 (↑)"
                  aria-label="上一条批次"
                  className="h-8 gap-1 px-2"
                >
                  <ArrowUp className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">上一条</span>
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={!canNext}
                  onClick={() => onStepBatch(1)}
                  title="下一条批次 (↓)"
                  aria-label="下一条批次"
                  className="h-8 gap-1 px-2"
                >
                  <ArrowDown className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">下一条</span>
                </Button>
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={onClose}
                  title="关闭 (Esc)"
                  aria-label="关闭批次详情"
                  className="ml-1 h-8 w-8"
                >
                  <X className="h-4 w-4" />
                </Button>
              </div>
            </div>

            {/* Scrollable Body */}
            <div className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain px-5 py-5">
              {/* Summary Card */}
              <div className="flex flex-wrap items-start justify-between gap-4 rounded-xl border border-border bg-surface-subtle/50 p-4">
                <div className="flex min-w-0 flex-1 items-start gap-3.5">
                  {(() => {
                    const ct = (batch.content_type || "video") as ContentType;
                    const Icon = contentIcon(ct);
                    const iconTone =
                      ct === "image_note"
                        ? "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20"
                        : ct === "article"
                          ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20"
                          : ct === "audio"
                            ? "bg-violet-500/10 text-violet-600 dark:text-violet-400 border-violet-500/20"
                            : "bg-sky-500/10 text-sky-600 dark:text-sky-400 border-sky-500/20";
                    return (
                      <div
                        className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border ${iconTone}`}
                      >
                        <Icon className="h-5 w-5" />
                      </div>
                    );
                  })()}
                  <div className="min-w-0 flex-1 space-y-2">
                    <div>
                      <h3 className="break-words text-base font-semibold leading-snug text-foreground">
                        {batch.title_hint || "未命名稿件"}
                      </h3>
                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
                        <span>{CONTENT_TYPE_LABELS[(batch.content_type || "video") as ContentType] ?? "视频"}</span>
                        <span>·</span>
                        <span>{publishModeText(summary)}</span>
                        {summary.scheduledPreview && (
                          <>
                            <span>·</span>
                            <span className="tabular-nums">计划 {formatBeijingTime(summary.scheduledPreview)}</span>
                          </>
                        )}
                        {batch.group_ids?.length > 0 && (
                          <>
                            <span>·</span>
                            <span>
                              {batch.group_ids.map((gid) => groupNameMap[gid] ?? gid).join("、")}
                            </span>
                          </>
                        )}
                        <span>·</span>
                        <span className="tabular-nums">共 {summary.total} 个账号任务</span>
                      </div>
                    </div>

                    {/* Decoupled Status Pills */}
                    <div className="flex flex-wrap items-center gap-1.5">
                      {summary.isDry && (
                        <Badge variant="secondary">模拟演练（未发送到平台）</Badge>
                      )}
                      {summary.ok > 0 && (
                        <Badge variant="success" className="tabular-nums">
                          已成功 {summary.ok}
                        </Badge>
                      )}
                      {summary.draftSaved > 0 && (
                        <Badge variant="secondary" className="tabular-nums">
                          草稿已保存 {summary.draftSaved}
                        </Badge>
                      )}
                      {summary.running > 0 && (
                        <Badge variant="info" className="tabular-nums">
                          执行中 {summary.running}
                        </Badge>
                      )}
                      {summary.waitingHuman > 0 && (
                        <Badge variant="warning" className="tabular-nums">
                          待扫码验证 {summary.waitingHuman}
                        </Badge>
                      )}
                      {summary.unknown > 0 && (
                        <Badge variant="warning" className="tabular-nums">
                          待人工核对 {summary.unknown}
                        </Badge>
                      )}
                      {summary.unconfirmed > 0 && (
                        <Badge variant="warning" className="tabular-nums">
                          待确认回执 {summary.unconfirmed}
                        </Badge>
                      )}
                      {summary.failed > 0 && (
                        <Badge variant="danger" className="tabular-nums">
                          失败 {summary.failed}
                        </Badge>
                      )}
                      {summary.queued > 0 && (
                        <Badge variant="outline" className="tabular-nums">
                          {summary.paused === summary.queued
                            ? `已暂停 ${summary.paused}`
                            : summary.paused > 0
                              ? `排队 ${summary.queued}（含暂停 ${summary.paused}）`
                              : `排队/待定时 ${summary.queued}`}
                        </Badge>
                      )}
                      {summary.cancelled > 0 && (
                        <Badge variant="secondary" className="tabular-nums">
                          已取消 {summary.cancelled}
                        </Badge>
                      )}
                      {summary.dismissed > 0 && (
                        <Badge variant="secondary" className="tabular-nums">
                          已忽略 {summary.dismissed}
                        </Badge>
                      )}
                    </div>
                  </div>
                </div>

                {/* Batch-level actions */}
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  {summary.failed > 0 && (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={actionBusy}
                      onClick={() => onRetryFailedBatch(batch)}
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                      一键补投失败账号
                    </Button>
                  )}
                  {summary.dismissibleAttention > 0 && onDismissBatchAttention && (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={actionBusy}
                      onClick={() => onDismissBatchAttention(batch)}
                    >
                      <BellOff className="h-3.5 w-3.5" />
                      忽略异常
                    </Button>
                  )}
                  {summary.isDry && onReuseDryRun && (
                    <Button size="sm" onClick={() => onReuseDryRun(batch)}>
                      <Send className="h-3.5 w-3.5" />
                      沿用这份稿件，去确认发布
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={actionBusy || !summary.canDelete}
                    title={
                      !summary.canDelete
                        ? "仍有等待中、执行中或待验证任务，请先取消或等待完成"
                        : "仅删除本机记录，不会删除平台已发作品"
                    }
                    onClick={() => onDeleteBatch(batch)}
                  >
                    <Trash2 className="h-3.5 w-3.5" />
                    删除记录
                  </Button>
                </div>
              </div>

              {/* Account Filter Tabs */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  {(
                    [
                      { key: "all", label: "全部", count: summary.total },
                      { key: "attention", label: "待处理", count: summary.attention },
                      { key: "running", label: "执行/排队", count: summary.running + summary.queued },
                      { key: "success", label: "已成功", count: summary.ok + summary.draftSaved },
                    ] as const
                  ).map((tab) => {
                    const active = filterTab === tab.key;
                    const isAtt = tab.key === "attention" && tab.count > 0;
                    return (
                      <button
                        key={tab.key}
                        type="button"
                        onClick={() => setFilterTab(tab.key)}
                        className={`rounded-full border px-3 py-1 text-xs font-medium tabular-nums transition-colors ${
                          active
                            ? isAtt
                              ? "border-amber-500 bg-amber-500 text-white"
                              : "border-primary bg-primary text-primary-foreground"
                            : isAtt
                              ? "border-amber-300 bg-amber-50/70 text-amber-800 hover:bg-amber-100/70 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200"
                              : "border-border bg-card text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        {tab.label} {tab.count}
                      </button>
                    );
                  })}
                </div>
                <span className="text-xs text-muted-foreground">
                  点击任意账号行可切换下方技术日志
                </span>
              </div>

              {/* Spacious Per-Account Detail Table */}
              <div className="overflow-x-auto rounded-xl border border-border">
                <table className="w-full min-w-[720px] text-left text-xs">
                  <thead className="border-b border-border bg-surface-subtle text-[11px] text-muted-foreground">
                    <tr>
                      <th className="min-w-[180px] px-3.5 py-2.5 font-medium">账号 / 平台</th>
                      <th className="min-w-[120px] px-3.5 py-2.5 font-medium">状态</th>
                      <th className="min-w-[240px] px-3.5 py-2.5 font-medium">进度 / 详细说明</th>
                      <th className="min-w-[210px] px-3.5 py-2.5 font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/70">
                    {sortedFilteredJobs.length === 0 ? (
                      <tr>
                        <td colSpan={4} className="py-10 text-center text-xs text-muted-foreground">
                          当前筛选条件下暂无账号任务
                        </td>
                      </tr>
                    ) : (
                      sortedFilteredJobs.map((job) => {
                        const schedStrategy = effectiveScheduleStrategy(job, batch, policies);
                        const badge = humanStatusBadge(
                          job,
                          batch.scheduled_at,
                          policies,
                          batch.content_type,
                        );
                        const isMissingFile =
                          job.status === "failed" &&
                          Boolean(job.error_detail) &&
                          /not found|不存在|找不到/i.test(job.error_detail || "");
                        const creatorUrl = manifest?.platforms?.[job.platform]?.creator_url;
                        const hasAccount = accounts.some((a) => a.id === job.account_id);
                        const isPendingDraftPublish =
                          isJobDraftSaved(job) &&
                          !Boolean(job.payload?.draft_publish_uncertain) &&
                          !Boolean(job.payload?.draft_publishing_in_progress);
                        const hasPrimaryBackendBtn =
                          hasAccount &&
                          (job.status === "unknown" ||
                            (job.status === "success" && !isJobDryRun(job)) ||
                            isPendingDraftPublish);
                        const activeRow = selectedJob?.id === job.id;
                        const isQueuedSched =
                          job.status === "queued" &&
                          effectivePublishMode(job, batch.scheduled_at) === "scheduled";

                        return (
                          <tr
                            key={job.id}
                            onClick={() => onSelectJobId(job.id)}
                            className={`cursor-pointer transition-colors ${
                              activeRow
                                ? "bg-primary/5 shadow-[inset_3px_0_0_var(--color-primary)]"
                                : "hover:bg-surface-subtle/50"
                            }`}
                          >
                            <td className="px-3.5 py-3 align-middle">
                              <AccountIdentity
                                account={accountById[job.account_id]}
                                accountId={job.account_id}
                                platform={job.platform}
                                displayName={accountNameMap[job.account_id] ?? job.account_id}
                                size="md"
                              />
                            </td>
                            <td className="px-3.5 py-3 align-middle">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <Badge variant={badge.variant}>{badge.label}</Badge>
                                {schedStrategy !== null && (
                                  <span
                                    title={
                                      schedStrategy === "platform"
                                        ? "平台定时：提交后立即上传至平台原生定时排期，平台确认后可关机"
                                        : "本机定时：保存在本机队列，到点后由本机自动上传（需保持软件运行）"
                                    }
                                    className={`inline-flex items-center rounded border px-1.5 py-0.5 text-[10px] font-medium leading-none ${
                                      schedStrategy === "platform"
                                        ? "border-sky-500/25 bg-sky-500/10 text-sky-700 dark:text-sky-300"
                                        : "border-amber-500/25 bg-amber-500/10 text-amber-700 dark:text-amber-300"
                                    }`}
                                  >
                                    {scheduleStrategyLabel(schedStrategy)}
                                  </span>
                                )}
                              </div>
                            </td>
                            <td className="px-3.5 py-3 align-middle text-xs text-muted-foreground">
                              {job.status === "unknown" ? (
                                "平台可能已收到该稿件，请先查作品列表后再决定是否重发。"
                              ) : job.status === "waiting_human" ? (
                                stripAnsi(job.error_detail || "等待扫码或人工安全验证完成...")
                              ) : job.status === "failed" ? (
                                explainJobError(job)
                              ) : job.status === "running" || job.status === "validating" ? (
                                (() => {
                                  const prog = progressMap?.[job.id];
                                  const pct = Math.max(
                                    5,
                                    Math.min(100, Math.round(prog?.percent ?? 10)),
                                  );
                                  const phaseLabel = prog
                                    ? formatProgressPhase(prog.phase, prog.message)
                                    : job.status === "validating"
                                      ? "正在校验发布参数..."
                                      : "正在启动发布流程...";
                                  const rawLiveLine = latestJobLogMap?.[job.id];
                                  const liveLine = rawLiveLine ? formatLogMessage(rawLiveLine) : "";
                                  return (
                                    <div className="space-y-1.5">
                                      <div className="flex items-center justify-between gap-2 text-[11px] font-medium text-foreground">
                                        <span className="truncate">{phaseLabel}</span>
                                        <span className="shrink-0 tabular-nums text-emerald-600 dark:text-emerald-400">
                                          {pct}%
                                        </span>
                                      </div>
                                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                                        <div
                                          className="h-full rounded-full bg-emerald-500 transition-all duration-300"
                                          style={{ width: `${pct}%` }}
                                        />
                                      </div>
                                      {liveLine && (
                                        <div
                                          className="truncate text-[11px] text-muted-foreground"
                                          title={liveLine}
                                        >
                                          {liveLine}
                                        </div>
                                      )}
                                    </div>
                                  );
                                })()
                              ) : job.status === "queued" ? (
                                (() => {
                                  const dueRaw = String(
                                    job.payload?.scheduled_at ?? batch.scheduled_at ?? "",
                                  ).trim();
                                  if (job.paused) {
                                    return dueRaw
                                      ? `已暂停 · 原定 ${formatBeijingTime(dueRaw)}`
                                      : "已暂停等待手动恢复";
                                  }
                                  if (!isQueuedSched) return "排队等待执行...";
                                  if (schedStrategy === "platform") {
                                    return dueRaw
                                      ? `待上传至平台排期 · 计划 ${formatBeijingTime(dueRaw)}`
                                      : "待上传至平台排期";
                                  }
                                  if (schedStrategy === "local") {
                                    return dueRaw
                                      ? `本机排队中 · 到点执行 ${formatBeijingTime(dueRaw)}`
                                      : "本机排队中 · 等待定时发布时间";
                                  }
                                  return dueRaw
                                    ? `排队中 · 定时于 ${formatBeijingTime(dueRaw)}`
                                    : "排队中 · 等待定时发布时间";
                                })()
                              ) : job.error_detail ? (
                                stripAnsi(job.error_detail)
                              ) : isJobDryRun(job) ? (
                                "仅模拟流程，未联网发布"
                              ) : job.status === "success" &&
                                effectivePublishMode(job, batch.scheduled_at) === "scheduled" ? (
                                (() => {
                                  const dueRaw = String(
                                    job.payload?.scheduled_at ?? batch.scheduled_at ?? "",
                                  ).trim();
                                  if (!dueRaw) {
                                    return `更新于 ${formatBeijingTime(job.updated_at)}`;
                                  }
                                  if (schedStrategy === "platform") {
                                    return `平台定时于 ${formatBeijingTime(dueRaw)}`;
                                  }
                                  if (schedStrategy === "local") {
                                    return `已按本机计划（${formatBeijingTime(dueRaw)}）执行发布`;
                                  }
                                  return `定时于 ${formatBeijingTime(dueRaw)}`;
                                })()
                              ) : (
                                `更新于 ${formatBeijingTime(job.updated_at)}`
                              )}
                            </td>
                            <td
                              className="px-3.5 py-3 align-middle"
                              onClick={(e) => e.stopPropagation()}
                            >
                              <div className="flex flex-wrap items-center gap-1.5">
                                {isMissingFile && (
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    disabled={actionBusy}
                                    onClick={() =>
                                      onRelinkPick({
                                        batchId: batch.id,
                                        jobId: job.id,
                                        origSha: batch.video_sha256 || "",
                                        title: String(
                                          job.payload?.title || batch.title_hint || "未命名稿件",
                                        ),
                                      })
                                    }
                                  >
                                    <FolderOpen className="h-3.5 w-3.5" />
                                    重新选择文件
                                  </Button>
                                )}
                                {job.status === "failed" && job.error_code === "auth_required" && (
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    disabled={actionBusy}
                                    onClick={() => onReloginAndRetry(job)}
                                  >
                                    <QrCode className="h-3.5 w-3.5" />
                                    重新登录并继续
                                  </Button>
                                )}
                                {job.status === "failed" &&
                                  job.error_code === "user_input" &&
                                  (job.payload?.publish_mode === "scheduled" ||
                                    /定时发布/.test(String(job.error_detail || ""))) && (
                                    <Button
                                      size="sm"
                                      disabled={actionBusy}
                                      onClick={() =>
                                        onRetryJob(job, { switch_to_immediate: true })
                                      }
                                    >
                                      <RefreshCw className="h-3.5 w-3.5" />
                                      改为立即发布并重投
                                    </Button>
                                  )}
                                {job.status === "failed" &&
                                  !isMissingFile &&
                                  job.error_code !== "auth_required" && (
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      disabled={actionBusy}
                                      onClick={() => onRetryJob(job)}
                                    >
                                      <RefreshCw className="h-3.5 w-3.5" />
                                      重新投稿
                                    </Button>
                                  )}
                                {job.status === "failed" &&
                                  job.error_code === "engine_bug" &&
                                  !isJobDryRun(job) &&
                                  telemetryState &&
                                  !telemetryState.settings.share_anonymous_telemetry && (
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      disabled={actionBusy}
                                      onClick={() => onReportTelemetry(job)}
                                    >
                                      <Sparkles className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
                                      开启共建并上报
                                    </Button>
                                  )}
                                {job.status === "unknown" && (
                                  <>
                                    {hasAccount ? (
                                      <Button
                                        size="sm"
                                        variant="outline"
                                        disabled={openingBrowserJobId === job.id}
                                        title="以当前账号登录态打开平台创作后台"
                                        onClick={() => onOpenAccountBackend(job)}
                                      >
                                        打开后台
                                        {openingBrowserJobId === job.id ? (
                                          <Loader2 className="h-3 w-3 animate-spin" />
                                        ) : (
                                          <ExternalLink className="h-3 w-3" />
                                        )}
                                      </Button>
                                    ) : (
                                      creatorUrl && (
                                        <a
                                          href={creatorUrl}
                                          target="_blank"
                                          rel="noreferrer"
                                          className="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium hover:bg-muted"
                                        >
                                          打开后台
                                          <ExternalLink className="h-3 w-3" />
                                        </a>
                                      )
                                    )}
                                  </>
                                )}
                                {job.status === "queued" && !isJobDryRun(job) && (
                                  job.paused ? (
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      disabled={actionBusy}
                                      onClick={() => onResumeJob(job)}
                                    >
                                      <Play className="h-3 w-3" />
                                      继续
                                    </Button>
                                  ) : (
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      disabled={actionBusy}
                                      onClick={() => onPauseJob(job)}
                                    >
                                      <Pause className="h-3 w-3" />
                                      暂停
                                    </Button>
                                  )
                                )}
                                {["queued", "running", "waiting_human"].includes(job.status) &&
                                  !job.clicked_publish && (
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      disabled={actionBusy}
                                      onClick={() => onCancelJob(job)}
                                    >
                                      取消任务
                                    </Button>
                                  )}
                                {job.status === "success" && !isJobDryRun(job) && (
                                  <>
                                    {!isPendingDraftPublish &&
                                      (hasAccount ? (
                                        <Button
                                          size="sm"
                                          variant="outline"
                                          disabled={openingBrowserJobId === job.id}
                                          title="以当前账号登录态打开平台创作后台"
                                          onClick={() => onOpenAccountBackend(job)}
                                        >
                                          打开后台
                                          {openingBrowserJobId === job.id ? (
                                            <Loader2 className="h-3 w-3 animate-spin" />
                                          ) : (
                                            <ExternalLink className="h-3 w-3" />
                                          )}
                                        </Button>
                                      ) : (
                                        creatorUrl && (
                                          <a
                                            href={creatorUrl}
                                            target="_blank"
                                            rel="noreferrer"
                                            className="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium hover:bg-muted"
                                          >
                                            打开后台
                                            <ExternalLink className="h-3 w-3" />
                                          </a>
                                        )
                                      ))}
                                    {isPendingDraftPublish && (
                                      <>
                                        {hasAccount ? (
                                          <Button
                                            size="sm"
                                            variant="outline"
                                            disabled={openingBrowserJobId === job.id}
                                            title="以当前账号登录态打开平台创作后台发布草稿"
                                            onClick={() => onOpenAccountBackend(job)}
                                          >
                                            前往后台发布
                                            {openingBrowserJobId === job.id ? (
                                              <Loader2 className="h-3 w-3 animate-spin" />
                                            ) : (
                                              <ExternalLink className="h-3 w-3" />
                                            )}
                                          </Button>
                                        ) : (
                                          creatorUrl && (
                                            <a
                                              href={creatorUrl}
                                              target="_blank"
                                              rel="noreferrer"
                                              className="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium hover:bg-muted"
                                            >
                                              前往后台发布
                                              <ExternalLink className="h-3 w-3" />
                                            </a>
                                          )
                                        )}
                                        <Button
                                          size="sm"
                                          variant="outline"
                                          disabled={actionBusy}
                                          onClick={() => onOpenMarkDraft(job)}
                                        >
                                          标记已发布
                                        </Button>
                                      </>
                                    )}
                                    {(job.work_url || job.work_id) &&
                                      policies?.[job.platform]?.supports_delete && (
                                        <Button
                                          size="sm"
                                          variant="ghost"
                                          aria-label="删除线上作品"
                                          className="text-muted-foreground hover:text-rose-600"
                                          onClick={() => onOpenDeleteWork(job)}
                                        >
                                          <Trash2 className="h-3.5 w-3.5" />
                                        </Button>
                                      )}
                                  </>
                                )}
                                {isJobDismissibleAttention(job) && onDismissJobAttention && (
                                  <Button
                                    size="sm"
                                    variant="ghost"
                                    disabled={actionBusy}
                                    title="忽略此异常提醒，不再计入任务中心角标"
                                    onClick={() => onDismissJobAttention(job)}
                                  >
                                    <BellOff className="h-3.5 w-3.5" />
                                    忽略
                                  </Button>
                                )}
                                {isJobAttentionDismissed(job) && onRestoreJobAttention && (
                                  <Button
                                    size="sm"
                                    variant="ghost"
                                    disabled={actionBusy}
                                    title="恢复异常提醒并重新计入待处理"
                                    onClick={() => onRestoreJobAttention(job)}
                                  >
                                    <Bell className="h-3.5 w-3.5" />
                                    恢复提醒
                                  </Button>
                                )}
                                {job.status !== "running" &&
                                  job.status !== "validating" &&
                                  hasAccount &&
                                  !hasPrimaryBackendBtn && (
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      disabled={openingBrowserJobId === job.id}
                                      title="以当前账号登录态打开平台创作后台"
                                      onClick={() => onOpenAccountBackend(job)}
                                    >
                                      打开后台
                                      {openingBrowserJobId === job.id ? (
                                        <Loader2 className="h-3 w-3 animate-spin" />
                                      ) : (
                                        <ExternalLink className="h-3 w-3" />
                                      )}
                                    </Button>
                                  )}
                              </div>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>

              {/* Collapsible Technical Details */}
              <div className="rounded-xl border border-border bg-surface-subtle/30">
                <button
                  type="button"
                  onClick={onToggleTechDetails}
                  className="flex w-full items-center justify-between px-4 py-3 text-xs font-medium text-muted-foreground hover:text-foreground"
                >
                  <span>
                    查看技术详情（
                    {selectedJob
                      ? `${PLATFORM_LABELS[selectedJob.platform] ?? selectedJob.platform} · ${selectedJob.id}`
                      : "未选任务"}
                    ）
                  </span>
                  <ChevronDown
                    className={`h-4 w-4 transition-transform ${showTechDetails ? "rotate-180" : ""}`}
                  />
                </button>
                {showTechDetails && selectedJob && (
                  <div className="space-y-3 border-t border-border p-4">
                    <FailureSnapshotPanel
                      jobId={selectedJob.id}
                      status={selectedJob.status}
                    />
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap gap-1.5">
                        {(
                          [
                            ["all", "全部"],
                            ["info", "信息"],
                            ["warning", "警告"],
                            ["error", "错误"],
                          ] as const
                        ).map(([k, l]) => (
                          <button
                            key={k}
                            type="button"
                            onClick={() => onLevelFilterChange(k)}
                            className={`rounded border px-2 py-0.5 text-[11px] ${
                              levelFilter === k
                                ? "border-foreground/40 bg-secondary font-medium"
                                : "border-border text-muted-foreground"
                            }`}
                          >
                            {l}
                          </button>
                        ))}
                      </div>
                      <div className="flex items-center gap-2">
                        <Button variant="outline" size="sm" onClick={onCopyLogs}>
                          {copied ? (
                            <Check className="h-3.5 w-3.5 text-emerald-600" />
                          ) : (
                            <Copy className="h-3.5 w-3.5" />
                          )}
                          {copied ? "已复制" : "复制日志"}
                        </Button>
                        <Button
                          variant="outline"
                          size="sm"
                          title="仅导出当前任务的脱敏诊断 JSON，不含账号 Cookie 与登录态"
                          onClick={onExportDiagnostic}
                        >
                          <Download className="h-3.5 w-3.5" />
                          导出任务诊断包
                        </Button>
                      </div>
                    </div>
                    <div className="max-h-80 space-y-1.5 overflow-y-auto rounded-lg border border-border bg-background p-3 font-mono text-xs">
                      {loadingLogs && logs.length === 0 ? (
                        <div className="py-6 text-center font-sans text-muted-foreground">
                          读取中...
                        </div>
                      ) : visibleLogs.length === 0 ? (
                        <div className="py-6 text-center font-sans text-muted-foreground">
                          暂无日志
                        </div>
                      ) : (
                        visibleLogs.map((entry) => {
                          const levelLower = entry.level.toLowerCase();
                          const levelClass =
                            levelLower === "error"
                              ? "font-medium text-destructive"
                              : levelLower === "warning"
                                ? "font-medium text-amber-600 dark:text-amber-400"
                                : "";
                          return (
                            <div
                              key={entry.id}
                              className="rounded border border-border/60 bg-card px-2.5 py-1.5"
                            >
                              <div className="flex justify-between text-[10px] text-muted-foreground">
                                <span>{formatBeijingTime(entry.ts)}</span>
                                <span className={`uppercase ${levelClass}`}>{entry.level}</span>
                              </div>
                              <div className="mt-0.5 whitespace-pre-wrap break-words">
                                {formatLogMessage(entry.message)}
                              </div>
                            </div>
                          );
                        })
                      )}
                    </div>
                  </div>
                )}
              </div>
            </div>

            {/* Sticky Footer */}
            <div className="flex shrink-0 items-center justify-between border-t border-border bg-surface-subtle/40 px-5 py-2.5 text-xs text-muted-foreground">
              <span>快捷键：↑ / ↓ 切换批次 · Esc 关闭</span>
              <Button variant="outline" size="sm" onClick={onClose}>
                关闭
              </Button>
            </div>
          </motion.aside>
        </div>
      )}
    </AnimatePresence>,
    document.body,
  );
}
