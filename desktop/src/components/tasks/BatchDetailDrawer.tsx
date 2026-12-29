import { ReadyToPublishBanner } from "@/components/tasks/ReadyToPublishBanner";
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import {
  Ban,
  ArrowDown,
  ArrowUp,
  Bell,
  BellOff,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  FolderOpen,
  Loader2,
  Pause,
  Play,
  QrCode,
  Send,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { OpenBackendButton } from "@/components/OpenBackendButton";
import { AccountIdentity } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FailureSnapshotPanel } from "@/components/tasks/FailureSnapshotPanel";
import { formatLogMessage } from "@/lib/logFormat";
import { MOTION_SPRINGS, MOTION_TRANSITIONS } from "@/lib/motion";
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
  describeJobDetailText,
  formatBeijingTime,
  formatBeijingTimestamp,
  formatProgressPhase,
  humanStatusBadge,
  isJobAttention,
  isJobAttentionDismissed,
  isJobDismissibleAttention,
  isJobDraftSaved,
  isJobDryRun,
  isJobRiskFailure,
  waitingKind,
  summarizeBatch,
  type BatchSummary,
} from "@/components/tasks/taskStatus";

const DRAWER_JOBS_PAGE_SIZE = 20;
// A short list needs no filter: accounts that need the user are sorted first.
const FILTER_MIN_JOBS = 8;

export type DrawerFilterTab = "all" | "attention" | "running" | "success";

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
  onRiskFeedback,
  onFocusWindow,
  onConfirmPublish,
  onOpenAccountBackend,
  onConfirmPublished,
  onConfirmNotPublished,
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
  onRiskFeedback: (job: PublishJob) => void;
  onFocusWindow: (job: PublishJob) => void;
  onConfirmPublish: (job: PublishJob) => void;
  onOpenAccountBackend: (job: PublishJob, targetUrl?: string) => void;
  onConfirmPublished: (job: PublishJob) => void;
  onConfirmNotPublished: (job: PublishJob) => void;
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
  const [jobsPage, setJobsPage] = useState(1);

  useEffect(() => {
    setFilterTab(initialFilterTab);
    setJobsPage(1);
  }, [batch?.id, initialFilterTab]);

  useEffect(() => {
    setJobsPage(1);
  }, [filterTab]);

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
      if (batch.jobs.length < FILTER_MIN_JOBS) return true;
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

  const jobsTotalPages = Math.max(1, Math.ceil(sortedFilteredJobs.length / DRAWER_JOBS_PAGE_SIZE));
  const safeJobsPage = Math.min(jobsPage, jobsTotalPages);
  const pagedFilteredJobs = useMemo(() => {
    if (sortedFilteredJobs.length <= DRAWER_JOBS_PAGE_SIZE) return sortedFilteredJobs;
    const start = (safeJobsPage - 1) * DRAWER_JOBS_PAGE_SIZE;
    return sortedFilteredJobs.slice(start, start + DRAWER_JOBS_PAGE_SIZE);
  }, [safeJobsPage, sortedFilteredJobs]);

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
            exit={{ opacity: 0, transition: MOTION_TRANSITIONS.exit }}
            transition={MOTION_TRANSITIONS.backdrop}
            onClick={onClose}
            className="absolute inset-0 bg-foreground/20 backdrop-blur-[1px]"
            aria-hidden="true"
          />
          <motion.aside
            role="dialog"
            aria-modal="true"
            aria-label="任务详情"
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%", transition: MOTION_TRANSITIONS.exit }}
            transition={MOTION_SPRINGS.drawer}
            className="relative z-10 flex h-full w-[min(68vw,1120px)] min-w-[min(100vw,640px)] max-w-full flex-col border-l border-border bg-card shadow-2xl max-md:w-full max-md:min-w-0"
          >
            {/* Sticky Header */}
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border px-5 py-3.5">
              <div className="flex min-w-0 items-center gap-2.5">
                <h2 className="truncate text-base font-semibold text-foreground">
                  {batch.title_hint || "未命名稿件"}
                </h2>
                {summary.isDry && <Badge variant="secondary">演练（未发送到平台）</Badge>}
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
                  title="上一条 (↑)"
                  aria-label="上一条"
                  className="h-8 gap-1 px-2"
                >
                  <ArrowUp className="h-3.5 w-3.5" />
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={!canNext}
                  onClick={() => onStepBatch(1)}
                  title="下一条 (↓)"
                  aria-label="下一条"
                  className="h-8 gap-1 px-2"
                >
                  <ArrowDown className="h-3.5 w-3.5" />
                </Button>
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={onClose}
                  title="关闭 (Esc)"
                  aria-label="关闭任务详情"
                  className="ml-1 h-8 w-8"
                >
                  <X className="h-4 w-4" />
                </Button>
              </div>
            </div>

            {/* Scrollable Body */}
            <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain px-5 py-4">
              {/* Summary Card */}
              <div className="flex flex-wrap items-center justify-between gap-4">
                <div className="flex min-w-0 flex-1 items-start gap-3.5">
                  <div className="min-w-0 flex-1 space-y-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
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
                        <span className="tabular-nums">{summary.total} 个账号</span>
                        <span>·</span>
                        <span className="tabular-nums">创建于 {formatBeijingTime(batch.created_at)}</span>
                      </div>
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
                      <Send className="h-3.5 w-3.5" />
                      失败的都重新发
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
                      不再提醒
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

              {!summary.isDry && (
                <ReadyToPublishBanner
                  batches={[batch]}
                  onChanged={() => {}}
                  onOpen={(_batchId, jobId) => {
                    if (jobId) onSelectJobId(jobId);
                  }}
                />
              )}

              {/* Account Filter Tabs */}
              {batch.jobs.length >= FILTER_MIN_JOBS && (
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  {(
                    [
                      { key: "all", label: "全部", count: summary.total },
                      { key: "attention", label: "等你处理", count: summary.attention },
                      { key: "running", label: "进行中", count: summary.running + summary.queued },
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
              </div>
              )}

              {/* Compact Per-Account Detail Table */}
              <div className="overflow-hidden rounded-xl border border-border">
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[580px] text-left text-xs">
                    <thead className="border-b border-border bg-surface-subtle text-[11px] text-muted-foreground">
                      <tr>
                        <th className="min-w-[160px] px-3 py-2 font-medium">账号 / 平台</th>
                        <th className="w-[104px] whitespace-nowrap px-3 py-2 font-medium">状态</th>
                        <th className="min-w-[150px] px-3 py-2 font-medium">进度 / 说明</th>
                        <th className="w-[1%] whitespace-nowrap px-3 py-2 font-medium">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/70">
                      {pagedFilteredJobs.length === 0 ? (
                        <tr>
                          <td colSpan={4} className="py-10 text-center text-xs text-muted-foreground">
                            当前筛选条件下暂无账号任务
                          </td>
                        </tr>
                      ) : (
                        pagedFilteredJobs.map((job) => {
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
                          const waiting = waitingKind(job);
                          const hasPrimaryBackendBtn =
                            hasAccount &&
                            (job.status === "unknown" ||
                              (job.status === "success" && !isJobDryRun(job)) ||
                              isPendingDraftPublish);
                          const activeRow = showTechDetails && selectedJob?.id === job.id;

                          return (
                            <tr
                              key={job.id}
                              onClick={() => onSelectJobId(job.id)}
                              className={`group cursor-pointer transition-colors ${
                                activeRow
                                  ? "bg-primary/5 shadow-[inset_3px_0_0_var(--color-primary)]"
                                  : "hover:bg-surface-subtle/50"
                              }`}
                            >
                              <td className="px-3 py-2 align-middle">
                                <AccountIdentity
                                  account={accountById[job.account_id]}
                                  accountId={job.account_id}
                                  platform={job.platform}
                                  displayName={accountNameMap[job.account_id] ?? job.account_id}
                                  size="sm"
                                />
                              </td>
                              <td className="whitespace-nowrap px-3 py-2 align-middle">
                                <Badge variant={badge.variant} title={badge.title}>
                                  {badge.label}
                                </Badge>
                              </td>
                              <td className="px-3 py-2 align-middle text-xs text-muted-foreground">
                                {job.status === "running" || job.status === "validating" ? (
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
                                ) : (
                                  <span className="tabular-nums">
                                    {describeJobDetailText(job, batch, policies)}
                                  </span>
                                )}
                              </td>
                              <td
                                className="whitespace-nowrap px-3 py-2 align-middle"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <div className="flex items-center gap-1.5">
                                  {waiting === "confirm" ? (
                                    <Button
                                      size="sm"
                                      className="h-7 whitespace-nowrap px-2 text-[11px]"
                                      disabled={actionBusy}
                                      onClick={() => onConfirmPublish(job)}
                                    >
                                      <Send className="h-3 w-3" />
                                      确认发布
                                    </Button>
                                  ) : (
                                    waiting && (
                                      <Button
                                        size="sm"
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
                                        onClick={() => onFocusWindow(job)}
                                      >
                                        {waiting === "publish" && <Send className="h-3 w-3" />}
                                        {waiting === "publish" ? "去点发布" : "去验证"}
                                      </Button>
                                    )
                                  )}
                                  {isMissingFile && (
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      className="h-7 whitespace-nowrap px-2 text-[11px]"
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
                                      className="h-7 whitespace-nowrap px-2 text-[11px]"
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
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
                                        disabled={actionBusy}
                                        onClick={() =>
                                          onRetryJob(job, { switch_to_immediate: true })
                                        }
                                      >
                                        <Send className="h-3.5 w-3.5" />
                                        改为立即发布并重投
                                      </Button>
                                    )}
                                  {job.status === "failed" &&
                                    !isMissingFile &&
                                    job.error_code !== "auth_required" && (
                                      <Button
                                        size="sm"
                                        variant="outline"
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
                                        disabled={actionBusy}
                                        onClick={() => onRetryJob(job)}
                                      >
                                        <Send className="h-3.5 w-3.5" />
                                        重新发
                                      </Button>
                                    )}
                                  {job.status === "failed" &&
                                    (job.error_code === "engine_bug" || isJobRiskFailure(job)) &&
                                    !isJobDryRun(job) &&
                                    telemetryState &&
                                    !telemetryState.settings.share_anonymous_telemetry && (
                                      <Button
                                        size="sm"
                                        variant="outline"
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
                                        disabled={actionBusy}
                                        onClick={() => onReportTelemetry(job)}
                                      >
                                        <Sparkles className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
                                        帮我们改进
                                      </Button>
                                    )}
                                  {job.status === "unknown" && (
                                    <>
                                      {hasAccount ? (
                                        <Button
                                          size="sm"
                                          variant="outline"
                                          className="h-7 whitespace-nowrap px-2 text-[11px]"
                                          disabled={openingBrowserJobId === job.id}
                                          onClick={() => onOpenAccountBackend(job)}
                                        >
                                          去{PLATFORM_LABELS[job.platform] ?? "平台"}看看
                                          {openingBrowserJobId === job.id ? (
                                            <Loader2 className="h-3 w-3 animate-spin" />
                                          ) : (
                                            <ExternalLink className="h-3 w-3" />
                                          )}
                                        </Button>
                                      ) : (
                                        creatorUrl && (
                                          <OpenBackendButton href={creatorUrl} tooltip="打开创作后台" />
                                        )
                                      )}
                                      <Button
                                        size="sm"
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
                                        disabled={actionBusy}
                                        onClick={() => onConfirmPublished(job)}
                                      >
                                        <Check className="h-3 w-3" />
                                        已经发出去了
                                      </Button>
                                      <Button
                                        size="sm"
                                        variant="outline"
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
                                        disabled={actionBusy}
                                        onClick={() => onConfirmNotPublished(job)}
                                      >
                                        <Send className="h-3 w-3" />
                                        没有，重新发
                                      </Button>
                                    </>
                                  )}
                                  {job.status === "queued" && !isJobDryRun(job) && (
                                    job.paused ? (
                                      <Button
                                        size="sm"
                                        variant="outline"
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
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
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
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
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
                                        disabled={actionBusy}
                                        onClick={() => onCancelJob(job)}
                                      >
                                        <Ban className="h-3 w-3" />
                                        取消
                                      </Button>
                                    )}
                                  {job.status === "success" && !isJobDryRun(job) && (
                                    <>
                                      {job.work_url && hasAccount && (
                                        <Button
                                          size="sm"
                                          variant="outline"
                                          className="h-7 whitespace-nowrap px-2 text-[11px]"
                                          disabled={openingBrowserJobId === job.id}
                                          onClick={() => onOpenAccountBackend(job, job.work_url ?? undefined)}
                                        >
                                          看作品
                                        </Button>
                                      )}
                                      {!isPendingDraftPublish &&
                                        (hasAccount ? (
                                          <OpenBackendButton
                                            loading={openingBrowserJobId === job.id}
                                            tooltip="打开创作后台"
                                            onClick={() => onOpenAccountBackend(job)}
                                          />
                                        ) : (
                                          creatorUrl && (
                                            <OpenBackendButton
                                              href={creatorUrl}
                                              tooltip="打开创作后台"
                                            />
                                          )
                                        ))}
                                      {isPendingDraftPublish && (
                                        <>
                                          {hasAccount ? (
                                            <Button
                                              size="sm"
                                              variant="outline"
                                              className="h-7 whitespace-nowrap px-2 text-[11px]"
                                              disabled={openingBrowserJobId === job.id}
                                              title="以当前账号登录态打开平台创作后台发布草稿"
                                              onClick={() => onOpenAccountBackend(job)}
                                            >
                                              去检查并发布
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
                                                className="inline-flex h-7 items-center gap-1 whitespace-nowrap rounded-md border border-border bg-card px-2 text-[11px] font-medium hover:bg-muted"
                                              >
                                                去检查并发布
                                                <ExternalLink className="h-3 w-3" />
                                              </a>
                                            )
                                          )}
                                          <Button
                                            size="sm"
                                            variant="outline"
                                            className="h-7 whitespace-nowrap px-2 text-[11px]"
                                            disabled={actionBusy}
                                            onClick={() => onOpenMarkDraft(job)}
                                          >
                                            <Check className="h-3 w-3" />
                                            我已发布
                                          </Button>
                                        </>
                                      )}
                                      {(job.work_url || job.work_id) &&
                                        policies?.[job.platform]?.supports_delete && (
                                          <Button
                                            size="sm"
                                            variant="ghost"
                                            aria-label="删除线上作品"
                                            className="h-7 px-2 text-muted-foreground hover:text-rose-600"
                                            onClick={() => onOpenDeleteWork(job)}
                                          >
                                            <Trash2 className="h-3.5 w-3.5" />
                                          </Button>
                                        )}
                                    </>
                                  )}
                                  {job.status === "success" &&
                                    !isJobDryRun(job) &&
                                    !isPendingDraftPublish && (
                                      <Button
                                        size="sm"
                                        variant="ghost"
                                        className="h-7 whitespace-nowrap px-2 text-[11px]"
                                        disabled={actionBusy}
                                        onClick={() => onRiskFeedback(job)}
                                      >
                                        发完有问题？
                                      </Button>
                                    )}
                                  {isJobDismissibleAttention(job) && onDismissJobAttention && (
                                    <Button
                                      size="sm"
                                      variant="ghost"
                                      className="h-7 whitespace-nowrap px-2 text-[11px]"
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
                                      className="h-7 whitespace-nowrap px-2 text-[11px]"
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
                                    !waiting &&
                                    hasAccount &&
                                    !hasPrimaryBackendBtn && (
                                      <OpenBackendButton
                                        loading={openingBrowserJobId === job.id}
                                        tooltip="打开创作后台"
                                        onClick={() => onOpenAccountBackend(job)}
                                      />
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
                {sortedFilteredJobs.length > DRAWER_JOBS_PAGE_SIZE && (
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border bg-surface-subtle/40 px-3 py-2 text-xs text-muted-foreground">
                    <span className="tabular-nums">
                      共 {sortedFilteredJobs.length} 个账号，每页 {DRAWER_JOBS_PAGE_SIZE} 条
                    </span>
                    <div className="flex items-center gap-1.5 tabular-nums">
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-7 px-2"
                        disabled={safeJobsPage <= 1}
                        onClick={() => setJobsPage((p) => Math.max(1, p - 1))}
                        aria-label="上一页"
                      >
                        <ChevronLeft className="h-3.5 w-3.5" />
                      </Button>
                      <span className="min-w-[56px] text-center text-foreground">
                        {safeJobsPage} / {jobsTotalPages}
                      </span>
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-7 px-2"
                        disabled={safeJobsPage >= jobsTotalPages}
                        onClick={() => setJobsPage((p) => Math.min(jobsTotalPages, p + 1))}
                        aria-label="下一页"
                      >
                        <ChevronRight className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  </div>
                )}
              </div>

              {/* Collapsible Technical Details */}
              <div className="rounded-xl border border-border bg-surface-subtle/30">
                <button
                  type="button"
                  onClick={onToggleTechDetails}
                  className="flex w-full items-center justify-between px-4 py-3 text-xs font-medium text-muted-foreground hover:text-foreground"
                >
                  <span>遇到问题？</span>
                  <ChevronDown
                    className={`h-4 w-4 transition-transform ${showTechDetails ? "rotate-180" : ""}`}
                  />
                </button>
                {showTechDetails && selectedJob && (
                  <div className="space-y-3 border-t border-border p-4">
                    <p className="text-xs text-muted-foreground">
                      这里是「{accountNameMap[selectedJob.account_id] ?? selectedJob.account_id}」的运行记录
                      {batch.jobs.length > 1 ? "，点上面的账号可以切换" : ""}。反馈问题时，把它复制或导出发给开发者。
                    </p>
                    <p className="select-all break-all font-mono text-[11px] text-muted-foreground">
                      {batch.id} · {selectedJob.id}
                    </p>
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
                                <span>{formatBeijingTimestamp(entry.ts)}</span>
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

          </motion.aside>
        </div>
      )}
    </AnimatePresence>,
    document.body,
  );
}
