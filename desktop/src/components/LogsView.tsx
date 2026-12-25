import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { MOTION_SPRINGS, MOTION_TRANSITIONS } from "@/lib/motion";
import {
  BellOff,
  CalendarClock,
  ChevronLeft,
  ChevronRight,
  Clock,
  FileText,
  Film,
  Headphones,
  Images,
  RefreshCw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { CalendarView } from "@/components/CalendarView";
import { AccountIdentity, PlatformIcon } from "@/components/PlatformIcon";
import { AdaptivePlatformStrip } from "@/components/tasks/AdaptivePlatformStrip";
import {
  BatchDetailDrawer,
  type DrawerFilterTab,
} from "@/components/tasks/BatchDetailDrawer";
import {
  DATE_BUCKET_LABELS,
  DATE_BUCKET_ORDER,
  formatBeijingTime,
  formatBeijingTimestamp,
  formatCompactBeijingTime,
  formatProgressPhase,
  getDateBucket,
  isBatchDryRun,
  isJobActive,
  isJobAttention,
  isJobAttentionDismissed,
  isJobDismissibleAttention,
  isJobDryRun,
  summarizeBatch,
  type BatchSummary,
  type DateBucket,
} from "@/components/tasks/taskStatus";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { TabsBar } from "@/components/ui/tabs";
import { formatLogMessage } from "@/lib/logFormat";
import {
  CONTENT_TYPE_LABELS,
  PLATFORM_LABELS,
  matchesPlatformOrAccountSearch,
  sauApi,
  type Account,
  type AccountGroup,
  type ContentType,
  type EngineManifest,
  type JobLogEntry,
  type MediaFileInfo,
  type PlatformPolicyItem,
  type PublishBatch,
  type PublishJob,
  type TelemetryStateResponse,
} from "@/lib/api";

const TASKS_VIEW_MODE_STORAGE_KEY = "sau.tasksViewMode";

type LiveFilterKey = "running" | "queued" | "waiting_human" | "unknown" | "failed" | null;

function contentIcon(ct: ContentType) {
  if (ct === "image_note") return Images;
  if (ct === "article") return FileText;
  if (ct === "audio") return Headphones;
  return Film;
}

function contentIconTone(ct: ContentType): string {
  if (ct === "image_note") {
    return "bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20";
  }
  if (ct === "article") {
    return "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20";
  }
  if (ct === "audio") {
    return "bg-violet-500/10 text-violet-600 dark:text-violet-400 border-violet-500/20";
  }
  return "bg-sky-500/10 text-sky-600 dark:text-sky-400 border-sky-500/20";
}

function readInitialTasksViewMode(): "list" | "calendar" {
  try {
    const raw = localStorage.getItem(TASKS_VIEW_MODE_STORAGE_KEY);
    if (raw === "calendar" || raw === "list") return raw;
  } catch {
    // ignore storage errors
  }
  return "list";
}

function describeBatchPublishMode(s: BatchSummary): {
  label: string;
  title?: string;
  tone: "platform" | "local" | "mixed" | "neutral";
} {
  switch (s.publishModeKind) {
    case "scheduled":
      if (s.scheduleStrategyKind === "platform") {
        return {
          label: "平台定时",
          title: "提交后立即上传至平台原生定时排期，平台确认后可关机",
          tone: "platform",
        };
      }
      if (s.scheduleStrategyKind === "local") {
        return {
          label: "本机定时",
          title: "保存在本机队列，到点后由本机自动上传（需保持软件运行）",
          tone: "local",
        };
      }
      if (s.scheduleStrategyKind === "mixed") {
        return {
          label: "混合定时",
          title: `平台定时 ${s.platformScheduledCount} 个账号 · 本机定时 ${s.localScheduledCount} 个账号`,
          tone: "mixed",
        };
      }
      return { label: "定时发布", tone: "neutral" };
    case "draft":
      return { label: "平台草稿", tone: "neutral" };
    case "mixed":
      if (s.scheduleStrategyKind === "platform") {
        return {
          label: "混合 · 平台定时",
          title: "批次含多种发布方式（定时部分为平台定时）",
          tone: "platform",
        };
      }
      if (s.scheduleStrategyKind === "local") {
        return {
          label: "混合 · 本机定时",
          title: "批次含多种发布方式（定时部分为本机定时）",
          tone: "local",
        };
      }
      if (s.scheduleStrategyKind === "mixed") {
        return {
          label: "混合定时",
          title: `含平台定时 ${s.platformScheduledCount} · 本机定时 ${s.localScheduledCount}`,
          tone: "mixed",
        };
      }
      return { label: "混合", tone: "neutral" };
    default:
      return { label: "立即发布", tone: "neutral" };
  }
}

export function LogsView({
  batches,
  groups,
  accounts,
  policies,
  manifest,
  telemetryState,
  onTelemetryStateChange,
  devDryRunEnabled = false,
  initialBatchId,
  initialJobId,
  initialOnlyAttention = false,
  initialViewMode = null,
  onRefresh,
  onClearFocus,
  onReuseDryRun,
  onReloginAndRetry,
  progressMap,
  latestJobLogMap,
}: {
  batches: PublishBatch[];
  groups: AccountGroup[];
  accounts: Account[];
  policies?: Record<string, PlatformPolicyItem>;
  manifest: EngineManifest | null;
  telemetryState?: TelemetryStateResponse | null;
  onTelemetryStateChange?: (next: TelemetryStateResponse) => void;
  devDryRunEnabled?: boolean;
  initialBatchId: string | null;
  initialJobId: string | null;
  initialOnlyAttention?: boolean;
  initialViewMode?: "list" | "calendar" | null;
  onRefresh?: () => void;
  onClearFocus: () => void;
  onReuseDryRun?: (batch: PublishBatch) => void;
  onReloginAndRetry?: (accountId: string, jobId?: string) => void;
  progressMap?: Record<string, { percent: number; phase: string; message?: string }>;
  latestJobLogMap?: Record<string, string>;
}) {
  const [viewMode, setViewMode] = useState<"list" | "calendar">(() =>
    initialViewMode ?? readInitialTasksViewMode(),
  );
  const [recordScope, setRecordScope] = useState<"real" | "dry_run" | "all">("all");
  const [taskPhase, setTaskPhase] = useState<"all" | "active" | "attention" | "finished">(
    initialOnlyAttention ? "attention" : "all",
  );
  const [liveFilter, setLiveFilter] = useState<LiveFilterKey>(null);
  const [search, setSearch] = useState("");
  const [platformFilter, setPlatformFilter] = useState<string>("all");
  const [groupFilter, setGroupFilter] = useState<string>("all");
  const [typeFilter, setTypeFilter] = useState<string>("all");
  const [modeFilter, setModeFilter] = useState<string>("all");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);

  const [selectedBatchIds, setSelectedBatchIds] = useState<Set<string>>(() => new Set());
  const [drawerBatchId, setDrawerBatchId] = useState<string | null>(initialBatchId);
  const [drawerInitialTab, setDrawerInitialTab] = useState<DrawerFilterTab>("all");
  const [selectedJobId, setSelectedJobId] = useState<string | null>(initialJobId);

  const [notice, setNotice] = useState<string | null>(null);
  const [showTechDetails, setShowTechDetails] = useState(false);
  const [levelFilter, setLevelFilter] = useState<string>("all");
  const [logs, setLogs] = useState<JobLogEntry[]>([]);
  const [loadingLogs, setLoadingLogs] = useState(false);
  const lastLoadedJobIdRef = useRef<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [openingBrowserJobId, setOpeningBrowserJobId] = useState<string | null>(null);

  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [deletePermanent, setDeletePermanent] = useState(false);
  const [resolveTarget, setResolveTarget] = useState<PublishJob | null>(null);
  const [resolveUrl, setResolveUrl] = useState("");
  const [resolveNote, setResolveNote] = useState("");
  const [markDraftTarget, setMarkDraftTarget] = useState<PublishJob | null>(null);
  const [markDraftUrl, setMarkDraftUrl] = useState("");

  const relinkFileInputRef = useRef<HTMLInputElement | null>(null);
  const [relinkTarget, setRelinkTarget] = useState<{
    batchId: string;
    jobId: string;
    origSha: string;
    title: string;
  } | null>(null);
  const [showCleanupDialog, setShowCleanupDialog] = useState(false);
  const [showCleanup7DaysConfirm, setShowCleanup7DaysConfirm] = useState(false);
  const [cleanupBusy, setCleanupBusy] = useState(false);
  const [deleteTargetBatch, setDeleteTargetBatch] = useState<PublishBatch | null>(null);
  const [confirmBulkDeleteIds, setConfirmBulkDeleteIds] = useState<string[] | null>(null);
  const [confirmDismissAllOpen, setConfirmDismissAllOpen] = useState(false);
  const [pendingRelinkConfirm, setPendingRelinkConfirm] = useState<{
    batchId: string;
    jobId: string;
    info: MediaFileInfo;
    title: string;
  } | null>(null);

  const accountById = useMemo(
    () => Object.fromEntries(accounts.map((a) => [a.id, a])),
    [accounts],
  );

  const accountNameMap = useMemo(() => {
    const m: Record<string, string> = {};
    accounts.forEach((a) => {
      m[a.id] = a.display_name;
    });
    return m;
  }, [accounts]);

  const groupNameMap = useMemo(() => {
    const m: Record<string, string> = {};
    groups.forEach((g) => {
      m[g.id] = g.name;
    });
    return m;
  }, [groups]);

  const accountGroupIdsMap = useMemo(() => {
    const m: Record<string, Set<string>> = {};
    accounts.forEach((a) => {
      const s = new Set<string>(a.group_ids || []);
      if (a.group_id) s.add(a.group_id);
      m[a.id] = s;
    });
    return m;
  }, [accounts]);

  const realCount = useMemo(() => batches.filter((b) => !isBatchDryRun(b)).length, [batches]);
  const dryCount = useMemo(() => batches.filter((b) => isBatchDryRun(b)).length, [batches]);

  const summaryMap = useMemo(() => {
    const m = new Map<string, BatchSummary>();
    for (const b of batches) {
      m.set(b.id, summarizeBatch(b, policies));
    }
    return m;
  }, [batches, policies]);

  const scopedBatches = useMemo(() => {
    return batches.filter((b) => {
      const isDry = summaryMap.get(b.id)?.isDry ?? isBatchDryRun(b);
      if (recordScope === "real" && isDry) return false;
      if (recordScope === "dry_run" && !isDry) return false;
      return true;
    });
  }, [batches, recordScope, summaryMap]);

  const liveCounts = useMemo(() => {
    let running = 0;
    let queued = 0;
    let waitingHuman = 0;
    let unknown = 0;
    let failed = 0;
    let activeBatches = 0;
    let attentionJobs = 0;
    let dismissibleAttentionJobs = 0;
    let finishedBatches = 0;

    for (const b of scopedBatches) {
      const s = summaryMap.get(b.id)!;
      running += s.running;
      queued += s.queued;
      if (!s.isDry) {
        waitingHuman += s.waitingHuman;
        unknown += s.unknown;
        failed += s.failed;
        attentionJobs += s.attention;
        dismissibleAttentionJobs += s.dismissibleAttention;
      }
      if (s.isActive) activeBatches += 1;
      if (s.isFinished) finishedBatches += 1;
    }

    return {
      running,
      queued,
      waitingHuman,
      unknown,
      failed,
      activeBatches,
      attentionJobs,
      dismissibleAttentionJobs,
      finishedBatches,
    };
  }, [scopedBatches, summaryMap]);

  const availablePlatforms = useMemo(() => {
    const set = new Set<string>();
    for (const a of accounts) {
      if (a.platform) set.add(a.platform);
    }
    for (const b of batches) {
      for (const j of b.jobs) {
        if (j.platform) set.add(j.platform);
      }
    }
    return Array.from(set).sort((a, b) =>
      (PLATFORM_LABELS[a] ?? a).localeCompare(PLATFORM_LABELS[b] ?? b, "zh-CN"),
    );
  }, [accounts, batches]);

  const filteredBatches = useMemo(() => {
    const q = search.trim();
    return scopedBatches.filter((b) => {
      const s = summaryMap.get(b.id)!;

      if (liveFilter === "running" && s.running === 0) return false;
      if (liveFilter === "queued" && s.queued === 0) return false;
      if (liveFilter === "waiting_human" && (s.isDry || s.waitingHuman === 0)) return false;
      if (liveFilter === "unknown" && (s.isDry || s.unknown === 0)) return false;
      if (liveFilter === "failed" && (s.isDry || s.failed === 0)) return false;

      if (taskPhase === "active" && !s.isActive) return false;
      if (taskPhase === "attention" && !s.isAttention) return false;
      if (taskPhase === "finished" && !s.isFinished) return false;

      const ct = b.content_type || "video";
      if (typeFilter !== "all" && ct !== typeFilter) return false;

      if (modeFilter !== "all") {
        if (modeFilter === "scheduled" && s.publishModeKind !== "scheduled" && s.publishModeKind !== "mixed") {
          return false;
        }
        if (modeFilter === "scheduled_platform" && s.platformScheduledCount === 0) return false;
        if (modeFilter === "scheduled_local" && s.localScheduledCount === 0) return false;
        if (modeFilter === "automatic" && s.publishModeKind !== "automatic") return false;
        if (modeFilter === "draft" && s.publishModeKind !== "draft") return false;
      }

      if (platformFilter !== "all" && !b.jobs.some((j) => j.platform === platformFilter)) {
        return false;
      }

      if (groupFilter !== "all") {
        const batchMatches = b.group_ids?.includes(groupFilter);
        const jobMatches = b.jobs.some((j) => accountGroupIdsMap[j.account_id]?.has(groupFilter));
        if (!batchMatches && !jobMatches) return false;
      }

      if (q) {
        const batchMatched = matchesPlatformOrAccountSearch(q, { title: b.title_hint, id: b.id });
        const anyJobMatched = b.jobs.some((j) =>
          matchesPlatformOrAccountSearch(q, {
            platform: j.platform,
            accountName: accountNameMap[j.account_id] ?? j.account_id,
            title: String(j.payload?.title ?? ""),
            id: j.id,
          }),
        );
        if (!batchMatched && !anyJobMatched) return false;
      }
      return true;
    });
  }, [
    accountGroupIdsMap,
    accountNameMap,
    groupFilter,
    liveFilter,
    modeFilter,
    platformFilter,
    scopedBatches,
    search,
    summaryMap,
    taskPhase,
    typeFilter,
  ]);

  const totalFilteredJobs = useMemo(
    () => filteredBatches.reduce((sum, b) => sum + b.jobs.length, 0),
    [filteredBatches],
  );

  const totalPages = Math.max(1, Math.ceil(filteredBatches.length / pageSize));
  const safePage = Math.min(page, totalPages);

  const pagedBatches = useMemo(() => {
    const start = (safePage - 1) * pageSize;
    return filteredBatches.slice(start, start + pageSize);
  }, [filteredBatches, pageSize, safePage]);

  const dateGroups = useMemo(() => {
    const now = new Date();
    const map: Record<DateBucket, PublishBatch[]> = {
      today: [],
      yesterday: [],
      earlier: [],
    };
    for (const b of pagedBatches) {
      map[getDateBucket(b.created_at, now)].push(b);
    }
    return DATE_BUCKET_ORDER.map((bucket) => ({
      bucket,
      label: DATE_BUCKET_LABELS[bucket],
      items: map[bucket],
    })).filter((g) => g.items.length > 0);
  }, [pagedBatches]);

  const hasExtraFilters =
    Boolean(search.trim()) ||
    platformFilter !== "all" ||
    groupFilter !== "all" ||
    typeFilter !== "all" ||
    modeFilter !== "all" ||
    liveFilter !== null;

  const clearAllFilters = () => {
    setSearch("");
    setPlatformFilter("all");
    setGroupFilter("all");
    setTypeFilter("all");
    setModeFilter("all");
    setLiveFilter(null);
    setTaskPhase("all");
    setPage(1);
  };

  useEffect(() => {
    setPage(1);
  }, [recordScope, taskPhase, liveFilter, search, platformFilter, groupFilter, typeFilter, modeFilter, pageSize]);

  useEffect(() => {
    try {
      localStorage.setItem(TASKS_VIEW_MODE_STORAGE_KEY, viewMode);
    } catch {
      // ignore storage errors
    }
  }, [viewMode]);

  // Prune stale selections when batches change
  useEffect(() => {
    const existing = new Set(batches.map((b) => b.id));
    setSelectedBatchIds((prev) => {
      let changed = false;
      const next = new Set<string>();
      for (const id of prev) {
        if (existing.has(id)) next.add(id);
        else changed = true;
      }
      return changed ? next : prev;
    });
  }, [batches]);

  useEffect(() => {
    if (initialOnlyAttention) {
      setViewMode("list");
      setRecordScope((prev) => (prev === "dry_run" ? "all" : prev));
      setTaskPhase("attention");
      onClearFocus();
      return;
    }
    if (initialViewMode) {
      setViewMode(initialViewMode);
      onClearFocus();
    }
  }, [initialOnlyAttention, initialViewMode, onClearFocus]);

  useEffect(() => {
    if (initialJobId) {
      setViewMode("list");
      const owner = batches.find((b) => b.jobs.some((j) => j.id === initialJobId));
      if (owner) {
        setDrawerBatchId(owner.id);
        setDrawerInitialTab("all");
      }
      setSelectedJobId(initialJobId);
      onClearFocus();
      return;
    }
    if (initialBatchId) {
      setViewMode("list");
      setDrawerBatchId(initialBatchId);
      setDrawerInitialTab("all");
      const found = batches.find((b) => b.id === initialBatchId);
      if (found?.jobs[0]) setSelectedJobId(found.jobs[0].id);
      onClearFocus();
    }
  }, [batches, initialBatchId, initialJobId, onClearFocus]);

  const drawerBatch = useMemo(
    () => (drawerBatchId ? batches.find((b) => b.id === drawerBatchId) ?? null : null),
    [batches, drawerBatchId],
  );

  const drawerIndex = useMemo(
    () => (drawerBatchId ? filteredBatches.findIndex((b) => b.id === drawerBatchId) : -1),
    [drawerBatchId, filteredBatches],
  );

  const selectedJob = useMemo(() => {
    if (!drawerBatch) return null;
    return drawerBatch.jobs.find((j) => j.id === selectedJobId) ?? drawerBatch.jobs[0] ?? null;
  }, [drawerBatch, selectedJobId]);

  const openDrawer = useCallback(
    (batch: PublishBatch, tab: DrawerFilterTab = "all", focusJobId?: string) => {
      setDrawerBatchId(batch.id);
      setDrawerInitialTab(tab);
      const preferredJob =
        (focusJobId ? batch.jobs.find((j) => j.id === focusJobId) : undefined) ??
        (tab === "attention"
          ? batch.jobs.find((j) => isJobAttention(j))
          : undefined) ??
        batch.jobs[0];
      if (preferredJob) setSelectedJobId(preferredJob.id);
    },
    [],
  );

  const closeDrawer = useCallback(() => {
    setDrawerBatchId(null);
  }, []);

  const stepDrawerBatch = useCallback(
    (delta: -1 | 1) => {
      if (drawerIndex < 0) return;
      const target = filteredBatches[drawerIndex + delta];
      if (!target) return;
      setDrawerBatchId(target.id);
      setDrawerInitialTab("all");
      if (target.jobs[0]) setSelectedJobId(target.jobs[0].id);
    },
    [drawerIndex, filteredBatches],
  );

  useEffect(() => {
    if (!showTechDetails || !drawerBatch || !selectedJob?.id) return;
    let active = true;
    const isJobSwitch = lastLoadedJobIdRef.current !== selectedJob.id;
    lastLoadedJobIdRef.current = selectedJob.id;
    if (isJobSwitch) {
      setLogs([]);
      setLoadingLogs(true);
    }
    sauApi
      .getJobLogs(selectedJob.id)
      .then((entries) => {
        if (active) setLogs(entries);
      })
      .finally(() => {
        if (active && isJobSwitch) setLoadingLogs(false);
      });
    return () => {
      active = false;
    };
  }, [
    drawerBatch,
    selectedJob?.id,
    showTechDetails,
    selectedJob?.status === "running" && selectedJob?.id ? latestJobLogMap?.[selectedJob.id] : "",
  ]);

  const visibleLogs = useMemo(
    () => (levelFilter === "all" ? logs : logs.filter((e) => e.level.toLowerCase() === levelFilter)),
    [levelFilter, logs],
  );

  const handleCopyLogs = async () => {
    const text = visibleLogs
      .map(
        (entry) =>
          `[${formatBeijingTimestamp(entry.ts)}] [${entry.level.toUpperCase()}] ${formatLogMessage(entry.message)}`,
      )
      .join("\n");
    await navigator.clipboard.writeText(text || "暂无日志");
    setCopied(true);
    setTimeout(() => setCopied(false), 1600);
  };

  const handleExportJobDiagnostic = async () => {
    if (!selectedJob) return;
    const bundle = await sauApi.exportDiagnostic(selectedJob.id);
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `sadou-diagnostic-${selectedJob.id}.json`;
    a.click();
    URL.revokeObjectURL(url);
    setNotice("已导出当前任务脱敏诊断包");
  };

  const executeRelinkAndRetry = async (target: {
    batchId: string;
    jobId: string;
    info: MediaFileInfo;
  }) => {
    await sauApi.relinkBatchMedia(target.batchId, {
      video_path: target.info.path,
      video_sha256: target.info.sha256,
      target_job_id: target.jobId,
    });
    await sauApi.retryJob(target.jobId);
    setNotice(`已重新关联文件「${target.info.filename}」并重新提交`);
    onRefresh?.();
  };

  const handleRelinkChosen = async (file: File) => {
    if (!relinkTarget) return;
    setActionBusy(true);
    try {
      const info = await sauApi.intakeMediaFile(file);
      if (relinkTarget.origSha && info.sha256 !== relinkTarget.origSha) {
        setPendingRelinkConfirm({
          batchId: relinkTarget.batchId,
          jobId: relinkTarget.jobId,
          info,
          title: relinkTarget.title,
        });
        return;
      }
      await executeRelinkAndRetry({
        batchId: relinkTarget.batchId,
        jobId: relinkTarget.jobId,
        info,
      });
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setRelinkTarget(null);
      setActionBusy(false);
    }
  };

  const handleRelinkPick = async (target: {
    batchId: string;
    jobId: string;
    origSha: string;
    title: string;
  }) => {
    setRelinkTarget(target);
    try {
      const res = await sauApi.pickLocalFiles({
        multiple: false,
        title: "重新定位原视频文件",
        extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi"],
      });
      if (!res.supported) {
        relinkFileInputRef.current?.click();
        return;
      }
      if (res.cancelled || res.paths.length === 0) {
        setRelinkTarget(null);
        return;
      }
      setActionBusy(true);
      const info = await sauApi.inspectLocalMedia(res.paths[0]);
      if (target.origSha && info.sha256 !== target.origSha) {
        setPendingRelinkConfirm({
          batchId: target.batchId,
          jobId: target.jobId,
          info,
          title: target.title,
        });
        return;
      }
      await executeRelinkAndRetry({
        batchId: target.batchId,
        jobId: target.jobId,
        info,
      });
      setRelinkTarget(null);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
      setRelinkTarget(null);
    } finally {
      setActionBusy(false);
    }
  };

  const handleOpenAccountBackend = async (job: PublishJob, targetUrl?: string) => {
    setOpeningBrowserJobId(job.id);
    try {
      const res = await sauApi.openAccountBrowser(job.account_id, targetUrl);
      setNotice(res.message);
    } catch (err) {
      setNotice(`进入创作后台失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setOpeningBrowserJobId((curr) => (curr === job.id ? null : curr));
    }
  };

  const handleBulkCleanup = async (
    scope: "dry_run" | "older_than_days" | "finished",
    olderThanDays?: number,
  ) => {
    setCleanupBusy(true);
    try {
      const res = await sauApi.cleanupBatches({
        scope,
        older_than_days: olderThanDays,
        include_unknown: false,
      });
      const extra: string[] = [];
      if (res.skipped_active > 0) extra.push(`保留进行中/定时 ${res.skipped_active} 条`);
      if (res.skipped_unknown > 0) extra.push(`保留待核对 ${res.skipped_unknown} 条`);
      setNotice(
        `已清理 ${res.deleted_batches} 条历史任务（${res.deleted_jobs} 个子任务）` +
          (extra.length > 0 ? `；${extra.join("，")}` : ""),
      );
      setShowCleanupDialog(false);
      setShowCleanup7DaysConfirm(false);
      onRefresh?.();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setCleanupBusy(false);
    }
  };

  const cleanupStats = useMemo(() => {
    const cutoffMs = Date.now() - 7 * 86400_000;
    let dry = 0;
    let oldFinishedCount = 0;
    let finishedCount = 0;
    let activeCount = 0;
    let unknownCount = 0;
    for (const b of batches) {
      const jobs = b.jobs || [];
      if (jobs.some((j) => isJobActive(j))) {
        activeCount += 1;
        continue;
      }
      if (jobs.some((j) => j.status === "unknown")) {
        unknownCount += 1;
        continue;
      }
      finishedCount += 1;
      if (isBatchDryRun(b)) dry += 1;
      const latestMs = Math.max(
        Date.parse(b.created_at || "") || 0,
        ...jobs.map((j) => Date.parse(j.updated_at || "") || 0),
      );
      if (latestMs > 0 && latestMs <= cutoffMs) oldFinishedCount += 1;
    }
    return { dryCount: dry, oldFinishedCount, finishedCount, activeCount, unknownCount };
  }, [batches]);

  // Multi-select batch action calculations (scoped cleanly to platformFilter)
  const selectionStats = useMemo(() => {
    const selectedBatches = batches.filter((b) => selectedBatchIds.has(b.id));
    const deletableBatchIds: string[] = [];
    let skippedActiveBatches = 0;
    let unknownBatches = 0;
    const retryableFailedJobs: PublishJob[] = [];
    const dismissibleBatchIdSet = new Set<string>();
    let dismissibleAttentionJobCount = 0;
    let skippedProtectedJobs = 0;
    let skippedSuccessJobs = 0;

    for (const b of selectedBatches) {
      const s = summaryMap.get(b.id) ?? summarizeBatch(b, policies);
      if (s.canDelete) {
        deletableBatchIds.push(b.id);
        if (b.jobs.some((j) => j.status === "unknown")) unknownBatches += 1;
      } else {
        skippedActiveBatches += 1;
      }
      for (const j of b.jobs) {
        if (platformFilter !== "all" && j.platform !== platformFilter) continue;
        if (isJobDismissibleAttention(j)) {
          dismissibleAttentionJobCount += 1;
          dismissibleBatchIdSet.add(b.id);
        }
        if (j.status === "failed" && !isJobDryRun(j) && !isJobAttentionDismissed(j)) {
          retryableFailedJobs.push(j);
        } else if (["unknown", "waiting_human", "running", "validating"].includes(j.status)) {
          skippedProtectedJobs += 1;
        } else if (j.status === "success") {
          skippedSuccessJobs += 1;
        }
      }
    }

    return {
      selectedCount: selectedBatches.length,
      deletableBatchIds,
      skippedActiveBatches,
      unknownBatches,
      retryableFailedJobs,
      dismissibleBatchIds: Array.from(dismissibleBatchIdSet),
      dismissibleAttentionJobCount,
      skippedProtectedJobs,
      skippedSuccessJobs,
    };
  }, [batches, platformFilter, selectedBatchIds, summaryMap]);

  const bulkDeleteModalStats = useMemo(() => {
    if (!confirmBulkDeleteIds) return null;
    const idSet = new Set(confirmBulkDeleteIds);
    let jobsCount = 0;
    let hasUnknown = false;
    for (const b of batches) {
      if (!idSet.has(b.id)) continue;
      jobsCount += b.jobs.length;
      if (b.jobs.some((j) => j.status === "unknown")) hasUnknown = true;
    }
    return {
      batchCount: confirmBulkDeleteIds.length,
      jobsCount,
      hasUnknown,
      skippedActive: selectionStats.skippedActiveBatches,
    };
  }, [batches, confirmBulkDeleteIds, selectionStats.skippedActiveBatches]);

  const handleBulkRetryFailed = async () => {
    if (selectionStats.retryableFailedJobs.length === 0) return;
    setActionBusy(true);
    let ok = 0;
    let fail = 0;
    try {
      for (const job of selectionStats.retryableFailedJobs) {
        try {
          await sauApi.retryJob(job.id);
          ok += 1;
        } catch {
          fail += 1;
        }
      }
      setNotice(
        `已批量重新入队 ${ok} 个失败子任务` +
          (fail > 0 ? `，${fail} 个未能重试` : "") +
          (selectionStats.skippedProtectedJobs > 0
            ? `（已自动跳过 ${selectionStats.skippedProtectedJobs} 个待核对/待验证/运行中任务）`
            : ""),
      );
      setSelectedBatchIds(new Set());
      onRefresh?.();
    } finally {
      setActionBusy(false);
    }
  };

  const handleConfirmBulkDelete = async () => {
    if (!confirmBulkDeleteIds || confirmBulkDeleteIds.length === 0) return;
    setActionBusy(true);
    let deleted = 0;
    let failed = 0;
    try {
      for (const id of confirmBulkDeleteIds) {
        try {
          await sauApi.deleteBatch(id);
          deleted += 1;
          if (drawerBatchId === id) setDrawerBatchId(null);
        } catch {
          failed += 1;
        }
      }
      setConfirmBulkDeleteIds(null);
      setSelectedBatchIds(new Set());
      setNotice(
        `已删除 ${deleted} 条任务记录` +
          (failed > 0 ? `，${failed} 条删除失败` : "") +
          (selectionStats.skippedActiveBatches > 0
            ? `；自动保留 ${selectionStats.skippedActiveBatches} 条进行中/定时批次`
            : ""),
      );
      onRefresh?.();
    } finally {
      setActionBusy(false);
    }
  };

  const allPagedSelected =
    pagedBatches.length > 0 && pagedBatches.every((b) => selectedBatchIds.has(b.id));

  const toggleSelectAllPaged = () => {
    setSelectedBatchIds((prev) => {
      const next = new Set(prev);
      if (allPagedSelected) {
        for (const b of pagedBatches) next.delete(b.id);
      } else {
        for (const b of pagedBatches) next.add(b.id);
      }
      return next;
    });
  };

  const toggleSelectBatch = (id: string) => {
    setSelectedBatchIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleBulkDismissSelected = async () => {
    if (selectionStats.dismissibleBatchIds.length === 0) return;
    setActionBusy(true);
    try {
      const res = await sauApi.bulkDismissJobAttention({
        batch_ids: selectionStats.dismissibleBatchIds,
      });
      setNotice(
        `已忽略 ${res.dismissed_job_ids.length} 个异常提醒` +
          (res.skipped_waiting_human > 0
            ? `（已保留 ${res.skipped_waiting_human} 个待扫码验证任务）`
            : ""),
      );
      setSelectedBatchIds(new Set());
      onRefresh?.();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  const handleConfirmDismissAll = async () => {
    setActionBusy(true);
    try {
      const res = await sauApi.bulkDismissJobAttention({
        all_attention: true,
      });
      setConfirmDismissAllOpen(false);
      setNotice(
        `已忽略 ${res.dismissed_job_ids.length} 个异常提醒` +
          (res.skipped_waiting_human > 0
            ? `（已保留 ${res.skipped_waiting_human} 个待扫码验证任务）`
            : ""),
      );
      onRefresh?.();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  const anyDialogOpen =
    resolveTarget !== null ||
    markDraftTarget !== null ||
    deleteDialogOpen ||
    showCleanupDialog ||
    showCleanup7DaysConfirm ||
    deleteTargetBatch !== null ||
    confirmBulkDeleteIds !== null ||
    confirmDismissAllOpen ||
    pendingRelinkConfirm !== null;

  const hasAnyLiveItem =
    liveCounts.running > 0 ||
    liveCounts.queued > 0 ||
    liveCounts.waitingHuman > 0 ||
    liveCounts.unknown > 0 ||
    liveCounts.failed > 0;

  return (
    <div className="space-y-4">
      <input
        ref={relinkFileInputRef}
        type="file"
        accept="video/*"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) void handleRelinkChosen(f);
          e.target.value = "";
        }}
      />

      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">任务中心</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            实时查看投稿进度、处理待确认与异常任务，并按日期快速管理历史记录。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {viewMode === "list" && (devDryRunEnabled || dryCount > 0) && (
            <TabsBar
              layoutId="logs-scope-tab"
              value={recordScope}
              onChange={(v) => setRecordScope(v as "real" | "dry_run" | "all")}
              options={[
                { value: "all", label: "全部", count: batches.length },
                { value: "real", label: "正式投稿", count: realCount },
                { value: "dry_run", label: "模拟演练", count: dryCount },
              ]}
            />
          )}
          {viewMode === "list" && cleanupStats.oldFinishedCount > 0 && (
            <Button
              variant="outline"
              size="sm"
              className="border-amber-300/80 text-amber-800 hover:bg-amber-50 dark:border-amber-800/80 dark:text-amber-300 dark:hover:bg-amber-950/40"
              onClick={() => setShowCleanup7DaysConfirm(true)}
            >
              <Clock className="h-3.5 w-3.5" />
              清理 7 天前 ({cleanupStats.oldFinishedCount})
            </Button>
          )}
          {viewMode === "list" && batches.length > 0 && (
            <Button variant="outline" size="sm" onClick={() => setShowCleanupDialog(true)}>
              <Trash2 className="h-3.5 w-3.5" />
              清理历史
            </Button>
          )}
          <TabsBar
            layoutId="logs-view-mode"
            value={viewMode}
            onChange={(v) => setViewMode(v as "list" | "calendar")}
            options={[
              { value: "list", label: "列表" },
              { value: "calendar", label: "日历" },
            ]}
          />
        </div>
      </div>

      {viewMode === "calendar" ? (
        <CalendarView
          embedded
          groups={groups}
          accounts={accounts}
          onRefreshGlobal={() => onRefresh?.()}
          onOpenLogs={(batchId, jobId) => {
            setViewMode("list");
            setTaskPhase("all");
            const found = batches.find((b) => b.id === batchId);
            if (found) {
              openDrawer(found, "all", jobId);
            } else {
              setDrawerBatchId(batchId);
              if (jobId) setSelectedJobId(jobId);
            }
          }}
        />
      ) : (
        <>
          <AnimatePresence initial={false}>
            {notice && (
              <motion.div
                key="logs-notice"
                initial={{ opacity: 0, y: -6 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -4, transition: MOTION_TRANSITIONS.exit }}
                transition={MOTION_TRANSITIONS.disclosure}
                className="flex items-center justify-between gap-3 rounded-lg border border-border bg-card px-4 py-2.5 text-xs text-foreground"
              >
                <span>{notice}</span>
                <button
                  type="button"
                  aria-label="关闭提示"
                  onClick={() => setNotice(null)}
                  className="text-muted-foreground hover:text-foreground"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </motion.div>
            )}
          </AnimatePresence>

          {/* Top Single-Row Live Status Strip */}
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-card px-3.5 py-2.5">
            <span className="mr-1 text-xs font-medium text-muted-foreground">实时概况</span>
            {hasAnyLiveItem ? (
              <>
                {(
                  [
                    {
                      key: "running" as const,
                      label: `${liveCounts.running} 执行中`,
                      count: liveCounts.running,
                      dot: "bg-sky-500 animate-pulse",
                      tone: "border-sky-200 bg-sky-50 text-sky-700 dark:border-sky-900 dark:bg-sky-950/60 dark:text-sky-300",
                    },
                    {
                      key: "queued" as const,
                      label: `${liveCounts.queued} 待定时/排队`,
                      count: liveCounts.queued,
                      dot: "bg-zinc-400",
                      tone: "border-border bg-surface-subtle text-muted-foreground",
                    },
                    {
                      key: "waiting_human" as const,
                      label: `${liveCounts.waitingHuman} 待扫码`,
                      count: liveCounts.waitingHuman,
                      dot: "bg-amber-500",
                      tone: "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/60 dark:text-amber-300",
                    },
                    {
                      key: "unknown" as const,
                      label: `${liveCounts.unknown} 待核对`,
                      count: liveCounts.unknown,
                      dot: "bg-amber-500",
                      tone: "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/60 dark:text-amber-300",
                    },
                    {
                      key: "failed" as const,
                      label: `${liveCounts.failed} 失败`,
                      count: liveCounts.failed,
                      dot: "bg-rose-500",
                      tone: "border-rose-200 bg-rose-50 text-rose-700 dark:border-rose-900 dark:bg-rose-950/60 dark:text-rose-300",
                    },
                  ]
                )
                  .filter((p) => p.count > 0 || liveFilter === p.key)
                  .map((pill) => {
                    const active = liveFilter === pill.key;
                    return (
                      <button
                        key={pill.key}
                        type="button"
                        onClick={() => setLiveFilter((curr) => (curr === pill.key ? null : pill.key))}
                        className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium tabular-nums transition-[opacity,box-shadow,transform] duration-150 ease-[var(--ease-apple)] active:scale-[0.97] ${pill.tone} ${
                          active ? "ring-2 ring-ring" : "hover:opacity-90"
                        }`}
                      >
                        <span className={`h-1.5 w-1.5 rounded-full ${pill.dot}`} />
                        {pill.label}
                      </button>
                    );
                  })}
              </>
            ) : (
              <span className="text-xs text-muted-foreground">当前无进行中或待处理任务</span>
            )}
            <div className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
              {liveFilter ? (
                <button
                  type="button"
                  onClick={() => setLiveFilter(null)}
                  className="text-xs font-medium text-foreground underline underline-offset-2"
                >
                  清除状态筛选
                </button>
              ) : (
                <span className="hidden tabular-nums sm:inline">
                  共 {scopedBatches.length} 批次 · {scopedBatches.reduce((a, b) => a + b.jobs.length, 0)} 个子任务
                </span>
              )}
            </div>
          </div>

          {/* Phase Tabs */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border">
            <div className="flex items-center gap-1 overflow-x-auto whitespace-nowrap">
              {(
                [
                  { value: "all", label: "全部", count: scopedBatches.length },
                  { value: "active", label: "进行中", count: liveCounts.activeBatches },
                  { value: "attention", label: "待处理", count: liveCounts.attentionJobs },
                  { value: "finished", label: "已结束", count: liveCounts.finishedBatches },
                ] as const
              ).map((phase) => {
                const active = taskPhase === phase.value;
                const isAtt = phase.value === "attention" && phase.count > 0;
                return (
                  <button
                    key={phase.value}
                    type="button"
                    onClick={() => setTaskPhase(phase.value)}
                    className={`relative px-3 py-2 text-xs font-medium transition-colors ${
                      active ? "text-foreground" : "text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    <span>{phase.label}</span>
                    {phase.count > 0 && (
                      <span
                        className={`ml-1.5 tabular-nums ${
                          isAtt ? "font-semibold text-amber-600 dark:text-amber-400" : "text-muted-foreground"
                        }`}
                      >
                        {phase.count}
                      </span>
                    )}
                    {active && (
                      <motion.span
                        layoutId="logs-phase-underline"
                        transition={MOTION_SPRINGS.indicator}
                        className={`absolute bottom-0 left-2 right-2 h-0.5 rounded-full ${
                          isAtt ? "bg-amber-500" : "bg-primary"
                        }`}
                      />
                    )}
                  </button>
                );
              })}
            </div>
            <div className="flex items-center gap-2 pb-1">
              {liveCounts.dismissibleAttentionJobs > 0 && (
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={actionBusy}
                  onClick={() => setConfirmDismissAllOpen(true)}
                  className="h-7 gap-1 px-2 text-xs text-muted-foreground hover:text-foreground"
                >
                  <BellOff className="h-3.5 w-3.5" />
                  忽略全部异常 ({liveCounts.dismissibleAttentionJobs})
                </Button>
              )}
              <span className="hidden text-[11px] text-muted-foreground md:inline">
                同一批次可能同时命中「进行中」与「待处理」；列表按创建时间稳定倒序，不自动跳行
              </span>
            </div>
          </div>

          {/* Multi-Dimensional Filter Toolbar */}
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative min-w-[220px] max-w-sm flex-1">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索标题、账号名、平台或批次 ID"
                className="h-8 pl-8 text-xs"
              />
            </div>
            <Select
              size="sm"
              aria-label="按平台筛选"
              value={platformFilter}
              onChange={setPlatformFilter}
              className="min-w-[116px]"
              options={[
                { value: "all", label: "全部平台" },
                ...availablePlatforms.map((p) => ({
                  value: p,
                  label: PLATFORM_LABELS[p] ?? p,
                })),
              ]}
            />
            {groups.length > 0 && (
              <Select
                size="sm"
                aria-label="按账号分组筛选"
                value={groupFilter}
                onChange={setGroupFilter}
                className="min-w-[120px]"
                options={[
                  { value: "all", label: "全部分组" },
                  ...groups.map((g) => ({ value: g.id, label: g.name })),
                ]}
              />
            )}
            <Select
              size="sm"
              aria-label="按内容形态筛选"
              value={typeFilter}
              onChange={setTypeFilter}
              className="min-w-[104px]"
              options={[
                { value: "all", label: "全部形态" },
                { value: "video", label: CONTENT_TYPE_LABELS.video },
                { value: "image_note", label: CONTENT_TYPE_LABELS.image_note },
                { value: "article", label: CONTENT_TYPE_LABELS.article },
                { value: "audio", label: CONTENT_TYPE_LABELS.audio },
              ]}
            />
            <Select
              size="sm"
              aria-label="按发布方式筛选"
              value={modeFilter}
              onChange={setModeFilter}
              className="min-w-[104px]"
              options={[
                { value: "all", label: "全部方式" },
                { value: "automatic", label: "立即发布" },
                { value: "scheduled", label: "全部定时" },
                { value: "scheduled_platform", label: "平台定时" },
                { value: "scheduled_local", label: "本机定时" },
                { value: "draft", label: "平台草稿" },
              ]}
            />
          </div>

          {/* Active filter chips */}
          {hasExtraFilters && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              {platformFilter !== "all" && (
                <button
                  type="button"
                  onClick={() => setPlatformFilter("all")}
                  className="inline-flex items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-foreground hover:bg-muted"
                >
                  <PlatformIcon platform={platformFilter} size="xs" />
                  <span>{PLATFORM_LABELS[platformFilter] ?? platformFilter}</span>
                  <X className="h-3 w-3 text-muted-foreground" />
                </button>
              )}
              {groupFilter !== "all" && (
                <button
                  type="button"
                  onClick={() => setGroupFilter("all")}
                  className="inline-flex items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-foreground hover:bg-muted"
                >
                  <span>分组：{groupNameMap[groupFilter] ?? groupFilter}</span>
                  <X className="h-3 w-3 text-muted-foreground" />
                </button>
              )}
              {typeFilter !== "all" && (
                <button
                  type="button"
                  onClick={() => setTypeFilter("all")}
                  className="inline-flex items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-foreground hover:bg-muted"
                >
                  <span>形态：{CONTENT_TYPE_LABELS[typeFilter as ContentType] ?? typeFilter}</span>
                  <X className="h-3 w-3 text-muted-foreground" />
                </button>
              )}
              {modeFilter !== "all" && (
                <button
                  type="button"
                  onClick={() => setModeFilter("all")}
                  className="inline-flex items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-foreground hover:bg-muted"
                >
                  <span>
                    方式：
                    {modeFilter === "scheduled"
                      ? "全部定时"
                      : modeFilter === "scheduled_platform"
                        ? "平台定时"
                        : modeFilter === "scheduled_local"
                          ? "本机定时"
                          : modeFilter === "draft"
                            ? "平台草稿"
                            : "立即发布"}
                  </span>
                  <X className="h-3 w-3 text-muted-foreground" />
                </button>
              )}
              <button
                type="button"
                onClick={clearAllFilters}
                className="ml-1 text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground"
              >
                清空筛选
              </button>
            </div>
          )}

          {/* Safe Multi-Select Batch Action Bar */}
          {selectionStats.selectedCount > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-primary/30 bg-card px-4 py-2.5 text-xs shadow-2xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-foreground">
                  已选 {selectionStats.selectedCount} 个批次
                  {platformFilter !== "all"
                    ? `（补投仅限 ${PLATFORM_LABELS[platformFilter] ?? platformFilter}）`
                    : ""}
                </span>
                <span className="text-muted-foreground tabular-nums">
                  可删 {selectionStats.deletableBatchIds.length} 批
                  {selectionStats.skippedActiveBatches > 0
                    ? `（跳过 ${selectionStats.skippedActiveBatches} 个进行中）`
                    : ""}
                  {" · "}可补投失败 {selectionStats.retryableFailedJobs.length} 项
                  {selectionStats.skippedProtectedJobs > 0
                    ? `（自动跳过 ${selectionStats.skippedProtectedJobs} 个待核对/待验证/运行中）`
                    : ""}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  variant="outline"
                  disabled={actionBusy || selectionStats.retryableFailedJobs.length === 0}
                  onClick={() => void handleBulkRetryFailed()}
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  批量补投失败 ({selectionStats.retryableFailedJobs.length})
                </Button>
                {selectionStats.dismissibleAttentionJobCount > 0 && (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={actionBusy}
                    onClick={() => void handleBulkDismissSelected()}
                  >
                    <BellOff className="h-3.5 w-3.5" />
                    批量忽略 ({selectionStats.dismissibleAttentionJobCount})
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="destructive"
                  disabled={actionBusy || selectionStats.deletableBatchIds.length === 0}
                  onClick={() => setConfirmBulkDeleteIds(selectionStats.deletableBatchIds)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  批量删除选中 ({selectionStats.deletableBatchIds.length})
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setSelectedBatchIds(new Set())}
                >
                  取消选择
                </Button>
              </div>
            </div>
          )}

          {/* Full-Width Date-Grouped Table */}
          <div className="overflow-hidden rounded-xl border border-border bg-card shadow-2xs">
            <div className="overflow-x-auto">
              <table className="w-full min-w-[920px] border-collapse text-left text-xs">
                <thead className="border-b border-border bg-surface-subtle/90 text-[11px] text-muted-foreground">
                  <tr>
                    <th className="w-10 px-3 py-2.5">
                      <input
                        type="checkbox"
                        checked={allPagedSelected}
                        onChange={toggleSelectAllPaged}
                        aria-label="全选当前页批次"
                        className="h-3.5 w-3.5 cursor-pointer rounded border-input accent-primary"
                      />
                    </th>
                    <th className="w-[24%] min-w-[190px] max-w-[280px] px-3 py-2.5 font-medium">作品</th>
                    <th
                      className="w-[32%] min-w-[260px] px-3 py-2.5 font-medium"
                      title="绿：成功 · 红：失败 · 橘黄：未知/待确认 · 蓝：执行中 · 灰：未开始 · 紫：草稿"
                    >
                      分发范围
                    </th>
                    <th className="w-[116px] px-3 py-2.5 font-medium">发布方式</th>
                    <th className="w-[196px] px-3 py-2.5 font-medium">执行结果</th>
                    <th className="w-[92px] px-3 py-2.5 font-medium">创建时间</th>
                    <th className="w-[96px] px-3 py-2.5 text-right font-medium">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/70">
                  {pagedBatches.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="py-16 text-center text-xs text-muted-foreground">
                        暂无匹配的任务记录
                      </td>
                    </tr>
                  ) : (
                    dateGroups.map(({ bucket, label, items }) => (
                      <Fragment key={bucket}>
                        <tr className="bg-surface-subtle/60">
                          <td colSpan={7} className="px-3 py-1.5">
                            <div className="flex items-center gap-2">
                              <span className="text-xs font-semibold text-foreground">{label}</span>
                              <span className="text-[11px] tabular-nums text-muted-foreground">
                                {items.length} 个批次
                              </span>
                            </div>
                          </td>
                        </tr>
                        {items.map((batch) => {
                          const s = summaryMap.get(batch.id) ?? summarizeBatch(batch, policies);
                          const ct = (batch.content_type || "video") as ContentType;
                          const Icon = contentIcon(ct);
                          const checked = selectedBatchIds.has(batch.id);
                          const isDrawerTarget = drawerBatchId === batch.id;
                          const rowTint = isDrawerTarget
                            ? "bg-primary/5 shadow-[inset_3px_0_0_var(--color-primary)]"
                            : s.running > 0
                              ? "bg-sky-500/[0.03] hover:bg-sky-500/[0.06]"
                              : s.waitingHuman > 0 || s.unknown > 0 || s.unconfirmed > 0
                                ? "bg-amber-500/[0.035] hover:bg-amber-500/[0.07]"
                                : s.failed > 0 && !s.isDry
                                  ? "bg-rose-500/[0.035] hover:bg-rose-500/[0.07]"
                                  : "hover:bg-surface-subtle/60";

                          const platformAccountNames: Record<string, string[]> = {};
                          for (const j of batch.jobs) {
                            if (!platformAccountNames[j.platform]) {
                              platformAccountNames[j.platform] = [];
                            }
                            platformAccountNames[j.platform].push(
                              accountNameMap[j.account_id] ?? j.account_id,
                            );
                          }

                          const groupSubtitle = batch.group_ids?.length
                            ? batch.group_ids.map((gid) => groupNameMap[gid] ?? gid).join("、")
                            : "";

                          const prog = s.activeJob ? progressMap?.[s.activeJob.id] : undefined;
                          const pct = s.activeJob
                            ? Math.max(5, Math.min(100, Math.round(prog?.percent ?? 10)))
                            : 0;

                          return (
                            <tr
                              key={batch.id}
                              onClick={() => openDrawer(batch, "all")}
                              className={`cursor-pointer transition-colors ${rowTint}`}
                            >
                              <td
                                className="px-3 py-3 align-middle"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={() => toggleSelectBatch(batch.id)}
                                  aria-label={`选择 ${batch.title_hint || batch.id}`}
                                  className="h-3.5 w-3.5 cursor-pointer rounded border-input accent-primary"
                                />
                              </td>

                              {/* Work Title + Lightweight Type Icon (NO images) */}
                              <td className="max-w-[280px] px-3 py-3 align-middle">
                                <div className="flex max-w-[260px] min-w-0 items-center gap-2.5">
                                  <span
                                    className={`inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border ${contentIconTone(ct)}`}
                                    title={CONTENT_TYPE_LABELS[ct] ?? "视频"}
                                  >
                                    <Icon className="h-4 w-4" />
                                  </span>
                                  <div className="min-w-0 flex-1">
                                    <div
                                      className="truncate text-[13px] font-medium text-foreground"
                                      title={batch.title_hint || "未命名稿件"}
                                    >
                                      {batch.title_hint || "未命名稿件"}
                                    </div>
                                    <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                                      <span>{CONTENT_TYPE_LABELS[ct] ?? "视频"}</span>
                                      {s.isDry && (
                                        <>
                                          <span>·</span>
                                          <span className="text-foreground/70">模拟演练</span>
                                        </>
                                      )}
                                      {groupSubtitle && (
                                        <>
                                          <span>·</span>
                                          <span className="truncate">{groupSubtitle}</span>
                                        </>
                                      )}
                                    </div>
                                  </div>
                                </div>
                              </td>

                              {/* Rich Adaptive Platform Scope */}
                              <td className="px-3 py-3 align-middle">
                                <AdaptivePlatformStrip
                                  platforms={s.platforms}
                                  platformStates={s.platformStates}
                                  accountCount={s.total}
                                  platformAccountNames={platformAccountNames}
                                />
                              </td>

                              {/* Publish Mode */}
                              <td className="px-3 py-3 align-middle text-foreground">
                                {(() => {
                                  const modeMeta = describeBatchPublishMode(s);
                                  const iconToneClass =
                                    modeMeta.tone === "platform"
                                      ? "text-sky-600 dark:text-sky-400"
                                      : modeMeta.tone === "local"
                                        ? "text-amber-600 dark:text-amber-400"
                                        : modeMeta.tone === "mixed"
                                          ? "text-violet-600 dark:text-violet-400"
                                          : "text-muted-foreground";
                                  return (
                                    <div
                                      className="flex items-center gap-1"
                                      title={modeMeta.title}
                                    >
                                      {(s.publishModeKind === "scheduled" ||
                                        s.scheduleStrategyKind !== null) && (
                                        <CalendarClock
                                          className={`h-3.5 w-3.5 shrink-0 ${iconToneClass}`}
                                        />
                                      )}
                                      <span className="truncate">{modeMeta.label}</span>
                                    </div>
                                  );
                                })()}
                                {s.scheduledPreview && (
                                  <div
                                    className="mt-0.5 truncate text-[11px] tabular-nums text-muted-foreground"
                                    title={formatBeijingTime(s.scheduledPreview)}
                                  >
                                    {formatCompactBeijingTime(s.scheduledPreview, getDateBucket(s.scheduledPreview))}
                                  </div>
                                )}
                              </td>

                              {/* Decoupled Execution Result (Running NEVER masks Attention!) */}
                              <td className="px-3 py-3 align-middle">
                                {s.isDry ? (
                                  <div className="space-y-0.5">
                                    <Badge variant="secondary">
                                      {s.running > 0
                                        ? "模拟执行中"
                                        : s.failed > 0
                                          ? `演练失败 ${s.failed}`
                                          : "演练完成"}
                                    </Badge>
                                    <div className="text-[11px] tabular-nums text-muted-foreground">
                                      {s.ok}/{s.total} 账号检查
                                    </div>
                                  </div>
                                ) : s.running > 0 ? (
                                  <div className="space-y-1">
                                    <div className="flex flex-wrap items-center gap-1.5">
                                      <Badge variant="info" className="tabular-nums">
                                        {s.running} 执行中
                                      </Badge>
                                      {s.attention > 0 ? (
                                        <span
                                          className={`text-[11px] font-medium tabular-nums ${
                                            s.waitingHuman > 0 || s.unknown > 0 || s.unconfirmed > 0
                                              ? "text-amber-700 dark:text-amber-400"
                                              : "text-rose-600 dark:text-rose-400"
                                          }`}
                                        >
                                          · {s.attention} 待处理
                                        </span>
                                      ) : (
                                        <span className="text-[11px] tabular-nums text-muted-foreground">
                                          {s.ok}/{s.total}
                                        </span>
                                      )}
                                    </div>
                                    {s.activeJob && (
                                      <>
                                        <div className="h-1.5 w-full max-w-[160px] overflow-hidden rounded-full bg-muted">
                                          <div
                                            className="h-full w-full origin-left rounded-full bg-sky-500 transition-transform duration-300 ease-[var(--ease-apple)]"
                                            style={{
                                              transform: `scaleX(${Math.max(0, Math.min(100, pct)) / 100})`,
                                            }}
                                          />
                                        </div>
                                        <div className="truncate text-[11px] tabular-nums text-muted-foreground">
                                          {PLATFORM_LABELS[s.activeJob.platform] ?? s.activeJob.platform}{" "}
                                          {pct}% · {formatProgressPhase(prog?.phase || s.activeJob.status, prog?.message)}
                                        </div>
                                      </>
                                    )}
                                  </div>
                                ) : s.attention > 0 ? (
                                  <div className="space-y-1">
                                    <div className="flex flex-wrap items-center gap-1.5">
                                      <Badge
                                        variant={
                                          s.waitingHuman > 0 || s.unknown > 0 || s.unconfirmed > 0
                                            ? "warning"
                                            : "danger"
                                        }
                                        className="tabular-nums"
                                      >
                                        {s.attention} 待处理
                                      </Badge>
                                    </div>
                                    <div className="text-[11px] tabular-nums text-muted-foreground">
                                      {[
                                        s.ok > 0 ? `${s.ok}/${s.total} 成功` : "",
                                        s.waitingHuman > 0 ? `${s.waitingHuman} 扫码` : "",
                                        s.unknown > 0 ? `${s.unknown} 核对` : "",
                                        s.failed > 0 ? `${s.failed} 失败` : "",
                                        s.unconfirmed > 0 ? `${s.unconfirmed} 待确认` : "",
                                      ]
                                        .filter(Boolean)
                                        .join(" · ")}
                                    </div>
                                  </div>
                                ) : s.draftSaved > 0 && s.draftSaved === s.total ? (
                                  <Badge variant="secondary" className="tabular-nums">
                                    草稿已保存 {s.total}/{s.total}
                                  </Badge>
                                ) : s.queued > 0 ? (
                                  <div className="space-y-0.5">
                                    <Badge variant={s.paused === s.queued ? "warning" : "outline"}>
                                      {s.paused === s.queued
                                        ? "已暂停"
                                        : s.scheduledQueued > 0
                                          ? "待定时执行"
                                          : "排队中"}
                                    </Badge>
                                    <div className="text-[11px] tabular-nums text-muted-foreground">
                                      {s.ok > 0 ? `${s.ok}/${s.total} 完成 · ` : ""}
                                      {s.queued} 待执行
                                    </div>
                                  </div>
                                ) : s.cancelled === s.total && s.total > 0 ? (
                                  <Badge variant="secondary">已取消</Badge>
                                ) : s.dismissed > 0 && s.dismissed === s.total ? (
                                  <Badge variant="secondary" className="tabular-nums">
                                    已忽略 {s.dismissed}
                                  </Badge>
                                ) : s.ok > 0 && s.ok === s.total ? (
                                  <div className="space-y-0.5">
                                    <div className="flex items-center gap-1.5 text-xs font-medium tabular-nums text-emerald-700 dark:text-emerald-400">
                                      <span>{s.scheduledDone === s.total ? "已定时" : "全部成功"}</span>
                                      <span className="font-normal text-muted-foreground">
                                        {s.ok}/{s.total}
                                      </span>
                                    </div>
                                  </div>
                                ) : s.dismissed > 0 ? (
                                  <div className="space-y-0.5">
                                    <Badge variant="outline" className="tabular-nums">
                                      完成 {s.ok + s.draftSaved}/{s.total}
                                    </Badge>
                                    <div className="text-[11px] tabular-nums text-muted-foreground">
                                      已忽略 {s.dismissed} 项异常
                                    </div>
                                  </div>
                                ) : (
                                  <Badge variant="outline" className="tabular-nums">
                                    完成 {s.ok + s.draftSaved}/{s.total}
                                  </Badge>
                                )}
                              </td>

                              {/* Created Time */}
                              <td
                                className="px-3 py-3 align-middle tabular-nums text-muted-foreground"
                                title={formatBeijingTime(batch.created_at)}
                              >
                                {formatCompactBeijingTime(batch.created_at, bucket)}
                              </td>

                              {/* Action */}
                              <td
                                className="px-3 py-3 align-middle text-right"
                                onClick={(e) => e.stopPropagation()}
                              >
                                {s.primaryCta && s.running === 0 ? (
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className={
                                      s.waitingHuman > 0 || s.unknown > 0 || s.unconfirmed > 0
                                        ? "h-7 border-amber-300 bg-amber-50/80 px-2.5 text-xs text-amber-800 hover:bg-amber-100/80 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300"
                                        : "h-7 border-rose-300 bg-rose-50/80 px-2.5 text-xs text-rose-700 hover:bg-rose-100/80 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-300"
                                    }
                                    onClick={() => openDrawer(batch, "attention")}
                                  >
                                    {s.primaryCta}
                                  </Button>
                                ) : (
                                  <Button
                                    size="sm"
                                    variant="outline"
                                    className="h-7 px-2.5 text-xs"
                                    onClick={() => openDrawer(batch, "all")}
                                  >
                                    详情
                                  </Button>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </Fragment>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            {/* Pagination Footer */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border bg-surface-subtle/40 px-4 py-2.5 text-xs text-muted-foreground">
              <span className="tabular-nums">
                共 {filteredBatches.length} 个批次 · {totalFilteredJobs} 个子任务
              </span>
              {(filteredBatches.length > 20 || totalPages > 1) && (
                <div className="flex flex-wrap items-center gap-2 tabular-nums">
                  <div className="flex items-center gap-1.5">
                    <span>每页</span>
                    <Select
                      size="xs"
                      aria-label="每页条数"
                      value={String(pageSize)}
                      onChange={(v) => setPageSize(Number(v))}
                      className="w-[74px]"
                      options={[
                        { value: "20", label: "20 条" },
                        { value: "50", label: "50 条" },
                        { value: "100", label: "100 条" },
                      ]}
                    />
                  </div>
                  <Button
                    variant="outline"
                    size="sm"
                    className="h-7 px-2"
                    disabled={safePage <= 1}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                    aria-label="上一页"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                  </Button>
                  <span className="min-w-[64px] text-center text-foreground">
                    {safePage} / {totalPages}
                  </span>
                  <Button
                    variant="outline"
                    size="sm"
                    className="h-7 px-2"
                    disabled={safePage >= totalPages}
                    onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                    aria-label="下一页"
                  >
                    <ChevronRight className="h-3.5 w-3.5" />
                  </Button>
                </div>
              )}
            </div>
          </div>
        </>
      )}

      {/* Wide ~2/3 Right Slide-Over Detail Drawer */}
      <BatchDetailDrawer
        batch={drawerBatch}
        currentIndex={drawerIndex}
        totalCount={filteredBatches.length}
        initialFilterTab={drawerInitialTab}
        accounts={accounts}
        groupNameMap={groupNameMap}
        accountNameMap={accountNameMap}
        policies={policies}
        manifest={manifest}
        telemetryState={telemetryState}
        progressMap={progressMap}
        latestJobLogMap={latestJobLogMap}
        selectedJobId={selectedJobId}
        onSelectJobId={setSelectedJobId}
        showTechDetails={showTechDetails}
        onToggleTechDetails={() => setShowTechDetails((v) => !v)}
        levelFilter={levelFilter}
        onLevelFilterChange={setLevelFilter}
        logs={logs}
        loadingLogs={loadingLogs}
        copied={copied}
        onCopyLogs={() => void handleCopyLogs()}
        onExportDiagnostic={() => void handleExportJobDiagnostic()}
        actionBusy={actionBusy}
        openingBrowserJobId={openingBrowserJobId}
        disabledShortcuts={anyDialogOpen}
        onClose={closeDrawer}
        onStepBatch={stepDrawerBatch}
        onRetryFailedBatch={(batch) => {
          void (async () => {
            setActionBusy(true);
            try {
              const res = await sauApi.retryFailedBatch(batch.id);
              const skipReason = res.skipped
                .map((s) => String((s as { reason?: unknown })?.reason ?? ""))
                .find((r) => Boolean(r));
              if (res.retried_job_ids.length === 0) {
                setNotice(`未提交补投：${skipReason || "当前没有符合条件的失败任务"}`);
              } else {
                setNotice(
                  res.skipped.length > 0
                    ? `已将 ${res.retried_job_ids.length} 个失败账号重新加入发布队列，正在执行中...（跳过 ${res.skipped.length} 个${skipReason ? `：${skipReason}` : ""}）`
                    : `已将 ${res.retried_job_ids.length} 个失败账号重新加入发布队列，正在执行中...`,
                );
              }
              onRefresh?.();
            } catch (err) {
              setNotice(err instanceof Error ? err.message : String(err));
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onReuseDryRun={onReuseDryRun}
        onDeleteBatch={(batch) => setDeleteTargetBatch(batch)}
        onRelinkPick={(target) => void handleRelinkPick(target)}
        onReloginAndRetry={(job) => {
          void (async () => {
            if (onReloginAndRetry) {
              onReloginAndRetry(job.account_id, job.id);
              return;
            }
            setActionBusy(true);
            try {
              const loginRes = await sauApi.startAccountLogin(job.account_id);
              if (loginRes.status === "failed") {
                setNotice(loginRes.message || "登录未完成，任务保持失败状态，请完成扫码后再试");
              } else {
                setNotice("已发起异步扫码登录，请前往「账号管理」完成扫码");
              }
              onRefresh?.();
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onRetryJob={(job, options) => {
          void (async () => {
            setActionBusy(true);
            try {
              await sauApi.retryJob(job.id, options);
              setNotice(
                options?.switch_to_immediate
                  ? "已切换为立即发布并重新加入队列，正在执行中..."
                  : "已重新加入发布队列，正在执行中...",
              );
              onRefresh?.();
            } catch (err) {
              setNotice(err instanceof Error ? err.message : String(err));
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onReportTelemetry={(job) => {
          void (async () => {
            setActionBusy(true);
            try {
              const res = await sauApi.reportJobTelemetry(job.id, true);
              onTelemetryStateChange?.(res.state);
              setNotice("已上报本次异常，感谢反馈！");
            } catch (err) {
              setNotice(err instanceof Error ? err.message : String(err));
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onOpenAccountBackend={(job, url) => void handleOpenAccountBackend(job, url)}
        onOpenResolve={(job) => {
          setResolveUrl("");
          setResolveNote("");
          setResolveTarget(job);
        }}
        onPauseJob={(job) => {
          void (async () => {
            setActionBusy(true);
            try {
              await sauApi.pauseJob(job.id, "用户在任务中心暂停排期");
              setNotice("已暂停该待发任务");
              onRefresh?.();
            } catch (err) {
              setNotice(err instanceof Error ? err.message : String(err));
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onResumeJob={(job) => {
          void (async () => {
            setActionBusy(true);
            try {
              await sauApi.resumeJob(job.id);
              setNotice("已恢复该任务排队");
              onRefresh?.();
            } catch (err) {
              setNotice(err instanceof Error ? err.message : String(err));
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onCancelJob={(job) => {
          void (async () => {
            setActionBusy(true);
            try {
              await sauApi.cancelJob(job.id, "用户在任务中心取消任务");
              setNotice("已取消该任务");
              onRefresh?.();
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onVerifyJob={(job) => {
          void (async () => {
            setActionBusy(true);
            try {
              const res = await sauApi.verifyJob(job.id);
              setNotice(res.message);
              onRefresh?.();
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onOpenMarkDraft={(job) => {
          setMarkDraftUrl("");
          setMarkDraftTarget(job);
        }}
        onOpenDeleteWork={(job) => {
          setSelectedJobId(job.id);
          setDeleteDialogOpen(true);
        }}
        onDismissJobAttention={(job) => {
          void (async () => {
            setActionBusy(true);
            try {
              await sauApi.dismissJobAttention(job.id);
              setNotice("已忽略该任务的异常提醒，可在批次详情中随时恢复提醒");
              onRefresh?.();
            } catch (err) {
              setNotice(err instanceof Error ? err.message : String(err));
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onRestoreJobAttention={(job) => {
          void (async () => {
            setActionBusy(true);
            try {
              await sauApi.restoreJobAttention(job.id);
              setNotice("已恢复该任务的异常提醒");
              onRefresh?.();
            } catch (err) {
              setNotice(err instanceof Error ? err.message : String(err));
            } finally {
              setActionBusy(false);
            }
          })();
        }}
        onDismissBatchAttention={(batch) => {
          void (async () => {
            setActionBusy(true);
            try {
              const res = await sauApi.bulkDismissJobAttention({ batch_ids: [batch.id] });
              setNotice(
                `已忽略该批次的 ${res.dismissed_job_ids.length} 个异常提醒` +
                  (res.skipped_waiting_human > 0
                    ? `（已保留 ${res.skipped_waiting_human} 个待扫码验证任务）`
                    : ""),
              );
              onRefresh?.();
            } catch (err) {
              setNotice(err instanceof Error ? err.message : String(err));
            } finally {
              setActionBusy(false);
            }
          })();
        }}
      />

      {/* Resolve unknown dialog */}
      <Dialog
        open={resolveTarget !== null}
        onClose={() => {
          setResolveTarget(null);
          setResolveUrl("");
          setResolveNote("");
        }}
        title="核对发布结果"
        description="平台可能已收到该稿件。请先打开平台创作者后台确认作品是否已出现，再选择对应结果。"
      >
        <div className="space-y-3">
          {resolveTarget && (
            <div className="space-y-2 rounded-lg border border-border bg-surface-subtle/60 px-3 py-2.5 text-xs">
              <div className="font-medium text-foreground">
                {String(resolveTarget.payload?.title || drawerBatch?.title_hint || "未命名稿件")}
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <AccountIdentity
                  account={accountById[resolveTarget.account_id]}
                  accountId={resolveTarget.account_id}
                  platform={resolveTarget.platform}
                  displayName={accountNameMap[resolveTarget.account_id] ?? resolveTarget.account_id}
                  size="sm"
                />
                <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                  <span className="tabular-nums">尝试于 {formatBeijingTime(resolveTarget.updated_at)}</span>
                  {resolveTarget.clicked_publish && (
                    <Badge variant="warning" className="px-1.5 py-0 text-[10px]">
                      已触发发布动作
                    </Badge>
                  )}
                </div>
              </div>
            </div>
          )}
          <div>
            <label className="mb-1 block text-xs font-medium">作品链接（可选）</label>
            <Input
              value={resolveUrl}
              onChange={(e) => setResolveUrl(e.target.value)}
              placeholder="https://..."
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium">备注（可选）</label>
            <Input
              value={resolveNote}
              onChange={(e) => setResolveNote(e.target.value)}
              placeholder="已在后台查看作品列表..."
            />
          </div>
          <div className="flex flex-wrap justify-end gap-2 pt-1">
            {resolveTarget && isJobDismissibleAttention(resolveTarget) && (
              <Button
                variant="ghost"
                disabled={actionBusy}
                className="mr-auto text-muted-foreground hover:text-foreground"
                onClick={async () => {
                  const target = resolveTarget;
                  setActionBusy(true);
                  try {
                    await sauApi.dismissJobAttention(target.id, resolveNote);
                    setResolveTarget(null);
                    setResolveUrl("");
                    setResolveNote("");
                    setNotice("已忽略该任务的异常提醒，可在批次详情中随时恢复提醒");
                    onRefresh?.();
                  } catch (err) {
                    setNotice(err instanceof Error ? err.message : String(err));
                  } finally {
                    setActionBusy(false);
                  }
                }}
              >
                <BellOff className="h-3.5 w-3.5" />
                忽略提醒
              </Button>
            )}
            <Button
              variant="ghost"
              disabled={actionBusy}
              onClick={() => {
                setResolveTarget(null);
                setResolveUrl("");
                setResolveNote("");
              }}
            >
              稍后核对
            </Button>
            <Button
              variant="outline"
              disabled={actionBusy}
              onClick={async () => {
                if (!resolveTarget) return;
                setActionBusy(true);
                try {
                  await sauApi.resolveUnknown(resolveTarget.id, {
                    resolution: "failed",
                    note: resolveNote || "已确认未发布",
                  });
                  setResolveTarget(null);
                  setResolveUrl("");
                  setResolveNote("");
                  setNotice("已标记为未发布，现在可以重新投稿");
                  onRefresh?.();
                } finally {
                  setActionBusy(false);
                }
              }}
            >
              确认未发布
            </Button>
            <Button
              disabled={actionBusy}
              onClick={async () => {
                if (!resolveTarget) return;
                setActionBusy(true);
                try {
                  await sauApi.resolveUnknown(resolveTarget.id, {
                    resolution: "success",
                    work_url: resolveUrl || undefined,
                    note: resolveNote || "已确认发布成功",
                  });
                  setResolveTarget(null);
                  setResolveUrl("");
                  setResolveNote("");
                  setNotice("已标记为发布成功");
                  onRefresh?.();
                } finally {
                  setActionBusy(false);
                }
              }}
            >
              确认已发布
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Record manual publish of platform draft */}
      <Dialog
        open={markDraftTarget !== null}
        onClose={() => {
          setMarkDraftTarget(null);
          setMarkDraftUrl("");
        }}
        title="标记平台草稿已发布"
        description="如果你已在平台后台发布该草稿，可在此补充作品链接。"
      >
        <div className="space-y-3 text-xs">
          <div>
            <label className="mb-1 block font-medium">最终作品链接（选填）</label>
            <Input
              value={markDraftUrl}
              onChange={(e) => setMarkDraftUrl(e.target.value)}
              placeholder="https://..."
            />
          </div>
          <div className="flex justify-end gap-2 pt-1">
            <Button variant="outline" onClick={() => setMarkDraftTarget(null)}>
              取消
            </Button>
            <Button
              disabled={actionBusy || !markDraftTarget}
              onClick={async () => {
                if (!markDraftTarget) return;
                setActionBusy(true);
                try {
                  await sauApi.markDraftPublished(markDraftTarget.id, {
                    work_url: markDraftUrl.trim() || undefined,
                  });
                  setNotice("已记录该平台草稿正式发布");
                  setMarkDraftTarget(null);
                  setMarkDraftUrl("");
                  onRefresh?.();
                } catch (err) {
                  setNotice(err instanceof Error ? err.message : String(err));
                } finally {
                  setActionBusy(false);
                }
              }}
            >
              确认已发布
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Delete work dialog */}
      <Dialog
        open={deleteDialogOpen}
        onClose={() => setDeleteDialogOpen(false)}
        title="删除线上已发布作品？"
        description="将调用对应平台的删除指令处理该作品。"
      >
        <div className="space-y-4">
          <div className="flex items-center justify-between rounded-lg border border-border bg-surface-subtle/60 px-3 py-2 text-xs">
            <div>
              <div className="font-medium">彻底永久删除</div>
              <div className="text-[11px] text-muted-foreground">关闭时优先移入平台回收站</div>
            </div>
            <Switch
              aria-label="彻底永久删除"
              checked={deletePermanent}
              onCheckedChange={setDeletePermanent}
            />
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setDeleteDialogOpen(false)}>
              取消
            </Button>
            <Button
              variant="destructive"
              disabled={actionBusy || !selectedJob}
              onClick={async () => {
                if (!selectedJob) return;
                setActionBusy(true);
                try {
                  const res = await sauApi.deleteJobWork(selectedJob.id, deletePermanent);
                  setNotice(res.message);
                  setDeleteDialogOpen(false);
                  setDeletePermanent(false);
                  onRefresh?.();
                } finally {
                  setActionBusy(false);
                }
              }}
            >
              确认执行
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Direct 1-step 7-day cleanup confirmation */}
      <Dialog
        open={showCleanup7DaysConfirm}
        onClose={() => {
          if (!cleanupBusy) setShowCleanup7DaysConfirm(false);
        }}
        title="清理 7 天前的已完成任务？"
        description="仅删除本机 7 天前已结束的任务记录，不影响平台已发作品；进行中、定时与待核对记录会自动保留。"
      >
        <div className="space-y-4 text-xs">
          <div className="rounded-lg border border-border bg-surface-subtle/60 p-3 space-y-1">
            <div className="font-medium text-foreground">
              将清理 {cleanupStats.oldFinishedCount} 条 7 天前已结束批次
            </div>
            {(cleanupStats.activeCount > 0 || cleanupStats.unknownCount > 0) && (
              <div className="text-[11px] text-muted-foreground">
                自动保留 {cleanupStats.activeCount} 条进行中/定时批次
                {cleanupStats.unknownCount > 0
                  ? `，以及 ${cleanupStats.unknownCount} 条结果待确认批次`
                  : ""}
                。
              </div>
            )}
          </div>
          <div className="flex justify-end gap-2">
            <Button
              variant="outline"
              disabled={cleanupBusy}
              onClick={() => setShowCleanup7DaysConfirm(false)}
            >
              取消
            </Button>
            <Button
              variant="destructive"
              disabled={cleanupBusy || cleanupStats.oldFinishedCount === 0}
              onClick={() => void handleBulkCleanup("older_than_days", 7)}
            >
              确认清理
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Full history cleanup dialog */}
      <Dialog
        open={showCleanupDialog}
        onClose={() => {
          if (!cleanupBusy) setShowCleanupDialog(false);
        }}
        title="清理历史任务"
        description="仅删除本机记录，不影响平台已发作品；进行中与定时任务会自动保留。"
      >
        <div className="space-y-3 text-xs">
          <div className="space-y-2">
            {(devDryRunEnabled || cleanupStats.dryCount > 0) && (
              <button
                type="button"
                disabled={cleanupBusy || cleanupStats.dryCount === 0}
                onClick={() => void handleBulkCleanup("dry_run")}
                className="flex w-full items-center justify-between rounded-lg border border-border px-3.5 py-2.5 text-left transition-colors hover:bg-muted/50 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <div>
                  <div className="font-medium text-foreground">仅清理模拟演练记录</div>
                  <div className="text-[11px] text-muted-foreground">不影响任何正式投稿历史</div>
                </div>
                <Badge variant="secondary">{cleanupStats.dryCount} 条</Badge>
              </button>
            )}
            <button
              type="button"
              disabled={cleanupBusy || cleanupStats.oldFinishedCount === 0}
              onClick={() => void handleBulkCleanup("older_than_days", 7)}
              className="flex w-full items-center justify-between rounded-lg border border-border px-3.5 py-2.5 text-left transition-colors hover:bg-muted/50 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <div>
                <div className="font-medium text-foreground">清理 7 天前已结束记录</div>
                <div className="text-[11px] text-muted-foreground">保留最近 7 天内的历史以便复盘</div>
              </div>
              <Badge variant="secondary">{cleanupStats.oldFinishedCount} 条</Badge>
            </button>
            <button
              type="button"
              disabled={cleanupBusy || cleanupStats.finishedCount === 0}
              onClick={() => void handleBulkCleanup("finished")}
              className="flex w-full items-center justify-between rounded-lg border border-rose-200 px-3.5 py-2.5 text-left transition-colors hover:bg-rose-50/70 disabled:cursor-not-allowed disabled:opacity-50 dark:border-rose-900/60 dark:hover:bg-rose-950/30"
            >
              <div>
                <div className="font-medium text-rose-700 dark:text-rose-300">清理全部已结束记录</div>
                <div className="text-[11px] text-muted-foreground">清空已完成、已失败与已取消的批次</div>
              </div>
              <Badge variant="outline">{cleanupStats.finishedCount} 条</Badge>
            </button>
          </div>
          {(cleanupStats.activeCount > 0 || cleanupStats.unknownCount > 0) && (
            <div className="rounded-lg border border-border bg-surface-subtle/60 px-3 py-2 text-[11px] text-muted-foreground">
              将自动保留 {cleanupStats.activeCount} 条进行中/定时批次
              {cleanupStats.unknownCount > 0 ? `，以及 ${cleanupStats.unknownCount} 条结果待确认批次` : ""}。
            </div>
          )}
          <div className="flex justify-end">
            <Button
              variant="outline"
              size="sm"
              disabled={cleanupBusy}
              onClick={() => setShowCleanupDialog(false)}
            >
              关闭
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Bulk Dismiss All Attention Confirmation Dialog */}
      <Dialog
        open={confirmDismissAllOpen}
        onClose={() => {
          if (!actionBusy) setConfirmDismissAllOpen(false);
        }}
        title="忽略全部异常提醒？"
        description="忽略后相关任务将不再计入侧边栏「任务中心」角标与「待处理」列表。"
      >
        <div className="space-y-4 text-xs">
          <div className="space-y-1.5 rounded-lg border border-border bg-surface-subtle/60 p-3">
            <div className="font-medium text-foreground">
              将忽略 {liveCounts.dismissibleAttentionJobs} 个待处理的失败 / 待核对 / 未确认任务
            </div>
            <div className="text-[11px] text-muted-foreground">
              仅隐藏提醒，不会删除历史记录或修改任务结果，也仍保留防重发保护；你随时可在批次详情中点击「恢复提醒」、重试或人工核对。
            </div>
            {liveCounts.waitingHuman > 0 && (
              <div className="text-[11px] text-amber-700 dark:text-amber-300">
                当前有 {liveCounts.waitingHuman} 个待扫码验证任务将被自动保留，不会被忽略。
              </div>
            )}
          </div>
          <div className="flex justify-end gap-2">
            <Button
              variant="outline"
              disabled={actionBusy}
              onClick={() => setConfirmDismissAllOpen(false)}
            >
              取消
            </Button>
            <Button
              disabled={actionBusy || liveCounts.dismissibleAttentionJobs === 0}
              onClick={() => void handleConfirmDismissAll()}
            >
              确认忽略
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Bulk Delete Selected Confirmation Dialog */}
      <Dialog
        open={confirmBulkDeleteIds !== null}
        onClose={() => {
          if (!actionBusy) setConfirmBulkDeleteIds(null);
        }}
        title="确认批量删除选中任务记录？"
        description="仅删除本机记录以释放空间，不影响平台已发作品。"
      >
        <div className="space-y-4 text-xs">
          {bulkDeleteModalStats && (
            <div className="space-y-1.5 rounded-lg border border-border bg-surface-subtle/60 p-3">
              <div className="font-medium text-foreground">
                将删除 {bulkDeleteModalStats.batchCount} 个批次（共 {bulkDeleteModalStats.jobsCount} 个子任务）
              </div>
              {bulkDeleteModalStats.skippedActive > 0 && (
                <div className="text-[11px] text-muted-foreground">
                  已自动保留 {bulkDeleteModalStats.skippedActive} 个进行中/定时/待验证批次。
                </div>
              )}
              {bulkDeleteModalStats.hasUnknown && (
                <div className="mt-1 rounded border border-amber-300 bg-amber-50/70 px-2 py-1.5 text-[11px] text-amber-900 dark:border-amber-900 dark:bg-amber-950/35 dark:text-amber-200">
                  注意：所选批次中包含「结果待确认」任务，删除后将无法在此继续核对，请确认已在平台后台检查完毕。
                </div>
              )}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <Button
              variant="outline"
              disabled={actionBusy}
              onClick={() => setConfirmBulkDeleteIds(null)}
            >
              取消
            </Button>
            <Button
              variant="destructive"
              disabled={actionBusy || !confirmBulkDeleteIds?.length}
              onClick={() => void handleConfirmBulkDelete()}
            >
              确认删除
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Single Batch Delete Confirmation */}
      <Dialog
        open={deleteTargetBatch !== null}
        onClose={() => {
          if (!actionBusy) setDeleteTargetBatch(null);
        }}
        title="确认删除该条任务记录？"
        description="仅删除本机记录，不影响平台已发作品。"
      >
        <div className="space-y-4 text-xs">
          {deleteTargetBatch && (
            <div className="space-y-1.5 rounded-lg border border-border bg-surface-subtle/60 p-3">
              <div className="font-medium text-foreground">
                {deleteTargetBatch.title_hint || deleteTargetBatch.id}
              </div>
              <div className="text-[11px] text-muted-foreground">
                共 {deleteTargetBatch.jobs.length} 个子任务
              </div>
              {deleteTargetBatch.jobs.some((j) => j.status === "unknown") && (
                <div className="mt-1 rounded border border-amber-300 bg-amber-50/70 px-2 py-1.5 text-[11px] text-amber-900 dark:border-amber-900 dark:bg-amber-950/35 dark:text-amber-200">
                  注意：该批次包含「结果待确认」任务，删除后将无法在此继续核对，请确认已在平台后台检查完毕。
                </div>
              )}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <Button
              variant="outline"
              disabled={actionBusy}
              onClick={() => setDeleteTargetBatch(null)}
            >
              取消
            </Button>
            <Button
              variant="destructive"
              disabled={actionBusy || !deleteTargetBatch}
              onClick={async () => {
                if (!deleteTargetBatch) return;
                const target = deleteTargetBatch;
                setActionBusy(true);
                try {
                  await sauApi.deleteBatch(target.id);
                  setDeleteTargetBatch(null);
                  setDrawerBatchId((prev) => (prev === target.id ? null : prev));
                  setNotice(`已删除任务记录「${target.title_hint || target.id}」`);
                  onRefresh?.();
                } catch (err) {
                  setNotice(err instanceof Error ? err.message : String(err));
                } finally {
                  setActionBusy(false);
                }
              }}
            >
              确认删除
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Confirm relink with changed media content before retrying */}
      <Dialog
        open={pendingRelinkConfirm !== null}
        onClose={() => setPendingRelinkConfirm(null)}
        title="确认更换为不同的视频文件？"
        description="所选视频与原文件不同，确认使用新视频并沿用原标题和封面继续发布吗？"
      >
        <div className="space-y-4 text-xs">
          {pendingRelinkConfirm && (
            <div className="space-y-1 rounded-lg border border-amber-300 bg-amber-50/70 p-3 text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
              <div>原稿件：{pendingRelinkConfirm.title}</div>
              <div>新文件：{pendingRelinkConfirm.info.filename}</div>
            </div>
          )}
          <div className="flex justify-end gap-2">
            <Button
              variant="outline"
              disabled={actionBusy}
              onClick={() => setPendingRelinkConfirm(null)}
            >
              取消
            </Button>
            <Button
              disabled={actionBusy || !pendingRelinkConfirm}
              onClick={async () => {
                if (!pendingRelinkConfirm) return;
                const target = pendingRelinkConfirm;
                setActionBusy(true);
                try {
                  await executeRelinkAndRetry(target);
                  setPendingRelinkConfirm(null);
                } catch (err) {
                  setNotice(err instanceof Error ? err.message : String(err));
                } finally {
                  setActionBusy(false);
                }
              }}
            >
              确认更换并重投
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
