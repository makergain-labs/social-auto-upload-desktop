import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ArrowRight,
  CalendarClock,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  FileText,
  Film,
  Headphones,
  Images,
  Pause,
  Play,
  RefreshCw,
} from "lucide-react";
import { AccountIdentity, PlatformIcon, getGroupColor } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { DateTimePicker } from "@/components/ui/date-time-picker";
import { fromLocalParts, toLocalParts } from "@/components/SchedulePicker";
import {
  CONTENT_TYPE_LABELS,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
  type AnalyticsCalendarDay,
  type AnalyticsCalendarItemJob,
  type AnalyticsOverview,
  type ContentType,
} from "@/lib/api";

const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];

function currentLocalMonth(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

function shiftMonth(ym: string, delta: number): string {
  const [y, m] = ym.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + delta, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
}

function contentIcon(ct: ContentType) {
  if (ct === "image_note") return Images;
  if (ct === "article") return FileText;
  if (ct === "audio") return Headphones;
  return Film;
}

function calendarJobBadge(j: AnalyticsCalendarItemJob): {
  label: string;
  variant: "success" | "info" | "warning" | "danger" | "secondary" | "outline";
} {
  if (j.is_dry_run) return { label: "模拟演练", variant: "secondary" };
  if (j.draft_published) return { label: "已发布（原草稿）", variant: "success" };
  if (j.save_draft && j.status === "success") return { label: "草稿已保存", variant: "secondary" };
  if (j.status === "queued" && j.paused) return { label: "已暂停", variant: "warning" };
  if (
    j.status === "success" &&
    j.publish_mode === "scheduled" &&
    j.schedule_strategy !== "local"
  ) {
    const dueMs = j.scheduled_at ? new Date(j.scheduled_at).getTime() : Number.NaN;
    if (!Number.isNaN(dueMs) && dueMs > Date.now()) {
      return { label: "平台已排期", variant: "info" };
    }
  }
  if (j.status === "queued" && j.publish_mode === "scheduled") {
    return { label: j.schedule_strategy === "platform" ? "待上传排期" : "本机待执行", variant: "outline" };
  }
  if (j.status === "success") return { label: "已发布", variant: "success" };
  if (j.status === "running") return { label: "执行中", variant: "info" };
  if (j.status === "waiting_human") return { label: "待扫码验证", variant: "warning" };
  if (j.status === "unknown") {
    return j.attention_dismissed
      ? { label: "待确认（已忽略）", variant: "secondary" }
      : { label: "结果待确认", variant: "warning" };
  }
  if (j.status === "failed") {
    return j.attention_dismissed
      ? { label: "失败（已忽略）", variant: "secondary" }
      : { label: "失败", variant: "danger" };
  }
  if (j.status === "cancelled") return { label: "已取消", variant: "secondary" };
  return { label: "排队中", variant: "outline" };
}

function formatLocalHm(iso: string | null | undefined): string {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleTimeString("zh-CN", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch {
    return "";
  }
}

export function CalendarView({
  groups,
  accounts,
  embedded = false,
  onRefreshGlobal,
  onOpenLogs,
}: {
  groups: AccountGroup[];
  accounts: Account[];
  embedded?: boolean;
  onRefreshGlobal: () => void;
  onOpenLogs: (batchId: string, jobId?: string) => void;
}) {
  const [month, setMonth] = useState(currentLocalMonth);
  const [groupFilter, setGroupFilter] = useState("all");
  const [contentFilter, setContentFilter] = useState("all");
  const [overview, setOverview] = useState<AnalyticsOverview | null>(null);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<"month" | "agenda">("month");
  const [notice, setNotice] = useState<string | null>(null);

  const [rescheduleTarget, setRescheduleTarget] = useState<
    (AnalyticsCalendarItemJob & { title_hint?: string }) | null
  >(null);
  const [cancelTarget, setCancelTarget] = useState<AnalyticsCalendarItemJob | null>(null);
  const [rsDate, setRsDate] = useState("");
  const [rsHour, setRsHour] = useState("18");
  const [rsMinute, setRsMinute] = useState("00");
  const [busy, setBusy] = useState(false);

  const loadData = useCallback(async () => {
    const data = await sauApi.getAnalyticsOverview({
      range: "30d",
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
  }, [contentFilter, groupFilter, month]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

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

  const calendarDays = overview?.calendar.days ?? [];
  const leadingBlanks = useMemo(() => {
    if (!overview) return 0;
    const first = new Date(Date.UTC(overview.calendar.year, overview.calendar.month_num - 1, 1));
    return (first.getUTCDay() + 6) % 7;
  }, [overview]);

  const selectedDay: AnalyticsCalendarDay | undefined = calendarDays.find(
    (d) => d.date === selectedDate,
  );

  const openReschedule = (j: AnalyticsCalendarItemJob, titleHint?: string) => {
    const parts = toLocalParts(j.scheduled_at ?? null);
    setRsDate(parts.date);
    setRsHour(parts.hour);
    const snapped = String(Math.floor(Number(parts.minute) / 5) * 5).padStart(2, "0");
    setRsMinute(snapped);
    setRescheduleTarget({ ...j, title_hint: titleHint });
  };

  const handleConfirmReschedule = async () => {
    if (!rescheduleTarget) return;
    const iso = fromLocalParts(rsDate, rsHour, rsMinute);
    if (!iso) return;
    setBusy(true);
    try {
      await sauApi.rescheduleJob(rescheduleTarget.id, {
        scheduled_at: iso,
        publish_mode: "scheduled",
      });
      setRescheduleTarget(null);
      setNotice("已更新排期时间");
      onRefreshGlobal();
      await loadData();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const calendarControls = (
    <div className="flex flex-wrap items-center gap-2">
      <Button variant="outline" size="sm" onClick={() => void loadData()}>
        <RefreshCw className="h-3.5 w-3.5" />
        刷新
      </Button>
      <div className="flex items-center gap-1 rounded-lg border border-border bg-card p-0.5">
        <Button
          variant="ghost"
          size="icon"
          className="h-7 w-7"
          aria-label="上个月"
          onClick={() => setMonth((m) => shiftMonth(m, -1))}
        >
          <ChevronLeft className="h-4 w-4" />
        </Button>
        <span className="min-w-[88px] text-center text-xs font-medium tabular-nums">
          {overview ? `${overview.calendar.year} 年 ${overview.calendar.month_num} 月` : month}
        </span>
        <Button
          variant="ghost"
          size="icon"
          className="h-7 w-7"
          aria-label="下个月"
          onClick={() => setMonth((m) => shiftMonth(m, 1))}
        >
          <ChevronRight className="h-4 w-4" />
        </Button>
      </div>
      <Button
        variant="ghost"
        size="sm"
        onClick={() => {
          setMonth(currentLocalMonth());
          if (overview?.today) setSelectedDate(overview.today);
        }}
      >
        回到今天
      </Button>
    </div>
  );

  return (
    <div className={embedded ? "space-y-4" : "space-y-6"}>
      {!embedded && (
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">发布日历</h1>
            <p className="mt-1 text-sm text-muted-foreground">
              展示全部已发布与待发排期，支持直接改期或暂停待发任务。
            </p>
          </div>
          {calendarControls}
        </div>
      )}

      {/* Filters */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="mr-1 text-xs text-muted-foreground">分组</span>
          <button
            type="button"
            onClick={() => setGroupFilter("all")}
            className={`rounded-full border px-3 py-1 text-xs font-medium ${
              groupFilter === "all"
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-card text-muted-foreground hover:text-foreground"
            }`}
          >
            全部
          </button>
          {groups.map((g) => (
            <button
              key={g.id}
              type="button"
              onClick={() => setGroupFilter(g.id)}
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium ${
                groupFilter === g.id
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-card text-foreground hover:border-foreground/30"
              }`}
            >
              <span
                className="h-2 w-2 rounded-full"
                style={{ backgroundColor: groupFilter === g.id ? "currentColor" : getGroupColor(g.id) }}
              />
              {g.name}
            </button>
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            {(["all", "video", "image_note", "article", "audio"] as const).map((ct) => (
              <button
                key={ct}
                type="button"
                onClick={() => setContentFilter(ct)}
                className={`rounded-md border px-2.5 py-1 text-xs ${
                  contentFilter === ct
                    ? "border-foreground/40 bg-secondary font-medium text-foreground"
                    : "border-border bg-card text-muted-foreground hover:text-foreground"
                }`}
              >
                {ct === "all" ? "全部形态" : CONTENT_TYPE_LABELS[ct]}
              </button>
            ))}
          </div>
          {embedded && calendarControls}
        </div>
      </div>

      {notice && (
        <div className="rounded-lg border border-border bg-card px-4 py-2 text-xs text-foreground">
          {notice}
        </div>
      )}

      <Card>
        <CardHeader className="flex flex-wrap flex-row items-center justify-between gap-2 pb-2">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <CalendarDays className="h-4 w-4" />
              {viewMode === "month" ? "月度排期视图" : "日程列表视图"}
            </CardTitle>
            <CardDescription>
              {viewMode === "month"
                ? "点击日期查看当天作品并执行改期、暂停或补投操作。"
                : "按日期汇总本月所有正式发布、排期与需处理异常。"}
            </CardDescription>
          </div>
          <div className="flex items-center gap-1 rounded-lg border border-border bg-surface-subtle p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setViewMode("month")}
              className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                viewMode === "month" ? "bg-card text-foreground shadow-2xs" : "text-muted-foreground hover:text-foreground"
              }`}
            >
              月历
            </button>
            <button
              type="button"
              onClick={() => setViewMode("agenda")}
              className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                viewMode === "agenda" ? "bg-card text-foreground shadow-2xs" : "text-muted-foreground hover:text-foreground"
              }`}
            >
              日程列表
            </button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {viewMode === "agenda" ? (
            <div className="space-y-3">
              {calendarDays.filter((d) => d.items.length > 0).length === 0 ? (
                <div className="py-10 text-center text-xs text-muted-foreground">本月暂无正式排期或发布记录</div>
              ) : (
                calendarDays
                  .filter((d) => d.items.length > 0)
                  .map((day) => (
                    <div key={day.date} className="rounded-xl border border-border bg-surface-subtle/40 p-3.5">
                      <div className="mb-2 flex items-center justify-between gap-2 text-xs">
                        <div className="flex items-center gap-2 font-semibold">
                          <span className="tabular-nums">{day.date}</span>
                          {day.date === overview?.today && <Badge variant="info">今天</Badge>}
                          {(day.attention_jobs ?? 0) > 0 && (
                            <Badge variant="warning">{day.attention_jobs} 个异常</Badge>
                          )}
                        </div>
                        <span className="text-muted-foreground">
                          {day.total_works} 篇 · {day.total_jobs} 个任务
                        </span>
                      </div>
                      <div className="space-y-2">
                        {day.items.map((item) => (
                          <div key={item.batch_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-card px-3 py-2 text-xs">
                            <div className="min-w-0">
                              <div className="truncate font-medium">{item.title_hint}</div>
                              <div className="mt-1 flex flex-wrap gap-1.5">
                                {item.jobs.map((j) => {
                                  const meta = calendarJobBadge(j);
                                  const hm = formatLocalHm(j.scheduled_at);
                                  return (
                                    <span key={j.id} className="inline-flex items-center gap-1 rounded border border-border bg-surface-subtle/60 px-2 py-0.5 text-[11px]">
                                      <PlatformIcon platform={j.platform} size="xs" />
                                      <span>{accountNameMap[j.account_id] ?? PLATFORM_LABELS[j.platform] ?? j.platform}</span>
                                      {hm && <span className="tabular-nums text-muted-foreground">{hm}</span>}
                                      <Badge variant={meta.variant} className="px-1 py-0 text-[10px]">
                                        {meta.label}
                                      </Badge>
                                    </span>
                                  );
                                })}
                              </div>
                            </div>
                            <Button size="sm" variant="ghost" onClick={() => onOpenLogs(item.batch_id)}>
                              查看记录
                            </Button>
                          </div>
                        ))}
                      </div>
                    </div>
                  ))
              )}
            </div>
          ) : (
            <>
              <div className="overflow-x-auto">
                <div className="min-w-[640px]">
                  <div className="grid grid-cols-7 gap-1.5 pb-1.5 text-center text-xs font-medium text-muted-foreground">
                    {WEEKDAYS.map((w) => (
                      <div key={w}>周{w}</div>
                    ))}
                  </div>
                  <div className="grid grid-cols-7 gap-1.5">
                    {Array.from({ length: leadingBlanks }).map((_, i) => (
                      <div key={`b-${i}`} className="min-h-[88px] rounded-lg bg-muted/20" />
                    ))}
                    {calendarDays.map((day) => {
                      const isToday = day.date === overview?.today;
                      const isSelected = day.date === selectedDate;
                      const dayAtt = day.attention_jobs ?? 0;
                      return (
                        <button
                          key={day.date}
                          type="button"
                          onClick={() => setSelectedDate(day.date)}
                          className={`flex min-h-[88px] flex-col justify-between rounded-lg border p-2 text-left transition-colors ${
                            isSelected
                              ? "border-primary bg-primary/5 ring-1 ring-primary/30"
                              : "border-border bg-card hover:border-foreground/30"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-1">
                            <span
                              className={`inline-flex h-5 min-w-5 items-center justify-center rounded-full px-1 text-[11px] font-medium tabular-nums ${
                                isToday ? "bg-primary text-primary-foreground" : "text-foreground"
                              }`}
                            >
                              {day.day}
                            </span>
                            <div className="flex items-center gap-1">
                              {dayAtt > 0 && (
                                <span
                                  title={`${dayAtt} 个待处理异常`}
                                  className="rounded bg-amber-100 px-1 py-0.5 text-[10px] font-semibold tabular-nums text-amber-800 dark:bg-amber-950/60 dark:text-amber-300"
                                >
                                  !{dayAtt}
                                </span>
                              )}
                              {day.total_jobs > 0 && (
                                <span className="rounded bg-secondary px-1.5 py-0.5 text-[10px] font-semibold tabular-nums">
                                  {day.total_jobs}
                                </span>
                              )}
                            </div>
                          </div>
                          {day.items.length > 0 && (
                            <div className="mt-1.5 space-y-1">
                              {day.items.slice(0, 2).map((item) => (
                                <div
                                  key={item.batch_id}
                                  className="truncate rounded bg-surface-subtle px-1.5 py-0.5 text-[10px] text-foreground"
                                >
                                  {item.title_hint}
                                </div>
                              ))}
                              {day.items.length > 2 && (
                                <div className="px-1 text-[10px] text-muted-foreground">
                                  +{day.items.length - 2} 篇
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

              {/* Selected day details */}
              <div className="rounded-xl border border-border bg-surface-subtle/50 p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="text-sm font-medium">
                {selectedDay ? `${selectedDay.date} 排期与发布` : "请选择日期"}
              </div>
              {selectedDay && (
                <div className="text-xs text-muted-foreground">
                  {selectedDay.total_works} 篇作品 · {selectedDay.total_jobs} 个账号任务
                </div>
              )}
            </div>
            {!selectedDay || selectedDay.items.length === 0 ? (
              <div className="py-6 text-center text-xs text-muted-foreground">当天暂无正式排期或发布记录</div>
            ) : (
              <div className="space-y-3">
                {selectedDay.items.map((item) => {
                  const Icon = contentIcon(item.content_type);
                  return (
                    <div key={item.batch_id} className="rounded-lg border border-border bg-card p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-2">
                          <Icon className="h-4 w-4 shrink-0 text-muted-foreground" />
                          <span className="truncate text-sm font-medium">{item.title_hint}</span>
                          <Badge variant="outline">
                            {CONTENT_TYPE_LABELS[item.content_type] ?? item.content_type}
                          </Badge>
                        </div>
                        <button
                          type="button"
                          onClick={() => onOpenLogs(item.batch_id)}
                          className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
                        >
                          查看记录
                          <ArrowRight className="h-3 w-3" />
                        </button>
                      </div>
                      <div className="mt-2.5 flex flex-wrap gap-2">
                        {item.jobs.map((j) => {
                          const meta = calendarJobBadge(j);
                          const hm = formatLocalHm(j.scheduled_at);
                          const stratLabel =
                            j.publish_mode === "scheduled"
                              ? j.schedule_strategy === "platform"
                                ? "平台排期"
                                : "本机排期，需保持开机"
                              : "";
                          return (
                            <div
                              key={j.id}
                              className="inline-flex flex-wrap items-center gap-1.5 rounded-lg border border-border bg-surface-subtle/60 px-2.5 py-1.5 text-xs"
                            >
                              <AccountIdentity
                                account={accountById[j.account_id]}
                                accountId={j.account_id}
                                platform={j.platform}
                                displayName={accountNameMap[j.account_id] ?? j.account_id}
                                size="sm"
                              />
                              {hm && (
                                <span className="tabular-nums text-[11px] font-medium text-foreground">
                                  {hm}
                                </span>
                              )}
                              {stratLabel && (
                                <span className="text-[10px] text-muted-foreground">({stratLabel})</span>
                              )}
                              <Badge variant={meta.variant} className="px-1.5 py-0 text-[10px]">
                                {meta.label}
                              </Badge>
                              {j.status === "waiting_human" && (
                                <button
                                  type="button"
                                  onClick={() => onOpenLogs(item.batch_id, j.id)}
                                  className="font-medium text-amber-700 underline-offset-2 hover:underline dark:text-amber-300"
                                >
                                  去处理
                                </button>
                              )}
                              {(j.status === "queued" || j.status === "failed") &&
                                !((j.save_draft || j.publish_mode === "manual") && !j.draft_published) && (
                                <button
                                  type="button"
                                  onClick={() => openReschedule(j, item.title_hint)}
                                  className="inline-flex items-center gap-0.5 font-medium text-foreground underline-offset-2 hover:underline"
                                >
                                  <CalendarClock className="h-3 w-3" />
                                  改期
                                </button>
                              )}
                              {j.status === "queued" && !j.paused && (
                                <button
                                  type="button"
                                  onClick={async () => {
                                    try {
                                      await sauApi.pauseJob(j.id);
                                      setNotice("已暂停该排期任务，可随时点击「继续」恢复");
                                      onRefreshGlobal();
                                      await loadData();
                                    } catch (err) {
                                      setNotice(err instanceof Error ? err.message : String(err));
                                    }
                                  }}
                                  className="inline-flex items-center gap-0.5 text-amber-700 hover:underline dark:text-amber-300"
                                >
                                  <Pause className="h-3 w-3" />
                                  暂停
                                </button>
                              )}
                              {j.status === "queued" && j.paused && (
                                <button
                                  type="button"
                                  onClick={async () => {
                                    try {
                                      await sauApi.resumeJob(j.id);
                                      setNotice("已恢复该排期任务");
                                      onRefreshGlobal();
                                      await loadData();
                                    } catch (err) {
                                      setNotice(err instanceof Error ? err.message : String(err));
                                      openReschedule(j);
                                    }
                                  }}
                                  className="inline-flex items-center gap-0.5 text-emerald-700 hover:underline dark:text-emerald-300"
                                >
                                  <Play className="h-3 w-3" />
                                  继续
                                </button>
                              )}
                              {j.status === "queued" && (
                                <button
                                  type="button"
                                  onClick={() => setCancelTarget(j)}
                                  className="text-muted-foreground hover:text-rose-600"
                                >
                                  取消排期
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
            </>
          )}
        </CardContent>
      </Card>

      <Dialog
        open={cancelTarget !== null}
        onClose={() => setCancelTarget(null)}
        title="确认取消该排期？"
        description="取消后该任务将进入终态且无法直接恢复；若只是想暂时停止执行，请改用「暂停」。"
      >
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={() => setCancelTarget(null)}>
            暂不取消
          </Button>
          <Button
            variant="destructive"
            disabled={busy}
            onClick={async () => {
              if (!cancelTarget) return;
              setBusy(true);
              try {
                await sauApi.cancelJob(cancelTarget.id, "用户在发布日历确认取消排期");
                setCancelTarget(null);
                setNotice("已取消该排期任务");
                onRefreshGlobal();
                await loadData();
              } catch (err) {
                setNotice(err instanceof Error ? err.message : String(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            确认取消排期
          </Button>
        </div>
      </Dialog>

      <Dialog
        open={rescheduleTarget !== null}
        onClose={() => setRescheduleTarget(null)}
        title="调整发布时间"
        description="保存后仅调整此账号的排期时间，不影响同批次其他账号。"
      >
        <div className="space-y-4">
          {rescheduleTarget && (
            <div className="space-y-2 rounded-lg border border-border bg-surface-subtle/60 px-3 py-2.5 text-xs">
              <div className="font-medium text-foreground">{rescheduleTarget.title_hint || "未命名稿件"}</div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <AccountIdentity
                  account={accountById[rescheduleTarget.account_id]}
                  accountId={rescheduleTarget.account_id}
                  platform={rescheduleTarget.platform}
                  displayName={accountNameMap[rescheduleTarget.account_id] ?? rescheduleTarget.account_id}
                  size="sm"
                />
                {rescheduleTarget.scheduled_at && (
                  <span className="tabular-nums text-[11px] text-muted-foreground">
                    原时间：{toLocalParts(rescheduleTarget.scheduled_at).date}{" "}
                    {formatLocalHm(rescheduleTarget.scheduled_at)}
                  </span>
                )}
              </div>
            </div>
          )}
          <DateTimePicker
            date={rsDate}
            hour={rsHour}
            minute={rsMinute}
            step5
            onChange={({ date, hour, minute }) => {
              setRsDate(date);
              setRsHour(hour);
              setRsMinute(minute);
            }}
          />
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setRescheduleTarget(null)}>
              取消
            </Button>
            <Button disabled={busy} onClick={() => void handleConfirmReschedule()}>
              保存新时间
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
