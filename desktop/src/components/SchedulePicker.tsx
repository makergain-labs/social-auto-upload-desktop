import { useMemo } from "react";
import { AlertTriangle, CalendarClock, Clock, Zap } from "lucide-react";
import { DateTimePicker } from "@/components/ui/date-time-picker";
import { Switch } from "@/components/ui/switch";
import { TabsBar } from "@/components/ui/tabs";
import type { PlatformPolicyItem } from "@/lib/api";

export type PublishMode = "automatic" | "scheduled" | "manual";

const SCHEDULE_MEMORY_KEY = "sadou_last_schedule_v1";
const LEGACY_SCHEDULE_MEMORY_KEY = "sau_desktop_last_schedule_v1";

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

export function toLocalParts(iso: string | null): { date: string; hour: string; minute: string } {
  const target = iso ? new Date(iso) : new Date(Date.now() + 2 * 3600_000 + 5 * 60_000);
  const safe = Number.isNaN(target.getTime()) ? new Date(Date.now() + 2 * 3600_000) : target;
  return {
    date: `${safe.getFullYear()}-${pad2(safe.getMonth() + 1)}-${pad2(safe.getDate())}`,
    hour: pad2(safe.getHours()),
    minute: pad2(safe.getMinutes()),
  };
}

export function fromLocalParts(date: string, hour: string, minute: string): string | null {
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return null;
  const [year, month, day] = date.split("-").map(Number);
  const hh = Number.parseInt(hour, 10);
  const mm = Number.parseInt(minute, 10);
  if (
    Number.isNaN(hh) ||
    Number.isNaN(mm) ||
    hh < 0 ||
    hh > 23 ||
    mm < 0 ||
    mm > 59
  ) {
    return null;
  }
  const d = new Date(year, month - 1, day, hh, mm, 0, 0);
  if (
    Number.isNaN(d.getTime()) ||
    d.getFullYear() !== year ||
    d.getMonth() !== month - 1 ||
    d.getDate() !== day
  ) {
    return null;
  }
  return d.toISOString();
}

export function formatLocalDisplay(iso: string | null): string {
  if (!iso) return "未设置时间";
  const { date, hour, minute } = toLocalParts(iso);
  return `${date} ${hour}:${minute}`;
}

export const toBeijingParts = toLocalParts;
export const fromBeijingParts = fromLocalParts;
export const formatBeijingDisplay = formatLocalDisplay;

export function saveLastScheduleTime(iso: string): void {
  try {
    localStorage.setItem(SCHEDULE_MEMORY_KEY, iso);
  } catch {
    // ignore storage quota errors
  }
}

export function readDefaultScheduleIso(minLeadSeconds = 7200): string {
  const nowMs = Date.now();
  const minMs = nowMs + (minLeadSeconds + 300) * 1000;
  try {
    const saved =
      localStorage.getItem(SCHEDULE_MEMORY_KEY) ??
      localStorage.getItem(LEGACY_SCHEDULE_MEMORY_KEY);
    if (saved) {
      const { hour, minute } = toLocalParts(saved);
      const today = toLocalParts(new Date(nowMs).toISOString()).date;
      const candidate = fromLocalParts(today, hour, minute);
      if (candidate && new Date(candidate).getTime() >= minMs) {
        return candidate;
      }
    }
  } catch {
    // ignore
  }
  const rounded = new Date(Math.ceil(minMs / (5 * 60_000)) * (5 * 60_000));
  return rounded.toISOString();
}

interface QuickPreset {
  label: string;
  iso: string;
}

function buildQuickPresets(): QuickPreset[] {
  const now = new Date();
  const nowMs = now.getTime();
  const today = toLocalParts(now.toISOString()).date;
  const tomorrowDate = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  const tomorrow = `${tomorrowDate.getFullYear()}-${pad2(tomorrowDate.getMonth() + 1)}-${pad2(tomorrowDate.getDate())}`;
  const inTwoHours = new Date(Math.ceil((nowMs + 2 * 3600_000 + 60_000) / (5 * 60_000)) * (5 * 60_000));

  const candidates: Array<{ label: string; iso: string | null }> = [
    { label: "2 小时后", iso: inTwoHours.toISOString() },
    { label: "今天 18:00", iso: fromLocalParts(today, "18", "00") },
    { label: "今天 20:00", iso: fromLocalParts(today, "20", "00") },
    { label: "明天 08:00", iso: fromLocalParts(tomorrow, "08", "00") },
    { label: "明天 12:00", iso: fromLocalParts(tomorrow, "12", "00") },
    { label: "明天 18:00", iso: fromLocalParts(tomorrow, "18", "00") },
  ];

  return candidates.filter(
    (c): c is QuickPreset => Boolean(c.iso && new Date(c.iso).getTime() > nowMs + 5 * 60_000),
  );
}

function checkScheduleIssues(
  iso: string | null,
  selectedPlatforms: string[],
  policies: Record<string, PlatformPolicyItem>,
): string[] {
  if (!iso) return ["请选择发布时间"];
  const targetMs = new Date(iso).getTime();
  const deltaSec = (targetMs - Date.now()) / 1000;
  if (deltaSec <= 0) return ["发布时间必须晚于当前时间"];
  const issues: string[] = [];
  const { minute } = toLocalParts(iso);
  const minuteNum = Number(minute);
  for (const plat of selectedPlatforms) {
    const p = policies[plat];
    if (!p) continue;
    if (p.schedule_min_lead_seconds && deltaSec < p.schedule_min_lead_seconds) {
      const text =
        p.schedule_min_lead_seconds >= 3600
          ? `${p.schedule_min_lead_seconds / 3600} 小时`
          : `${p.schedule_min_lead_seconds / 60} 分钟`;
      issues.push(`${p.label}至少需提前 ${text}`);
    }
    if (p.schedule_max_lead_seconds && deltaSec > p.schedule_max_lead_seconds) {
      issues.push(`${p.label}仅支持未来 ${Math.floor(p.schedule_max_lead_seconds / 86400)} 天内`);
    }
    if (p.schedule_minute_step && minuteNum % p.schedule_minute_step !== 0) {
      issues.push(`${p.label}分钟需为 ${p.schedule_minute_step} 的倍数`);
    }
  }
  return Array.from(new Set(issues));
}

function DateTimeRow({
  value,
  onChange,
  step5,
  size = "md",
}: {
  value: string | null;
  onChange: (nextIso: string | null) => void;
  step5: boolean;
  size?: "sm" | "md";
}) {
  const parts = toLocalParts(value);
  const snappedMinute =
    step5 && Number(parts.minute) % 5 !== 0
      ? String(Math.floor(Number(parts.minute) / 5) * 5).padStart(2, "0")
      : parts.minute;

  return (
    <DateTimePicker
      date={parts.date}
      hour={parts.hour}
      minute={snappedMinute}
      step5={step5}
      size={size}
      onChange={({ date, hour, minute }) => onChange(fromLocalParts(date, hour, minute))}
    />
  );
}

export function SchedulePicker({
  mode,
  onModeChange,
  scheduledAt,
  onScheduledAtChange,
  selectedPlatforms,
  policies,
  hideModeTabs = false,
}: {
  mode: PublishMode;
  onModeChange: (mode: PublishMode) => void;
  scheduledAt: string | null;
  onScheduledAtChange: (iso: string | null) => void;
  selectedPlatforms: string[];
  policies: Record<string, PlatformPolicyItem>;
  hideModeTabs?: boolean;
}) {
  const presets = useMemo(() => buildQuickPresets(), []);
  const needStep5 = selectedPlatforms.some((p) => policies[p]?.schedule_minute_step === 5);
  const issues = useMemo(
    () => (mode === "scheduled" ? checkScheduleIssues(scheduledAt, selectedPlatforms, policies) : []),
    [mode, scheduledAt, selectedPlatforms, policies],
  );

  const handleModeChange = (next: string) => {
    const m = next as PublishMode;
    onModeChange(m);
    if (m === "scheduled" && !scheduledAt) {
      const def = readDefaultScheduleIso();
      onScheduledAtChange(def);
    }
  };

  const handlePickTime = (iso: string | null) => {
    onScheduledAtChange(iso);
    if (iso) saveLastScheduleTime(iso);
  };

  return (
    <div className="space-y-3 rounded-xl border border-border bg-surface-subtle/50 p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-xs font-medium">
          <CalendarClock className="h-4 w-4 text-muted-foreground" />
          <span>{hideModeTabs ? "选择定时发布时间" : "发布方式与时间"}</span>
        </div>
        {!hideModeTabs && (
          <TabsBar
            layoutId="publish-mode-tab"
            value={mode}
            onChange={handleModeChange}
            options={[
              { value: "automatic", label: "立即发布" },
              { value: "scheduled", label: "定时发布" },
              { value: "manual", label: "仅填表手动发" },
            ]}
          />
        )}
      </div>

      {mode === "automatic" && (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <Zap className="h-3.5 w-3.5 shrink-0" />
          <span>提交后立即按顺序上传、填表并发布到所选账号。</span>
        </div>
      )}

      {mode === "manual" && (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <Clock className="h-3.5 w-3.5 shrink-0" />
          <span>自动上传视频并填写标题与标签，最后一步停留在页面由你亲手点击发布，更适合主力账号。</span>
        </div>
      )}

      {mode === "scheduled" && (
        <div className="space-y-3 pt-1">
          <DateTimeRow value={scheduledAt} onChange={handlePickTime} step5={needStep5} />

          {/* Smart quick presets */}
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-1 text-[11px] text-muted-foreground">常用时间</span>
            {presets.map((preset) => {
              const active =
                Boolean(scheduledAt) &&
                Math.abs(new Date(scheduledAt!).getTime() - new Date(preset.iso).getTime()) < 60_000;
              return (
                <button
                  key={preset.label}
                  type="button"
                  onClick={() => handlePickTime(preset.iso)}
                  className={`rounded-full border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                    active
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-card text-foreground hover:border-foreground/30"
                  }`}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>

          <div className="text-xs text-muted-foreground">
            {(() => {
              const platformList = selectedPlatforms.filter((p) => policies[p]?.supports_platform_schedule);
              const localList = selectedPlatforms.filter((p) => !policies[p]?.supports_platform_schedule);
              if (platformList.length > 0 && localList.length === 0) {
                return "所选平台支持原生定时：提交后立即上传到平台排期，拿到平台确认后即可关闭电脑。";
              }
              if (localList.length > 0 && platformList.length === 0) {
                return "所选平台将由本机到点开始上传，请保持电脑开机、联网且软件处于运行状态。";
              }
              if (platformList.length > 0 && localList.length > 0) {
                return "已按平台能力自动区分：支持原生定时的平台立即上传排期，其余平台由本机到点上传（需保持软件运行）。";
              }
              return "选择目标账号后，会自动显示每个账号采用「平台提前排期」还是「本机到点上传」。";
            })()}
          </div>

          {issues.length > 0 && (
            <div className="flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{issues.join("；")}</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function AccountScheduleOverride({
  common,
  override,
  step5,
  onChange,
}: {
  common: string | null;
  override: string | undefined;
  step5: boolean;
  onChange: (next: string | undefined) => void;
}) {
  const isCustom = override !== undefined;
  return (
    <div className="mt-2 space-y-2 border-t border-border/60 pt-2">
      <div className="flex items-center justify-between text-[11px]">
        <span className="text-muted-foreground">
          {isCustom ? "单独时间" : `跟随统一：${common ? formatLocalDisplay(common) : "未设置"}`}
        </span>
        <div className="flex items-center gap-1.5">
          <span className="text-[10px] text-muted-foreground">单独设</span>
          <Switch
            checked={isCustom}
            aria-label="为该账号单独设置发布时间"
            onCheckedChange={(checked) => onChange(checked ? common || readDefaultScheduleIso() : undefined)}
          />
        </div>
      </div>
      {isCustom && (
        <DateTimeRow
          value={override}
          onChange={(iso) => onChange(iso ?? undefined)}
          step5={step5}
          size="sm"
        />
      )}
    </div>
  );
}
