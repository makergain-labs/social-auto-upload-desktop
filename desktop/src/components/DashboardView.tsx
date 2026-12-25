import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { MOTION_SPRINGS, MOTION_TRANSITIONS } from "@/lib/motion";
import {
  AlertTriangle,
  ArrowRight,
  CalendarDays,
  CheckCircle2,
  ExternalLink,
  FileEdit,
  FileText,
  Film,
  Headphones,
  Images,
  Plus,
  RefreshCw,
  Sparkles,
  TrendingUp,
  Users,
  X,
} from "lucide-react";
import { AddAccountDialog } from "@/components/AddAccountDialog";
import { PlatformIcon, getGroupColor } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { TabsBar } from "@/components/ui/tabs";
import {
  CONTENT_TYPE_LABELS,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
  type AnalyticsOverview,
  type ContentType,
  type LocalDraft,
  type PublishBatch,
  type PublishJob,
  type TelemetryStateResponse,
  type TrendRange,
} from "@/lib/api";

const TELEMETRY_INVITE_DISMISSED_KEY = "sau_telemetry_invite_dismissed_v1";
const TELEMETRY_MILESTONE_ACK_KEY = "sau_telemetry_milestone_ack_v1";
const AI_CONNECT_GUIDE_DISMISSED_KEY = "sau_ai_connect_guide_dismissed_v1";
const CONTRIBUTION_MILESTONES = [100, 50, 10] as const;

function dashboardDraftIcon(ct: ContentType) {
  if (ct === "image_note") return Images;
  if (ct === "article") return FileText;
  if (ct === "audio") return Headphones;
  return Film;
}

function resolveDashboardDraftTitle(draft: LocalDraft): string {
  const t = draft.title?.trim();
  if (t) return t;
  if (draft.content_type === "article") {
    const body = String(draft.data?.articleBody ?? "");
    const m = body.match(/^\s*#\s+(.+)$/m);
    if (m?.[1]?.trim()) return m[1].trim();
  }
  return "未命名草稿";
}

const TREND_RANGES: Array<{ key: TrendRange; label: string }> = [
  { key: "7d", label: "7天" },
  { key: "30d", label: "30天" },
  { key: "90d", label: "90天" },
  { key: "365d", label: "365天" },
  { key: "all", label: "累计" },
];

type MetricMode = "works" | "jobs";
type ChartMode = "total" | "group";

const SERIES_PALETTE = [
  "#2563eb",
  "#059669",
  "#d97706",
  "#7c3aed",
  "#e11d48",
  "#0891b2",
];

function currentBeijingMonth(): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
  }).formatToParts(new Date());
  const y = parts.find((p) => p.type === "year")?.value ?? "2026";
  const m = parts.find((p) => p.type === "month")?.value ?? "01";
  return `${y}-${m}`;
}

function isJobDryRun(job: PublishJob): boolean {
  if (Boolean(job.payload?.dry_run)) return true;
  if (job.work_id?.startsWith("dryrun_")) return true;
  if (job.work_url?.includes("dry-run.sadou.local") || job.work_url?.includes("dry-run.sau-desktop.local")) return true;
  return false;
}

export function DashboardView({
  batches,
  groups,
  accounts,
  drafts = [],
  progressMap,
  telemetryState,
  onTelemetryStateChange,
  onRefresh,
  onOpenLogsCenter,
  onNavigateCalendar,
  onOpenDraft,
  onNavigateDrafts,
  onOpenSettings,
  onOpenAiSettings,
}: {
  batches: PublishBatch[];
  groups: AccountGroup[];
  accounts: Account[];
  drafts?: LocalDraft[];
  progressMap: Record<string, { percent: number; phase: string }>;
  telemetryState?: TelemetryStateResponse | null;
  onTelemetryStateChange?: (next: TelemetryStateResponse) => void;
  onRefresh: () => void | Promise<void>;
  onOpenLogsCenter: (batchId?: string, jobId?: string, onlyAttention?: boolean) => void;
  onNavigateCalendar: () => void;
  onOpenDraft?: (draft: LocalDraft) => void;
  onNavigateDrafts?: () => void;
  onOpenSettings?: () => void;
  onOpenAiSettings?: () => void;
}) {
  const [metricMode, setMetricMode] = useState<MetricMode>("works");
  const [chartMode, setChartMode] = useState<ChartMode>("total");
  const [trendRange, setTrendRange] = useState<TrendRange>("30d");
  const [groupFilter, setGroupFilter] = useState<string>("all");
  const [contentFilter, setContentFilter] = useState<string>("all");
  const [overview, setOverview] = useState<AnalyticsOverview | null>(null);
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  const [showAddAccount, setShowAddAccount] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [telemetryBusy, setTelemetryBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshSeq, setRefreshSeq] = useState(0);
  const [refreshFeedback, setRefreshFeedback] = useState<"idle" | "done" | "error">("idle");
  const mountedRef = useRef(true);
  const kpiMountedRef = useRef(false);
  const feedbackTimerRef = useRef<number | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    kpiMountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (feedbackTimerRef.current !== null) {
        window.clearTimeout(feedbackTimerRef.current);
        feedbackTimerRef.current = null;
      }
    };
  }, []);
  const [inviteDismissed, setInviteDismissed] = useState<boolean>(() => {
    try {
      return localStorage.getItem(TELEMETRY_INVITE_DISMISSED_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [aiGuideDismissed, setAiGuideDismissed] = useState<boolean>(() => {
    try {
      return localStorage.getItem(AI_CONNECT_GUIDE_DISMISSED_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [milestoneAck, setMilestoneAck] = useState<number>(() => {
    try {
      return Number(localStorage.getItem(TELEMETRY_MILESTONE_ACK_KEY) || "0") || 0;
    } catch {
      return 0;
    }
  });

  const hasRealSuccess = useMemo(
    () =>
      batches.some((b) =>
        b.jobs.some((j) => !isJobDryRun(j) && j.status === "success"),
      ),
    [batches],
  );

  const loadAnalytics = useCallback(async (): Promise<boolean> => {
    try {
      const data = await sauApi.getAnalyticsOverview({
        range: trendRange,
        month: currentBeijingMonth(),
        group_id: groupFilter,
        content_type: contentFilter,
      });
      setOverview(data);
      return true;
    } catch {
      // handled gracefully by top-level banner
      return false;
    }
  }, [contentFilter, groupFilter, trendRange]);

  const handleManualRefresh = useCallback(async () => {
    if (refreshing) return;
    if (feedbackTimerRef.current !== null) {
      window.clearTimeout(feedbackTimerRef.current);
      feedbackTimerRef.current = null;
    }
    setHoveredIdx(null);
    setRefreshFeedback("idle");
    setRefreshing(true);
    const startedAt = Date.now();
    const [refreshRes, analyticsRes] = await Promise.allSettled([
      Promise.resolve(onRefresh()),
      loadAnalytics(),
    ]);
    const remaining = Math.max(0, 450 - (Date.now() - startedAt));
    if (remaining > 0) {
      await new Promise((resolve) => window.setTimeout(resolve, remaining));
    }
    if (!mountedRef.current) return;
    setRefreshing(false);
    const ok =
      refreshRes.status === "fulfilled" &&
      analyticsRes.status === "fulfilled" &&
      analyticsRes.value === true;
    if (ok) {
      setRefreshSeq((n) => n + 1);
      setRefreshFeedback("done");
    } else {
      setRefreshFeedback("error");
    }
    feedbackTimerRef.current = window.setTimeout(() => {
      if (mountedRef.current) setRefreshFeedback("idle");
    }, 1800);
  }, [loadAnalytics, onRefresh, refreshing]);

  useEffect(() => {
    void loadAnalytics();
  }, [loadAnalytics, batches]);

  const groupColorMap = useMemo(() => {
    const map: Record<string, string> = { __ungrouped__: "#64748b" };
    groups.forEach((g, idx) => {
      map[g.id] = SERIES_PALETTE[idx % SERIES_PALETTE.length];
    });
    return map;
  }, [groups]);

  const scheduledOrActiveJobs = useMemo(() => {
    const rows: Array<{ batch: PublishBatch; job: PublishJob }> = [];
    for (const b of batches) {
      for (const j of b.jobs) {
        if (isJobDryRun(j)) continue;
        if (["running", "queued"].includes(j.status)) {
          rows.push({ batch: b, job: j });
        }
      }
    }
    return rows;
  }, [batches]);

  // First-time onboarding experience when no accounts exist yet
  if (accounts.length === 0) {
    return (
      <div className="space-y-6">
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">欢迎使用撒豆自动投稿</h1>
            <p className="mt-1 text-sm text-muted-foreground">
              所有账号登录态与草稿均保存在你的电脑本地，安全隔离不串号。
            </p>
          </div>
        </div>

        <Card className="border-primary/20 bg-gradient-to-br from-card to-surface-subtle">
          <CardHeader className="pb-4">
            <CardTitle className="text-xl">发布你的第一条作品</CardTitle>
            <CardDescription className="text-sm">
              只需三步，即可安全地把视频、图文或文章分发到多个平台。
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-6">
            <div className="grid gap-4 md:grid-cols-3">
              {[
                {
                  step: "1",
                  title: "添加创作者账号",
                  desc: "选择平台并扫码登录，每个账号拥有独立浏览器空间。",
                  icon: Users,
                },
                {
                  step: "2",
                  title: "选择视频或图文",
                  desc: "拖入素材自动填入标题与封面比例，支持随时自动保稿。",
                  icon: CalendarDays,
                },
                {
                  step: "3",
                  title: "检查并确认发布",
                  desc: "发布前自动检查标题、封面与登录状态，确认无误后一键多端发稿。",
                  icon: CheckCircle2,
                },
              ].map((item) => {
                const Icon = item.icon;
                return (
                  <div
                    key={item.step}
                    className="rounded-xl border border-border bg-card p-4 shadow-2xs"
                  >
                    <div className="mb-2.5 flex items-center gap-2">
                      <span className="flex h-6 w-6 items-center justify-center rounded-full bg-primary text-xs font-semibold text-primary-foreground">
                        {item.step}
                      </span>
                      <Icon className="h-4 w-4 text-muted-foreground" />
                    </div>
                    <div className="text-sm font-semibold">{item.title}</div>
                    <p className="mt-1 text-xs leading-relaxed text-muted-foreground">{item.desc}</p>
                  </div>
                );
              })}
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <Button size="lg" onClick={() => setShowAddAccount(true)}>
                <Plus className="h-4 w-4" />
                添加第一个账号
              </Button>
              {onOpenAiSettings && (
                <Button variant="outline" size="lg" onClick={onOpenAiSettings}>
                  <Sparkles className="h-4 w-4" />
                  想用 Codex / Claude Code 自动发片？前往 AI 接入
                  <ArrowRight className="h-4 w-4" />
                </Button>
              )}
            </div>
          </CardContent>
        </Card>

        <AddAccountDialog
          open={showAddAccount}
          onClose={() => setShowAddAccount(false)}
          groups={groups}
          onCreated={() => onRefresh()}
        />
      </div>
    );
  }

  const kpi = overview?.kpi;
  const monthValue =
    metricMode === "works"
      ? (kpi?.month_published_works ?? 0)
      : (kpi?.month_published_jobs ?? 0);
  const totalPublishedValue =
    metricMode === "works"
      ? (kpi?.published_works ?? 0)
      : (kpi?.published_jobs ?? 0);
  const last7Value =
    metricMode === "works"
      ? (kpi?.last_7d_published_works ?? 0)
      : (kpi?.last_7d_published_jobs ?? 0);
  const prev7Value =
    metricMode === "works"
      ? (kpi?.prev_7d_published_works ?? 0)
      : (kpi?.prev_7d_published_jobs ?? 0);
  const delta7 = last7Value - prev7Value;
  const metricUnit = metricMode === "works" ? "个作品" : "条分发";
  const hasTerminal = Boolean(kpi?.has_terminal_jobs);
  const scheduledCount = kpi?.scheduled_jobs ?? 0;
  const platformDraftCount = kpi?.platform_draft_jobs ?? 0;

  const trend = overview?.trend ?? [];
  const chartW = 760;
  const chartH = 220;
  const padL = 36;
  const padR = 18;
  const padT = 18;
  const padB = 30;
  const innerW = chartW - padL - padR;
  const innerH = chartH - padT - padB;

  const seriesList = (() => {
    if (chartMode === "total") {
      const totalPts = trend.map((p) => (metricMode === "works" ? p.total_works : p.total_jobs));
      const okPts = trend.map((p) => (metricMode === "works" ? p.success_works : p.success_jobs));
      return [
        { key: "total", label: metricMode === "works" ? "正式提交" : "正式分发", color: "#18181b", values: totalPts, dashed: false, area: true },
        { key: "success", label: metricMode === "works" ? "全部成功" : "成功分发", color: "#059669", values: okPts, dashed: true, area: false },
      ];
    }
    const visibleGroups = groupFilter === "all" ? groups : groups.filter((g) => g.id === groupFilter);
    return visibleGroups.map((g) => ({
      key: g.id,
      label: g.name,
      color: groupColorMap[g.id] ?? "#2563eb",
      values: trend.map((p) => {
        const cell = p.by_group[g.id];
        return cell ? (metricMode === "works" ? cell.works : cell.jobs) : 0;
      }),
      dashed: false,
      area: false,
    }));
  })();

  let maxRaw = 0;
  for (const s of seriesList) {
    for (const v of s.values) if (v > maxRaw) maxRaw = v;
  }
  const maxVal = Math.max(4, Math.ceil(maxRaw * 1.2));
  const xPos = (idx: number) =>
    trend.length <= 1 ? padL + innerW / 2 : padL + (idx / (trend.length - 1)) * innerW;
  const yPos = (val: number) => padT + innerH - (val / maxVal) * innerH;
  const yTicks = Array.from({ length: 5 }, (_, i) => Math.round((maxVal * i) / 4));
  const buildPath = (values: number[]) =>
    values.map((v, i) => `${i === 0 ? "M" : "L"} ${xPos(i).toFixed(1)} ${yPos(v).toFixed(1)}`).join(" ");
  const buildAreaPath = (values: number[]) => {
    if (values.length === 0) return "";
    return `${buildPath(values)} L ${xPos(values.length - 1).toFixed(1)} ${(padT + innerH).toFixed(1)} L ${xPos(0).toFixed(1)} ${(padT + innerH).toFixed(1)} Z`;
  };
  const hoveredPoint = hoveredIdx !== null ? trend[hoveredIdx] : undefined;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">工作台</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            查看排期计划与正式发布趋势。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={refreshing}
            aria-busy={refreshing}
            className="min-w-[82px]"
            onClick={() => void handleManualRefresh()}
          >
            <motion.span
              key={refreshing ? "spin" : refreshFeedback}
              initial={{ opacity: 0.4, scale: 0.85 }}
              animate={{ opacity: 1, scale: 1 }}
              transition={MOTION_SPRINGS.iconSwap}
              className="inline-flex items-center gap-1.5"
            >
              {refreshing ? (
                <>
                  <RefreshCw className="h-3.5 w-3.5 animate-spin" />
                  刷新中
                </>
              ) : refreshFeedback === "done" ? (
                <>
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
                  已刷新
                </>
              ) : refreshFeedback === "error" ? (
                <>
                  <AlertTriangle className="h-3.5 w-3.5 text-amber-600" />
                  刷新失败
                </>
              ) : (
                <>
                  <RefreshCw className="h-3.5 w-3.5" />
                  刷新
                </>
              )}
            </motion.span>
          </Button>
        </div>
      </div>

      {/* Golden Moment 1: First Real Publish Success Invitation */}
      <AnimatePresence initial={false}>
        {hasRealSuccess &&
          telemetryState &&
          !telemetryState.settings.share_anonymous_telemetry &&
          !inviteDismissed && (
            <motion.div
              key="telemetry-invite"
              initial={{ opacity: 0, y: -6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6, transition: MOTION_TRANSITIONS.exit }}
              transition={MOTION_TRANSITIONS.disclosure}
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-3 text-xs text-emerald-950 dark:border-emerald-900/60 dark:bg-emerald-950/35 dark:text-emerald-100"
            >
              <div className="flex min-w-0 flex-1 items-start gap-2.5">
                <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                <div className="leading-relaxed">
                  <strong className="font-semibold">恭喜完成正式投稿！</strong>
                  开启匿名成功率统计，帮助大家及时发现平台异常，同时解锁 3 套专属文章排版主题。
                </div>
              </div>
              <div className="flex shrink-0 flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  disabled={telemetryBusy}
                  onClick={async () => {
                    setTelemetryBusy(true);
                    try {
                      const next = await sauApi.saveTelemetrySettings({
                        share_anonymous_telemetry: true,
                      });
                      onTelemetryStateChange?.(next);
                    } finally {
                      setTelemetryBusy(false);
                    }
                  }}
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  立即开启共建
                </Button>
                {onOpenSettings && (
                  <Button variant="outline" size="sm" onClick={onOpenSettings}>
                    前往设置
                  </Button>
                )}
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setInviteDismissed(true);
                    try {
                      localStorage.setItem(TELEMETRY_INVITE_DISMISSED_KEY, "1");
                    } catch {
                      // ignore
                    }
                  }}
                >
                  暂不提醒
                </Button>
              </div>
            </motion.div>
          )}
      </AnimatePresence>

      {/* Milestone Thank-You Strip */}
      {telemetryState?.settings.share_anonymous_telemetry && (() => {
        const totalContrib =
          (telemetryState.settings.sent_publish_count ?? 0) +
          (telemetryState.settings.sent_crash_count ?? 0);
        const reached = CONTRIBUTION_MILESTONES.find((m) => totalContrib >= m);
        if (!reached || reached <= milestoneAck) return null;
        return (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200/80 bg-emerald-50/60 px-4 py-2.5 text-xs text-emerald-950 dark:border-emerald-900/60 dark:bg-emerald-950/30 dark:text-emerald-100">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
              <span>
                感谢你累计匿名守护 23 平台 <strong className="tabular-nums">{totalContrib}</strong> 次！你的信号正在帮助社区第一时间发现平台改版。
              </span>
            </div>
            <div className="flex items-center gap-2">
              <a
                href={`https://github.com/${telemetryState.github_repo ?? "makergain-labs/social-auto-upload-desktop"}/discussions`}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 font-medium underline-offset-2 hover:underline"
              >
                共建者墙签名
                <ExternalLink className="h-3 w-3" />
              </a>
              <button
                type="button"
                aria-label="关闭里程碑感谢"
                className="rounded p-0.5 text-emerald-800/70 hover:bg-emerald-200/40 dark:text-emerald-200/70"
                onClick={() => {
                  setMilestoneAck(reached);
                  try {
                    localStorage.setItem(TELEMETRY_MILESTONE_ACK_KEY, String(reached));
                  } catch {
                    // ignore
                  }
                }}
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        );
      })()}

      <div
        className={`space-y-6 transition-opacity duration-200 ${
          refreshing ? "opacity-60" : "opacity-100"
        }`}
      >
      {/* Normal scheduled & in-progress jobs kept strictly separate from anomalies */}
      {scheduledOrActiveJobs.length > 0 && (
        <Card>
          <CardHeader className="flex-row items-center justify-between space-y-0 pb-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <CalendarDays className="h-4 w-4 text-sky-600" />
              今日与近期发布计划 / 进行中（{scheduledOrActiveJobs.length}）
            </CardTitle>
            <Button variant="ghost" size="sm" onClick={onNavigateCalendar}>
              打开发布日历
              <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          </CardHeader>
          <CardContent className="space-y-2">
            {scheduledOrActiveJobs.slice(0, 6).map(({ batch, job }) => {
              const prog = progressMap[job.id];
              const dueRaw = String(job.payload?.scheduled_at ?? batch.scheduled_at ?? "").trim();
              const dueText = dueRaw
                ? new Date(dueRaw).toLocaleString("zh-CN", {
                    timeZone: "Asia/Shanghai",
                    month: "2-digit",
                    day: "2-digit",
                    hour: "2-digit",
                    minute: "2-digit",
                    hour12: false,
                  })
                : "";
              const isPlatformSched = job.payload?.schedule_strategy === "platform";
              return (
                <div
                  key={job.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-surface-subtle/40 px-3 py-2 text-xs"
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <PlatformIcon platform={job.platform} size="xs" />
                    <Badge variant={job.status === "running" ? "info" : job.paused ? "warning" : "outline"}>
                      {job.status === "running"
                        ? "执行中"
                        : job.paused
                          ? "已暂停"
                          : dueText
                            ? "已排期"
                            : "排队中"}
                    </Badge>
                    <span className="truncate font-medium">{batch.title_hint || "未命名稿件"}</span>
                    <span className="text-muted-foreground">
                      · {PLATFORM_LABELS[job.platform] ?? job.platform}
                    </span>
                    {dueText && (
                      <span className="tabular-nums text-muted-foreground">
                        {dueText}（{isPlatformSched ? "平台排期" : "本机排期"}）
                      </span>
                    )}
                    {job.status === "running" && prog && (
                      <span className="tabular-nums text-muted-foreground">{prog.percent}%</span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    {!job.clicked_publish && (
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busyId === job.id}
                        onClick={async () => {
                          setBusyId(job.id);
                          try {
                            await sauApi.cancelJob(job.id, "用户在工作台取消任务");
                            onRefresh();
                            await loadAnalytics();
                          } finally {
                            setBusyId(null);
                          }
                        }}
                      >
                        取消
                      </Button>
                    )}
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => onOpenLogsCenter(batch.id, job.id)}
                    >
                      查看详情
                    </Button>
                  </div>
                </div>
              );
            })}
          </CardContent>
        </Card>
      )}

      {/* Resume unfinished local drafts */}
      {drafts.length > 0 && (
        <Card>
          <CardHeader className="flex-row items-center justify-between space-y-0 pb-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <FileEdit className="h-4 w-4 text-muted-foreground" />
              继续未完成草稿（{drafts.length}）
            </CardTitle>
            {onNavigateDrafts && (
              <Button variant="ghost" size="sm" onClick={onNavigateDrafts}>
                查看全部草稿
                <ArrowRight className="h-3.5 w-3.5" />
              </Button>
            )}
          </CardHeader>
          <CardContent className="space-y-2">
            {drafts.slice(0, 3).map((draft) => {
              const Icon = dashboardDraftIcon(draft.content_type);
              const updatedText = draft.updated_at
                ? new Date(draft.updated_at).toLocaleString("zh-CN", {
                    timeZone: "Asia/Shanghai",
                    month: "2-digit",
                    day: "2-digit",
                    hour: "2-digit",
                    minute: "2-digit",
                    hour12: false,
                  })
                : "";
              return (
                <div
                  key={draft.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-surface-subtle/40 px-3 py-2 text-xs"
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <Icon className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                    <span className="truncate font-medium">
                      {resolveDashboardDraftTitle(draft)}
                    </span>
                    <Badge variant="outline" className="text-[10px]">
                      {CONTENT_TYPE_LABELS[draft.content_type] ?? draft.content_type}
                    </Badge>
                    {updatedText && (
                      <span className="tabular-nums text-muted-foreground">{updatedText}</span>
                    )}
                  </div>
                  {onOpenDraft && (
                    <Button variant="outline" size="sm" onClick={() => onOpenDraft(draft)}>
                      继续编辑
                    </Button>
                  )}
                </div>
              );
            })}
          </CardContent>
        </Card>
      )}

      {/* KPI Cards */}
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        {[
          {
            label: `${overview?.calendar.month_num ?? ""}月已发布`,
            value: monthValue,
            hint: `累计 ${totalPublishedValue} ${metricUnit} · 已排期 ${scheduledCount}${platformDraftCount > 0 ? ` · 平台草稿 ${platformDraftCount}` : ""}`,
          },
          {
            label: "近 7 天已发布",
            value: last7Value,
            hint:
              delta7 === 0
                ? "与前 7 天持平"
                : delta7 > 0
                  ? `较前 7 天 +${delta7}`
                  : `较前 7 天 ${delta7}`,
          },
          {
            label: "正式成功率",
            value: hasTerminal ? `${kpi?.success_rate ?? 0}%` : "暂无数据",
            hint: hasTerminal
              ? `成功 ${kpi?.success_jobs_total ?? 0} / 共 ${kpi?.terminal_jobs_total ?? 0} 次${(kpi?.unknown_jobs ?? 0) > 0 ? `（含待确认 ${kpi?.unknown_jobs}）` : ""}`
              : "仅统计正式公开发布结果",
            onClick: () => onOpenLogsCenter(),
          },
          {
            label: "需关注异常",
            value: kpi?.attention_jobs ?? 0,
            hint: `另有 ${scheduledCount} 条正常排期 · 点击筛选异常`,
            highlight: (kpi?.attention_jobs ?? 0) > 0,
            onClick: () => {
              onOpenLogsCenter(undefined, undefined, true);
            },
          },
        ].map((metric) => (
          <Card
            key={metric.label}
            onClick={metric.onClick}
            className={`${
              metric.highlight
                ? "border-amber-300/80 bg-amber-50/30 dark:border-amber-900 dark:bg-amber-950/15"
                : "hover:border-foreground/20"
            } ${metric.onClick ? "cursor-pointer" : ""}`}
          >
            <CardHeader className="pb-2">
              <CardDescription>{metric.label}</CardDescription>
              <CardTitle className="text-2xl font-semibold tabular-nums tracking-tight sm:text-3xl">
                <motion.span
                  key={`${metricMode}-${groupFilter}-${contentFilter}-${refreshSeq}-${metric.value}`}
                  initial={kpiMountedRef.current ? { opacity: 0.45, y: 4 } : false}
                  animate={{ opacity: 1, y: 0 }}
                  transition={MOTION_TRANSITIONS.number}
                  className="inline-block"
                >
                  {metric.value}
                </motion.span>
              </CardTitle>
            </CardHeader>
            <CardContent>
              <p className="text-xs text-muted-foreground">{metric.hint}</p>
            </CardContent>
          </Card>
        ))}
      </div>

      {/* Trend Line Chart */}
      <Card>
        <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0 pb-3">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <TrendingUp className="h-4 w-4" />
              正式发布趋势
            </CardTitle>
            <CardDescription className="mt-1">
              {metricMode === "works" ? "按作品数统计" : "按平台分发数统计"} · 按北京时间汇总
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <TabsBar
              layoutId="dashboard-metric-mode"
              value={metricMode}
              onChange={(v) => setMetricMode(v as MetricMode)}
              options={[
                { value: "works", label: "作品数" },
                { value: "jobs", label: "分发数" },
              ]}
            />
            <TabsBar
              layoutId="chart-series-mode"
              value={chartMode}
              onChange={(v) => setChartMode(v as ChartMode)}
              options={[
                { value: "total", label: "总趋势" },
                { value: "group", label: "按分组" },
              ]}
            />
            <div className="inline-flex rounded-lg border border-border bg-muted/60 p-0.5 text-xs">
              {TREND_RANGES.map((opt) => {
                const active = trendRange === opt.key;
                return (
                  <button
                    key={opt.key}
                    type="button"
                    onClick={() => setTrendRange(opt.key)}
                    className={`relative rounded-md px-2.5 py-1 transition-colors active:scale-[0.97] ${
                      active
                        ? "font-medium text-foreground"
                        : "text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {active && (
                      <motion.span
                        layoutId="dashboard-trend-range"
                        transition={MOTION_SPRINGS.indicator}
                        className="absolute inset-0 rounded-md bg-background shadow-2xs"
                      />
                    )}
                    <span className="relative z-10">{opt.label}</span>
                  </button>
                );
              })}
            </div>
          </div>
        </CardHeader>

        <CardContent className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            {groups.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setGroupFilter("all")}
                  className={`rounded-full border px-2.5 py-0.5 transition-colors active:scale-[0.97] ${
                    groupFilter === "all"
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-card text-muted-foreground hover:text-foreground"
                  }`}
                >
                  全部分组
                </button>
                {groups.map((g) => (
                  <button
                    key={g.id}
                    type="button"
                    onClick={() => setGroupFilter(g.id)}
                    className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 transition-colors active:scale-[0.97] ${
                      groupFilter === g.id
                        ? "border-primary bg-primary text-primary-foreground"
                        : "border-border bg-card text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    <span
                      className="h-1.5 w-1.5 rounded-full"
                      style={{ backgroundColor: groupFilter === g.id ? "currentColor" : getGroupColor(g.id) }}
                    />
                    {g.name}
                  </button>
                ))}
              </div>
            )}
            <div className="flex flex-wrap items-center gap-1">
              {(["all", "video", "image_note", "article", "audio"] as const).map((ct) => (
                <button
                  key={ct}
                  type="button"
                  onClick={() => setContentFilter(ct)}
                  className={`rounded border px-2 py-0.5 transition-colors active:scale-[0.97] ${
                    contentFilter === ct
                      ? "border-foreground/40 bg-secondary font-medium text-foreground"
                      : "border-border text-muted-foreground hover:text-foreground"
                  }`}
                >
                  {ct === "all" ? "全部" : CONTENT_TYPE_LABELS[ct]}
                </button>
              ))}
            </div>
          </div>

          <div
            className="relative w-full overflow-x-auto"
            onMouseLeave={() => setHoveredIdx(null)}
          >
            <svg viewBox={`0 0 ${chartW} ${chartH}`} className="h-[220px] w-full min-w-[520px] select-none">
              <defs>
                <linearGradient id="sauTrendGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="currentColor" stopOpacity="0.14" />
                  <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
                </linearGradient>
              </defs>
              {yTicks.map((tick) => {
                const y = yPos(tick);
                return (
                  <g key={tick}>
                    <line
                      x1={padL}
                      y1={y}
                      x2={chartW - padR}
                      y2={y}
                      stroke="currentColor"
                      strokeOpacity="0.08"
                      strokeDasharray={tick === 0 ? undefined : "3 3"}
                    />
                    <text x={padL - 8} y={y + 3} textAnchor="end" className="fill-muted-foreground text-[10px] tabular-nums">
                      {tick}
                    </text>
                  </g>
                );
              })}
              {seriesList
                .filter((s) => s.area && s.values.length > 0)
                .map((s) => (
                  <path key={`${s.key}-area`} d={buildAreaPath(s.values)} fill="url(#sauTrendGrad)" className="text-foreground" />
                ))}
              {seriesList.map((s) => (
                <motion.path
                  key={`${s.key}-${trendRange}-${metricMode}-${refreshSeq}`}
                  d={buildPath(s.values)}
                  fill="none"
                  stroke={s.key === "total" ? "currentColor" : s.color}
                  strokeWidth={s.key === "total" ? 2.2 : 2}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeDasharray={s.dashed ? "5 4" : undefined}
                  className={s.key === "total" ? "text-foreground" : undefined}
                  initial={{ pathLength: 0, opacity: 0.4 }}
                  animate={{ pathLength: 1, opacity: 1 }}
                  transition={MOTION_TRANSITIONS.chartLine}
                />
              ))}
              {hoveredIdx !== null && trend[hoveredIdx] && (
                <g className="pointer-events-none">
                  <line
                    x1={xPos(hoveredIdx)}
                    y1={padT}
                    x2={xPos(hoveredIdx)}
                    y2={padT + innerH}
                    stroke="currentColor"
                    strokeOpacity="0.18"
                    strokeDasharray="3 3"
                  />
                  {seriesList.map((s) => {
                    const val = s.values[hoveredIdx];
                    if (typeof val !== "number") return null;
                    return (
                      <circle
                        key={`dot-${s.key}`}
                        cx={xPos(hoveredIdx)}
                        cy={yPos(val)}
                        r={3.5}
                        fill="var(--card)"
                        stroke={s.key === "total" ? "currentColor" : s.color}
                        strokeWidth={2}
                        className={s.key === "total" ? "text-foreground" : undefined}
                      />
                    );
                  })}
                </g>
              )}
              {trend.map((pt, i) => {
                const step = trend.length <= 14 ? 1 : Math.ceil(trend.length / 8);
                if (i !== 0 && i !== trend.length - 1 && i % step !== 0) return null;
                return (
                  <text key={pt.date} x={xPos(i)} y={chartH - 8} textAnchor="middle" className="fill-muted-foreground text-[10px] tabular-nums">
                    {pt.label}
                  </text>
                );
              })}
              {trend.map((pt, i) => {
                const colW = trend.length <= 1 ? innerW : innerW / (trend.length - 1);
                return (
                  <rect
                    key={`hit-${pt.date}`}
                    x={xPos(i) - colW / 2}
                    y={padT}
                    width={colW}
                    height={innerH}
                    fill="transparent"
                    onMouseEnter={() => setHoveredIdx(i)}
                  />
                );
              })}
            </svg>
            <AnimatePresence>
              {hoveredPoint && hoveredIdx !== null && (
                <motion.div
                  key="chart-tooltip"
                  initial={{ opacity: 0, scale: 0.96, y: 2 }}
                  animate={{ opacity: 1, scale: 1, y: 0 }}
                  exit={{ opacity: 0, scale: 0.96, transition: MOTION_TRANSITIONS.exit }}
                  transition={MOTION_TRANSITIONS.popover}
                  className="pointer-events-none absolute top-2 z-20 min-w-[160px] rounded-lg border border-border bg-card/95 px-3 py-2 text-[11px] shadow-md backdrop-blur-sm"
                  style={{
                    left: hoveredIdx > trend.length * 0.65 ? undefined : `${Math.min(82, ((hoveredIdx + 0.5) / Math.max(1, trend.length)) * 100)}%`,
                    right: hoveredIdx > trend.length * 0.65 ? "16px" : undefined,
                  }}
                >
                  <div className="font-medium text-foreground">{hoveredPoint.range_label ?? hoveredPoint.date}</div>
                  <div className="mt-1 flex justify-between gap-4 text-muted-foreground">
                    <span>正式作品</span>
                    <span className="font-medium tabular-nums text-foreground">{hoveredPoint.total_works}</span>
                  </div>
                  <div className="flex justify-between gap-4 text-muted-foreground">
                    <span>平台分发</span>
                    <span className="font-medium tabular-nums text-foreground">{hoveredPoint.total_jobs}</span>
                  </div>
                </motion.div>
              )}
            </AnimatePresence>
          </div>
        </CardContent>
      </Card>
      {/* Lightweight dismissible AI connect tip */}
      <AnimatePresence initial={false}>
        {onOpenAiSettings && !aiGuideDismissed && (
          <motion.div
            key="ai-connect-guide"
            initial={{ opacity: 0, y: 4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 4, transition: MOTION_TRANSITIONS.exit }}
            transition={MOTION_TRANSITIONS.disclosure}
            className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card/80 px-4 py-2.5 text-xs text-muted-foreground"
          >
            <div className="flex min-w-0 flex-1 items-center gap-2">
              <Sparkles className="h-3.5 w-3.5 shrink-0 text-primary" />
              <span>
                支持通过 <strong className="font-medium text-foreground">MCP / CLI</strong> 接入 Codex、Claude Code、Cursor 等外部 AI 助手，用自然语言批量发片。
              </span>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <Button variant="outline" size="sm" onClick={onOpenAiSettings}>
                查看接入指南
                <ArrowRight className="h-3.5 w-3.5" />
              </Button>
              <button
                type="button"
                aria-label="关闭 AI 接入提示"
                onClick={() => {
                  setAiGuideDismissed(true);
                  try {
                    localStorage.setItem(AI_CONNECT_GUIDE_DISMISSED_KEY, "1");
                  } catch {
                    // ignore
                  }
                }}
                className="rounded p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
      </div>
    </div>
  );
}
