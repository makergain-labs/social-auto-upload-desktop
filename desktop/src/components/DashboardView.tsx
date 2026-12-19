import { useCallback, useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  AlertTriangle,
  ArrowRight,
  CalendarDays,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  ExternalLink,
  FileText,
  Film,
  Images,
  RefreshCw,
  ShieldAlert,
  TrendingUp,
  XCircle,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { TabsBar } from "@/components/ui/tabs";
import {
  CONTENT_TYPE_LABELS,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
  type AnalyticsCalendarDay,
  type AnalyticsOverview,
  type ContentType,
  type PublishBatch,
  type PublishJob,
  type TrendRange,
} from "@/lib/api";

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
  "#2563eb", // blue-600
  "#059669", // emerald-600
  "#d97706", // amber-600
  "#7c3aed", // violet-600
  "#e11d48", // rose-600
  "#0891b2", // cyan-600
];

const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];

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

function shiftMonth(ym: string, delta: number): string {
  const [y, m] = ym.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + delta, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

function contentIcon(ct: ContentType) {
  if (ct === "image_note") return Images;
  if (ct === "article") return FileText;
  return Film;
}

function statusMeta(status: PublishJob["status"]) {
  switch (status) {
    case "success":
      return { label: "已发布", variant: "success" as const, icon: CheckCircle2 };
    case "running":
      return { label: "执行中", variant: "info" as const, icon: RefreshCw };
    case "waiting_human":
      return { label: "待验证", variant: "warning" as const, icon: ShieldAlert };
    case "unknown":
      return { label: "结果待确认", variant: "warning" as const, icon: AlertTriangle };
    case "failed":
      return { label: "失败", variant: "danger" as const, icon: XCircle };
    case "cancelled":
      return { label: "已取消", variant: "secondary" as const, icon: XCircle };
    default:
      return { label: "队列中", variant: "outline" as const, icon: Clock };
  }
}

export function DashboardView({
  batches,
  groups,
  accounts,
  progressMap,
  onRefresh,
  onOpenLogsCenter,
  onNavigatePublish,
}: {
  batches: PublishBatch[];
  groups: AccountGroup[];
  accounts: Account[];
  progressMap: Record<string, { percent: number; phase: string }>;
  onRefresh: () => void;
  onOpenLogsCenter: (batchId?: string, jobId?: string) => void;
  onNavigatePublish: () => void;
}) {
  const [metricMode, setMetricMode] = useState<MetricMode>("works");
  const [chartMode, setChartMode] = useState<ChartMode>("total");
  const [trendRange, setTrendRange] = useState<TrendRange>("30d");
  const [groupFilter, setGroupFilter] = useState<string>("all");
  const [contentFilter, setContentFilter] = useState<string>("all");
  const [month, setMonth] = useState<string>(currentBeijingMonth);
  const [overview, setOverview] = useState<AnalyticsOverview | null>(null);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  const [resolveTarget, setResolveTarget] = useState<{
    id: string;
    platform: string;
  } | null>(null);
  const [workUrl, setWorkUrl] = useState("");
  const [note, setNote] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);

  const loadAnalytics = useCallback(async () => {
    try {
      const data = await sauApi.getAnalyticsOverview({
        range: trendRange,
        month,
        group_id: groupFilter,
        content_type: contentFilter,
      });
      setOverview(data);
      setSelectedDate((prev) => {
        if (prev && prev.startsWith(data.calendar.month)) return prev;
        if (data.today.startsWith(data.calendar.month)) return data.today;
        const firstActive = data.calendar.days.find((d) => d.total_works > 0);
        return firstActive?.date ?? data.calendar.days[0]?.date ?? null;
      });
    } catch {
      // handled gracefully by top-level banner
    }
  }, [contentFilter, groupFilter, month, trendRange]);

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

  const accountNameMap = useMemo(() => {
    const map: Record<string, string> = {};
    accounts.forEach((a) => {
      map[a.id] = a.display_name;
    });
    return map;
  }, [accounts]);

  const activeOrAttentionJobs = useMemo(() => {
    const rows: Array<{ batch: PublishBatch; job: PublishJob }> = [];
    for (const b of batches) {
      for (const j of b.jobs) {
        if (["running", "queued", "waiting_human", "unknown", "failed"].includes(j.status)) {
          rows.push({ batch: b, job: j });
        }
      }
    }
    return rows;
  }, [batches]);

  const handleResolve = async (resolution: "success" | "failed") => {
    if (!resolveTarget) return;
    setBusyId(resolveTarget.id);
    try {
      await sauApi.resolveUnknown(resolveTarget.id, {
        resolution,
        work_url: workUrl || undefined,
        note: note || (resolution === "success" ? "已确认发布成功" : "已确认未发布"),
      });
      setResolveTarget(null);
      setWorkUrl("");
      setNote("");
      onRefresh();
      await loadAnalytics();
    } finally {
      setBusyId(null);
    }
  };

  const kpi = overview?.kpi;
  const monthValue = metricMode === "works" ? (kpi?.month_works ?? 0) : (kpi?.month_jobs ?? 0);
  const last7Value = metricMode === "works" ? (kpi?.last_7d_works ?? 0) : (kpi?.last_7d_jobs ?? 0);
  const prev7Value = metricMode === "works" ? (kpi?.prev_7d_works ?? 0) : (kpi?.prev_7d_jobs ?? 0);
  const delta7 = last7Value - prev7Value;
  const metricUnit = metricMode === "works" ? "个作品" : "条分发";

  // SVG line chart math
  const trend = overview?.trend ?? [];
  const chartW = 760;
  const chartH = 220;
  const padL = 36;
  const padR = 18;
  const padT = 18;
  const padB = 30;
  const innerW = chartW - padL - padR;
  const innerH = chartH - padT - padB;

  const seriesList = useMemo(() => {
    if (chartMode === "total") {
      const totalPts = trend.map((p) => (metricMode === "works" ? p.total_works : p.total_jobs));
      const okPts = trend.map((p) => (metricMode === "works" ? p.success_works : p.success_jobs));
      return [
        { key: "total", label: metricMode === "works" ? "总提交作品" : "总平台分发", color: "#18181b", values: totalPts, dashed: false, area: true },
        { key: "success", label: metricMode === "works" ? "全部成功" : "成功分发", color: "#059669", values: okPts, dashed: true, area: false },
      ];
    }
    const visibleGroups =
      groupFilter === "all" ? groups : groups.filter((g) => g.id === groupFilter);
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
  }, [chartMode, groupColorMap, groupFilter, groups, metricMode, trend]);

  const maxVal = useMemo(() => {
    let m = 0;
    for (const s of seriesList) {
      for (const v of s.values) {
        if (v > m) m = v;
      }
    }
    return Math.max(4, Math.ceil(m * 1.2));
  }, [seriesList]);

  const xPos = (idx: number) =>
    trend.length <= 1 ? padL + innerW / 2 : padL + (idx / (trend.length - 1)) * innerW;
  const yPos = (val: number) => padT + innerH - (val / maxVal) * innerH;

  const yTicks = useMemo(() => {
    const steps = 4;
    return Array.from({ length: steps + 1 }, (_, i) => Math.round((maxVal * i) / steps));
  }, [maxVal]);

  const buildPath = (values: number[]) =>
    values
      .map((v, i) => `${i === 0 ? "M" : "L"} ${xPos(i).toFixed(1)} ${yPos(v).toFixed(1)}`)
      .join(" ");

  const buildAreaPath = (values: number[]) => {
    if (values.length === 0) return "";
    const line = buildPath(values);
    const lastX = xPos(values.length - 1).toFixed(1);
    const firstX = xPos(0).toFixed(1);
    const baseY = (padT + innerH).toFixed(1);
    return `${line} L ${lastX} ${baseY} L ${firstX} ${baseY} Z`;
  };

  // Calendar layout (Monday start)
  const calendarDays = overview?.calendar.days ?? [];
  const leadingBlanks = useMemo(() => {
    if (!overview) return 0;
    const first = new Date(Date.UTC(overview.calendar.year, overview.calendar.month_num - 1, 1));
    const dow = first.getUTCDay(); // 0=Sun..6=Sat
    return (dow + 6) % 7;
  }, [overview]);

  const maxDayCount = useMemo(() => {
    let m = 1;
    for (const d of calendarDays) {
      const val = metricMode === "works" ? d.total_works : d.total_jobs;
      if (val > m) m = val;
    }
    return m;
  }, [calendarDays, metricMode]);

  const selectedDayObj: AnalyticsCalendarDay | undefined = calendarDays.find(
    (d) => d.date === selectedDate,
  );

  const hoveredPoint = hoveredIdx !== null ? trend[hoveredIdx] : undefined;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">发布看板</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            总览多平台投稿趋势与月度投放节奏；详细执行日志已统一收敛至左侧「日志中心」。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <TabsBar
            layoutId="dashboard-metric-mode"
            value={metricMode}
            onChange={(v) => setMetricMode(v as MetricMode)}
            options={[
              { value: "works", label: "作品数" },
              { value: "jobs", label: "平台分发数" },
            ]}
          />
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              onRefresh();
              void loadAnalytics();
            }}
          >
            <RefreshCw className="h-3.5 w-3.5" />
            刷新
          </Button>
          <Button size="sm" onClick={onNavigatePublish}>
            新建投稿
          </Button>
        </div>
      </div>

      {/* Global filter bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-xs text-muted-foreground">分组</span>
          <button
            type="button"
            onClick={() => setGroupFilter("all")}
            className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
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
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                groupFilter === g.id
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-card text-foreground hover:border-foreground/30"
              }`}
            >
              <span
                className="h-2 w-2 rounded-full"
                style={{ backgroundColor: groupColorMap[g.id] }}
              />
              {g.name}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-xs text-muted-foreground">形态</span>
          {(["all", "video", "image_note", "article"] as const).map((ct) => (
            <button
              key={ct}
              type="button"
              onClick={() => setContentFilter(ct)}
              className={`rounded-md border px-2.5 py-1 text-xs transition-colors ${
                contentFilter === ct
                  ? "border-foreground/40 bg-secondary font-medium text-foreground"
                  : "border-border bg-card text-muted-foreground hover:text-foreground"
              }`}
            >
              {ct === "all" ? "全部" : CONTENT_TYPE_LABELS[ct]}
            </button>
          ))}
        </div>
      </div>

      {/* KPI Cards */}
      <motion.div
        initial="hidden"
        animate="show"
        variants={{
          hidden: {},
          show: { transition: { staggerChildren: 0.04 } },
        }}
        className="grid grid-cols-2 gap-4 lg:grid-cols-4"
      >
        {[
          {
            label: `${overview?.calendar.month_num ?? ""}月发布`,
            value: monthValue,
            hint: `累计 ${metricMode === "works" ? (kpi?.total_works ?? 0) : (kpi?.total_jobs ?? 0)} ${metricUnit}`,
          },
          {
            label: "近 7 天发布",
            value: last7Value,
            hint:
              delta7 === 0
                ? "与前 7 天持平"
                : delta7 > 0
                  ? `较前 7 天 +${delta7}`
                  : `较前 7 天 ${delta7}`,
          },
          {
            label: "整体成功率",
            value: `${kpi?.success_rate ?? 0}%`,
            hint: "按已完成平台分发统计",
          },
          {
            label: "需关注任务",
            value: kpi?.attention_jobs ?? 0,
            hint: "失败 · 待验证 · 结果待确认",
            highlight: (kpi?.attention_jobs ?? 0) > 0,
          },
        ].map((metric) => (
          <motion.div
            key={metric.label}
            variants={{
              hidden: { opacity: 0, y: 10 },
              show: { opacity: 1, y: 0 },
            }}
            whileHover={{ y: -2 }}
            transition={{ type: "spring", stiffness: 400, damping: 28 }}
          >
            <Card
              className={
                metric.highlight
                  ? "border-amber-300/80 bg-amber-50/30 dark:border-amber-900 dark:bg-amber-950/15"
                  : "hover:border-foreground/20"
              }
            >
              <CardHeader className="pb-2">
                <CardDescription>{metric.label}</CardDescription>
                <CardTitle className="text-3xl font-semibold tabular-nums tracking-tight">
                  {metric.value}
                </CardTitle>
              </CardHeader>
              <CardContent>
                <p className="text-[11px] text-muted-foreground">{metric.hint}</p>
              </CardContent>
            </Card>
          </motion.div>
        ))}
      </motion.div>

      {/* Publishing Trend Line Chart */}
      <Card>
        <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0 pb-3">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <TrendingUp className="h-4 w-4" />
              发布趋势折线图
            </CardTitle>
            <CardDescription className="mt-1">
              当前口径：{metricMode === "works" ? "作品数（1 个批次算 1 个作品）" : "平台分发数（1 个平台账号算 1 条）"}
              {" · "}
              {overview?.trend_granularity === "month"
                ? "按月汇总"
                : overview?.trend_granularity === "week"
                  ? "按周汇总"
                  : "按日汇总"}
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <TabsBar
              layoutId="chart-series-mode"
              value={chartMode}
              onChange={(v) => setChartMode(v as ChartMode)}
              options={[
                { value: "total", label: "总趋势" },
                { value: "group", label: "按分组对比" },
              ]}
            />
            <div className="inline-flex rounded-lg border border-border bg-muted/60 p-0.5 text-xs">
              {TREND_RANGES.map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => setTrendRange(opt.key)}
                  className={`rounded-md px-2.5 py-1 transition-colors ${
                    trendRange === opt.key
                      ? "bg-background font-medium text-foreground shadow-2xs"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        </CardHeader>

        <CardContent className="space-y-3">
          {/* Legend */}
          <div className="flex flex-wrap items-center gap-4 text-[11px] text-muted-foreground">
            {seriesList.length === 0 ? (
              <span>暂无分组数据</span>
            ) : (
              seriesList.map((s) => (
                <span key={s.key} className="inline-flex items-center gap-1.5">
                  <span
                    className="inline-block h-2 w-4 rounded-full"
                    style={{
                      backgroundColor: s.dashed ? "transparent" : s.color,
                      borderTop: s.dashed ? `2px dashed ${s.color}` : undefined,
                    }}
                  />
                  <span>{s.label}</span>
                </span>
              ))
            )}
          </div>

          <div
            className="relative w-full overflow-x-auto"
            onMouseLeave={() => setHoveredIdx(null)}
          >
            <svg
              viewBox={`0 0 ${chartW} ${chartH}`}
              className="h-[220px] w-full min-w-[520px] select-none"
            >
              <defs>
                <linearGradient id="sauTrendGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="currentColor" stopOpacity="0.14" />
                  <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
                </linearGradient>
              </defs>

              {/* Horizontal grid lines */}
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
                    <text
                      x={padL - 8}
                      y={y + 3}
                      textAnchor="end"
                      className="fill-muted-foreground text-[10px] tabular-nums"
                    >
                      {tick}
                    </text>
                  </g>
                );
              })}

              {/* Area fill for total series */}
              {seriesList
                .filter((s) => s.area && s.values.length > 0)
                .map((s) => (
                  <path
                    key={`${s.key}-area`}
                    d={buildAreaPath(s.values)}
                    fill="url(#sauTrendGrad)"
                    className="text-foreground"
                  />
                ))}

              {/* Lines */}
              {seriesList.map((s) => (
                <motion.path
                  key={`${s.key}-${trendRange}-${metricMode}`}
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
                  transition={{ duration: 0.55, ease: "easeOut" }}
                />
              ))}

              {/* Hover vertical crosshair */}
              {hoveredIdx !== null && trend[hoveredIdx] && (
                <line
                  x1={xPos(hoveredIdx)}
                  y1={padT}
                  x2={xPos(hoveredIdx)}
                  y2={padT + innerH}
                  stroke="currentColor"
                  strokeOpacity="0.2"
                  strokeDasharray="3 3"
                />
              )}

              {/* Data points */}
              {seriesList.map((s) =>
                s.values.map((v, i) => {
                  const isHovered = hoveredIdx === i;
                  return (
                    <circle
                      key={`${s.key}-pt-${i}`}
                      cx={xPos(i)}
                      cy={yPos(v)}
                      r={isHovered ? 4.5 : v > 0 ? 3 : 2}
                      fill={s.key === "total" ? "currentColor" : s.color}
                      stroke="var(--background)"
                      strokeWidth="1.5"
                      className={s.key === "total" ? "text-foreground" : undefined}
                    />
                  );
                }),
              )}

              {/* X-axis labels */}
              {trend.map((pt, i) => {
                const step = trend.length <= 14 ? 1 : Math.ceil(trend.length / 8);
                const isLast = i === trend.length - 1;
                const tooCloseToLast = !isLast && trend.length - 1 - i < step;
                const showLabel =
                  i === 0 || isLast || (i % step === 0 && !tooCloseToLast);
                if (!showLabel) return null;
                return (
                  <text
                    key={pt.date}
                    x={xPos(i)}
                    y={chartH - 8}
                    textAnchor="middle"
                    className="fill-muted-foreground text-[10px] tabular-nums"
                  >
                    {pt.label}
                  </text>
                );
              })}

              {/* Interactive hit columns */}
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

            {/* Hover Tooltip */}
            {hoveredPoint && hoveredIdx !== null && (
              <div
                className="pointer-events-none absolute top-2 z-20 min-w-[160px] rounded-lg border border-border bg-card/95 px-3 py-2 text-[11px] shadow-md backdrop-blur-sm"
                style={{
                  left:
                    hoveredIdx > trend.length * 0.65
                      ? undefined
                      : `${Math.min(82, ((hoveredIdx + 0.5) / Math.max(1, trend.length)) * 100)}%`,
                  right: hoveredIdx > trend.length * 0.65 ? "16px" : undefined,
                }}
              >
                <div className="font-medium text-foreground">
                  {hoveredPoint.range_label ?? hoveredPoint.date}
                </div>
                <div className="mt-1 flex justify-between gap-4 text-muted-foreground">
                  <span>作品数</span>
                  <span className="font-medium tabular-nums text-foreground">
                    {hoveredPoint.total_works}（成功 {hoveredPoint.success_works}）
                  </span>
                </div>
                <div className="flex justify-between gap-4 text-muted-foreground">
                  <span>平台分发</span>
                  <span className="font-medium tabular-nums text-foreground">
                    {hoveredPoint.total_jobs}（成功 {hoveredPoint.success_jobs}）
                  </span>
                </div>
                {chartMode === "group" &&
                  groups.map((g) => {
                    const stat = hoveredPoint.by_group[g.id];
                    if (!stat || (stat.works === 0 && stat.jobs === 0)) return null;
                    return (
                      <div key={g.id} className="mt-0.5 flex items-center justify-between gap-3">
                        <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                          <span
                            className="h-1.5 w-1.5 rounded-full"
                            style={{ backgroundColor: groupColorMap[g.id] }}
                          />
                          {g.name}
                        </span>
                        <span className="tabular-nums font-medium">
                          {metricMode === "works" ? stat.works : stat.jobs}
                        </span>
                      </div>
                    );
                  })}
              </div>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Monthly Publishing Calendar Table (by Group) */}
      <Card>
        <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0 pb-3">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <CalendarDays className="h-4 w-4" />
              投放日历表（按分组统计）
            </CardTitle>
            <CardDescription className="mt-1">
              点击任意日期可查看当天发布的稿件明细；按北京时间统计。
            </CardDescription>
          </div>
          <div className="flex items-center gap-1.5">
            <Button
              variant="outline"
              size="icon"
              onClick={() => setMonth((m) => shiftMonth(m, -1))}
              title="上个月"
            >
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <div className="min-w-[96px] text-center text-sm font-medium tabular-nums">
              {overview ? `${overview.calendar.year} 年 ${overview.calendar.month_num} 月` : month}
            </div>
            <Button
              variant="outline"
              size="icon"
              onClick={() => setMonth((m) => shiftMonth(m, 1))}
              title="下个月"
            >
              <ChevronRight className="h-4 w-4" />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                const cur = currentBeijingMonth();
                setMonth(cur);
                if (overview?.today) setSelectedDate(overview.today);
              }}
            >
              今天
            </Button>
          </div>
        </CardHeader>

        <CardContent className="space-y-4">
          <div className="overflow-x-auto">
            <div className="min-w-[640px]">
              <div className="grid grid-cols-7 gap-1.5 pb-1.5 text-center text-[11px] font-medium text-muted-foreground">
                {WEEKDAYS.map((w) => (
                  <div key={w}>周{w}</div>
                ))}
              </div>
              <div className="grid grid-cols-7 gap-1.5">
                {Array.from({ length: leadingBlanks }).map((_, i) => (
                  <div
                    key={`blank-${i}`}
                    className="min-h-[82px] rounded-lg border border-transparent bg-muted/20"
                  />
                ))}
                {calendarDays.map((dayCell) => {
                  const val = metricMode === "works" ? dayCell.total_works : dayCell.total_jobs;
                  const isToday = dayCell.date === overview?.today;
                  const isSelected = dayCell.date === selectedDate;
                  const intensity = val === 0 ? 0 : Math.min(1, val / maxDayCount);

                  return (
                    <button
                      key={dayCell.date}
                      type="button"
                      onClick={() => setSelectedDate(dayCell.date)}
                      className={`flex min-h-[82px] flex-col justify-between rounded-lg border p-2 text-left transition-all ${
                        isSelected
                          ? "border-primary ring-1 ring-primary/40"
                          : "border-border hover:border-foreground/30"
                      }`}
                      style={
                        val > 0
                          ? {
                              backgroundColor: `rgba(16, 185, 129, ${(0.06 + intensity * 0.14).toFixed(2)})`,
                            }
                          : undefined
                      }
                    >
                      <div className="flex items-center justify-between gap-1">
                        <span
                          className={`inline-flex h-5 min-w-5 items-center justify-center rounded-full px-1 text-[11px] font-medium tabular-nums ${
                            isToday
                              ? "bg-primary text-primary-foreground"
                              : "text-foreground"
                          }`}
                        >
                          {dayCell.day}
                        </span>
                        {val > 0 && (
                          <span className="rounded bg-card/85 px-1.5 py-0.5 text-[10px] font-semibold tabular-nums text-foreground shadow-2xs">
                            {val}
                          </span>
                        )}
                      </div>

                      {val > 0 && (
                        <div className="mt-1.5 space-y-0.5">
                          {groupFilter === "all" ? (
                            <>
                              {dayCell.by_group.slice(0, 2).map((g) => (
                                <div
                                  key={g.group_id}
                                  className="flex items-center justify-between gap-1 rounded bg-card/80 px-1.5 py-0.5 text-[10px]"
                                >
                                  <span className="inline-flex min-w-0 items-center gap-1 truncate">
                                    <span
                                      className="h-1.5 w-1.5 shrink-0 rounded-full"
                                      style={{
                                        backgroundColor: groupColorMap[g.group_id] ?? "#64748b",
                                      }}
                                    />
                                    <span className="truncate">{g.group_name}</span>
                                  </span>
                                  <span className="shrink-0 tabular-nums font-medium">
                                    {metricMode === "works" ? g.works : g.jobs}
                                  </span>
                                </div>
                              ))}
                              {dayCell.by_group.length > 2 && (
                                <div className="px-1 text-[10px] text-muted-foreground">
                                  +{dayCell.by_group.length - 2} 组
                                </div>
                              )}
                            </>
                          ) : (
                            <div className="flex flex-wrap gap-1">
                              {(["video", "image_note", "article"] as ContentType[]).map((ct) => {
                                const c = dayCell.by_content_type[ct] ?? 0;
                                if (c <= 0) return null;
                                return (
                                  <span
                                    key={ct}
                                    className="rounded bg-card/85 px-1.5 py-0.5 text-[10px] tabular-nums"
                                  >
                                    {CONTENT_TYPE_LABELS[ct]} {c}
                                  </span>
                                );
                              })}
                            </div>
                          )}
                        </div>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Selected Day Detail Panel (no raw logs!) */}
          <div className="rounded-xl border border-border bg-surface-subtle/50 p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm font-medium">
                {selectedDayObj ? `${selectedDayObj.date} 投放明细` : "选择日期查看投放明细"}
              </div>
              {selectedDayObj && (
                <div className="text-xs text-muted-foreground">
                  {selectedDayObj.total_works} 个作品 · {selectedDayObj.total_jobs} 条平台分发
                </div>
              )}
            </div>
            {actionNotice && (
              <div className="mb-3 rounded-md border border-border bg-card px-3 py-1.5 text-[11px] text-foreground">
                {actionNotice}
              </div>
            )}

            {!selectedDayObj || selectedDayObj.items.length === 0 ? (
              <div className="py-4 text-center text-xs text-muted-foreground">
                当天暂无投稿记录
              </div>
            ) : (
              <div className="space-y-2.5">
                {selectedDayObj.items.map((item) => {
                  const Icon = contentIcon(item.content_type);
                  return (
                    <div
                      key={item.batch_id}
                      className="rounded-lg border border-border bg-card p-3"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-2">
                          <Icon className="h-4 w-4 shrink-0 text-muted-foreground" />
                          <span className="truncate text-sm font-medium">{item.title_hint}</span>
                          <Badge variant="outline">
                            {CONTENT_TYPE_LABELS[item.content_type] ?? item.content_type}
                          </Badge>
                          {item.group_names.map((gn) => (
                            <Badge key={gn} variant="secondary" className="font-normal">
                              {gn}
                            </Badge>
                          ))}
                        </div>
                        <button
                          type="button"
                          onClick={() => onOpenLogsCenter(item.batch_id)}
                          className="inline-flex items-center gap-1 text-[11px] font-medium text-muted-foreground hover:text-foreground"
                        >
                          查看日志
                          <ArrowRight className="h-3 w-3" />
                        </button>
                      </div>

                      <div className="mt-2.5 flex flex-wrap gap-2">
                        {item.jobs.map((j) => {
                          const meta = statusMeta(j.status);
                          const StatusIcon = meta.icon;
                          return (
                            <div
                              key={j.id}
                              className="inline-flex items-center gap-1.5 rounded-md border border-border bg-surface-subtle/60 px-2.5 py-1 text-[11px]"
                            >
                              <span className="font-medium">
                                {PLATFORM_LABELS[j.platform] ?? j.platform}
                              </span>
                              <span className="text-muted-foreground">
                                {accountNameMap[j.account_id] ?? j.account_id}
                              </span>
                              <Badge variant={meta.variant} className="px-1.5 py-0 text-[10px]">
                                <StatusIcon className="h-2.5 w-2.5" />
                                {meta.label}
                              </Badge>
                              {j.work_url && (
                                <a
                                  href={j.work_url}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="text-muted-foreground hover:text-foreground"
                                  title="查看回执"
                                >
                                  <ExternalLink className="h-3 w-3" />
                                </a>
                              )}
                              {j.status === "success" && (
                                <button
                                  type="button"
                                  onClick={async () => {
                                    const res = await sauApi.verifyJob(j.id);
                                    setActionNotice(`${PLATFORM_LABELS[j.platform] ?? j.platform}：${res.message}`);
                                    onRefresh();
                                    await loadAnalytics();
                                  }}
                                  className="text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
                                >
                                  核验
                                </button>
                              )}
                              {j.status === "unknown" && (
                                <button
                                  type="button"
                                  onClick={() => setResolveTarget({ id: j.id, platform: j.platform })}
                                  className="font-medium text-amber-700 underline underline-offset-2 dark:text-amber-300"
                                >
                                  核对
                                </button>
                              )}
                              {j.status === "failed" && (
                                <button
                                  type="button"
                                  onClick={async () => {
                                    await sauApi.retryJob(j.id);
                                    onRefresh();
                                    await loadAnalytics();
                                  }}
                                  className="font-medium text-foreground underline underline-offset-2"
                                >
                                  补投
                                </button>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </CardContent>
      </Card>

      {/* Compact active / attention queue (only shown when non-empty) */}
      {activeOrAttentionJobs.length > 0 && (
        <Card className="border-amber-200/80 dark:border-amber-900">
          <CardHeader className="pb-3">
            <CardTitle className="flex items-center gap-2 text-base">
              <AlertTriangle className="h-4 w-4 text-amber-600" />
              进行中与待处理任务（{activeOrAttentionJobs.length}）
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            {activeOrAttentionJobs.slice(0, 6).map(({ batch, job }) => {
              const meta = statusMeta(job.status);
              const prog = progressMap[job.id];
              return (
                <div
                  key={job.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-surface-subtle/60 px-3 py-2 text-xs"
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <Badge variant={meta.variant}>{meta.label}</Badge>
                    <span className="truncate font-medium">
                      {batch.title_hint || "未命名稿件"}
                    </span>
                    <span className="text-muted-foreground">
                      · {PLATFORM_LABELS[job.platform] ?? job.platform}
                    </span>
                    {job.status === "running" && prog && (
                      <span className="tabular-nums text-muted-foreground">
                        {prog.percent}%
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    {job.status === "unknown" && (
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => setResolveTarget({ id: job.id, platform: job.platform })}
                      >
                        人工核对
                      </Button>
                    )}
                    {job.status === "failed" && (
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={async () => {
                          await sauApi.retryJob(job.id);
                          onRefresh();
                          await loadAnalytics();
                        }}
                      >
                        补投
                      </Button>
                    )}
                    {["queued", "running", "waiting_human"].includes(job.status) && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={async () => {
                          await sauApi.cancelJob(job.id);
                          onRefresh();
                          await loadAnalytics();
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
                      去日志中心
                    </Button>
                  </div>
                </div>
              );
            })}
          </CardContent>
        </Card>
      )}

      {/* Manual resolution dialog for unknown state */}
      <Dialog
        open={Boolean(resolveTarget)}
        onClose={() => setResolveTarget(null)}
        title="确认发布结果"
        description="这条任务在点击发布后遇到中断或超时。请先打开创作者后台看一眼是否已发布成功，再选择状态，以免重复发稿。"
      >
        <div className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-medium">作品链接（可选）</label>
            <Input
              value={workUrl}
              onChange={(e) => setWorkUrl(e.target.value)}
              placeholder="https://..."
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium">核对备注</label>
            <Input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="已在创作者中心核对..."
            />
          </div>
          <div className="flex items-center justify-end gap-2 pt-2">
            <Button
              variant="outline"
              disabled={Boolean(busyId)}
              onClick={() => handleResolve("failed")}
            >
              确认未发布（允许补投）
            </Button>
            <Button disabled={Boolean(busyId)} onClick={() => handleResolve("success")}>
              确认已发布
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
