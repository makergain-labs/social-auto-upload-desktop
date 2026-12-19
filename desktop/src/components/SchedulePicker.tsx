import { useMemo } from "react";
import { AlertTriangle, CalendarClock, Clock, Zap } from "lucide-react";
import { Switch } from "@/components/ui/switch";
import { TabsBar } from "@/components/ui/tabs";
import type { PlatformPolicyItem } from "@/lib/api";

export type PublishMode = "automatic" | "scheduled" | "manual";

const SCHEDULE_MEMORY_KEY = "sau_desktop_last_schedule_v1";

const beijingFormatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

export function toBeijingParts(iso: string | null): { date: string; hour: string; minute: string } {
  const target = iso ? new Date(iso) : new Date(Date.now() + 2 * 3600_000 + 5 * 60_000);
  const safe = Number.isNaN(target.getTime()) ? new Date(Date.now() + 2 * 3600_000) : target;
  const parts = Object.fromEntries(
    beijingFormatter.formatToParts(safe).map((p) => [p.type, p.value]),
  );
  return {
    date: `${parts.year}-${parts.month}-${parts.day}`,
    hour: parts.hour ?? "18",
    minute: parts.minute ?? "00",
  };
}

export function fromBeijingParts(date: string, hour: string, minute: string): string | null {
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return null;
  const hh = hour.padStart(2, "0");
  const mm = minute.padStart(2, "0");
  const d = new Date(`${date}T${hh}:${mm}:00+08:00`);
  if (Number.isNaN(d.getTime())) return null;
  return d.toISOString();
}

export function formatBeijingDisplay(iso: string | null): string {
  if (!iso) return "未设置时间";
  const { date, hour, minute } = toBeijingParts(iso);
  return `${date} ${hour}:${minute}（北京时间）`;
}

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
    const saved = localStorage.getItem(SCHEDULE_MEMORY_KEY);
    if (saved) {
      const { hour, minute } = toBeijingParts(saved);
      const today = toBeijingParts(new Date(nowMs).toISOString()).date;
      const candidate = fromBeijingParts(today, hour, minute);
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
  const nowMs = Date.now();
  const today = toBeijingParts(new Date(nowMs).toISOString()).date;
  const tomorrow = toBeijingParts(new Date(nowMs + 86400_000).toISOString()).date;
  const inTwoHours = new Date(Math.ceil((nowMs + 2 * 3600_000 + 60_000) / (5 * 60_000)) * (5 * 60_000));

  const candidates: Array<{ label: string; iso: string | null }> = [
    { label: "2 小时后", iso: inTwoHours.toISOString() },
    { label: "今天 18:00", iso: fromBeijingParts(today, "18", "00") },
    { label: "今天 20:00", iso: fromBeijingParts(today, "20", "00") },
    { label: "明天 08:00", iso: fromBeijingParts(tomorrow, "08", "00") },
    { label: "明天 12:00", iso: fromBeijingParts(tomorrow, "12", "00") },
    { label: "明天 18:00", iso: fromBeijingParts(tomorrow, "18", "00") },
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
  const { minute } = toBeijingParts(iso);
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

const HOURS = Array.from({ length: 24 }, (_, i) => String(i).padStart(2, "0"));
const MINUTES_1 = Array.from({ length: 60 }, (_, i) => String(i).padStart(2, "0"));
const MINUTES_5 = Array.from({ length: 12 }, (_, i) => String(i * 5).padStart(2, "0"));

function DateTimeRow({
  value,
  onChange,
  step5,
}: {
  value: string | null;
  onChange: (nextIso: string | null) => void;
  step5: boolean;
}) {
  const parts = toBeijingParts(value);
  const minutes = step5 ? MINUTES_5 : MINUTES_1;
  const snappedMinute =
    step5 && Number(parts.minute) % 5 !== 0
      ? String(Math.floor(Number(parts.minute) / 5) * 5).padStart(2, "0")
      : parts.minute;

  return (
    <div className="flex flex-wrap items-center gap-2">
      <input
        type="date"
        value={parts.date}
        onChange={(e) => onChange(fromBeijingParts(e.target.value, parts.hour, snappedMinute))}
        className="h-9 rounded-md border border-input bg-background px-3 text-sm shadow-2xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
      />
      <select
        value={parts.hour}
        onChange={(e) => onChange(fromBeijingParts(parts.date, e.target.value, snappedMinute))}
        className="h-9 rounded-md border border-input bg-background px-2.5 text-sm shadow-2xs"
        aria-label="小时"
      >
        {HOURS.map((h) => (
          <option key={h} value={h}>
            {h} 时
          </option>
        ))}
      </select>
      <select
        value={snappedMinute}
        onChange={(e) => onChange(fromBeijingParts(parts.date, parts.hour, e.target.value))}
        className="h-9 rounded-md border border-input bg-background px-2.5 text-sm shadow-2xs"
        aria-label="分钟"
      >
        {minutes.map((m) => (
          <option key={m} value={m}>
            {m} 分
          </option>
        ))}
      </select>
      <span className="text-xs text-muted-foreground">北京时间</span>
    </div>
  );
}

export function SchedulePicker({
  mode,
  onModeChange,
  scheduledAt,
  onScheduledAtChange,
  selectedPlatforms,
  policies,
}: {
  mode: PublishMode;
  onModeChange: (mode: PublishMode) => void;
  scheduledAt: string | null;
  onScheduledAtChange: (iso: string | null) => void;
  selectedPlatforms: string[];
  policies: Record<string, PlatformPolicyItem>;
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
          <span>发布方式与时间</span>
        </div>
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

          <div className="text-[11px] text-muted-foreground">
            现在上传并设定排期，到点自动发布；在右侧「目标账号」里可为单个账号单独调整时间。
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
          {isCustom ? "单独时间" : `跟随统一：${common ? formatBeijingDisplay(common).replace("（北京时间）", "") : "未设置"}`}
        </span>
        <div className="flex items-center gap-1.5">
          <span className="text-[10px] text-muted-foreground">单独设</span>
          <Switch
            checked={isCustom}
            onCheckedChange={(checked) => onChange(checked ? common || readDefaultScheduleIso() : undefined)}
          />
        </div>
      </div>
      {isCustom && (
        <DateTimeRow
          value={override}
          onChange={(iso) => onChange(iso ?? undefined)}
          step5={step5}
        />
      )}
    </div>
  );
}
