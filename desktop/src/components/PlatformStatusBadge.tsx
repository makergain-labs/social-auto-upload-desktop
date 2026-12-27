import type { PlatformLiveStatusEntry } from "@/lib/api";

const ERROR_LABELS: Record<string, string> = {
  user_input: "参数/素材",
  auth_required: "登录过期",
  platform_risk: "平台风控",
  engine_bug: "适配器异常",
  network: "网络超时",
};

const STATUS_STYLE: Record<
  string,
  { label: string; dot: string; pill: string }
> = {
  operational: {
    label: "正常",
    dot: "bg-emerald-500",
    pill: "border-emerald-200 bg-emerald-50/80 text-emerald-700 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-300",
  },
  degraded: {
    label: "波动",
    dot: "bg-amber-500",
    pill: "border-amber-200 bg-amber-50/80 text-amber-800 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-300",
  },
  outage: {
    label: "异常",
    dot: "bg-rose-500",
    pill: "border-rose-200 bg-rose-50/80 text-rose-700 dark:border-rose-900/60 dark:bg-rose-950/40 dark:text-rose-300",
  },
  high_risk: {
    label: "暂不支持投稿",
    dot: "bg-amber-500",
    pill: "border-amber-200 bg-amber-50/80 text-amber-800 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-300",
  },
  no_data: {
    label: "暂无样本",
    dot: "bg-slate-400/70",
    pill: "border-border bg-muted/50 text-muted-foreground",
  },
};

export function formatPlatformStatusTooltip(entry: PlatformLiveStatusEntry): string {
  const meta = STATUS_STYLE[entry.status] ?? STATUS_STYLE.no_data;
  const pct =
    entry.health_rate !== null && entry.health_rate !== undefined
      ? `${Math.round(entry.health_rate * 100)}%`
      : "—";
  const parts = [
    `社区状态：${meta.label}`,
    entry.effective_samples > 0 ? `近 24h 健康率 ${pct}（有效样本 ${entry.effective_samples}）` : "暂无足量匿名样本",
  ];
  if (entry.top_error_code) {
    parts.push(`主要错误：${ERROR_LABELS[entry.top_error_code] ?? entry.top_error_code}`);
  }
  if (entry.versions_seen && entry.versions_seen.length > 0) {
    const shown = entry.versions_seen.slice(0, 2).map((v) => `v${v}`).join(" / ");
    const suffix = entry.versions_seen.length > 2 ? ` 等 ${entry.versions_seen.length} 个版本` : "";
    parts.push(`数据版本：${shown}${suffix}`);
  }
  return parts.join(" · ");
}

export function PlatformStatusBadge({
  entry,
  compact = false,
}: {
  entry?: PlatformLiveStatusEntry | null;
  compact?: boolean;
}) {
  if (!entry) {
    return compact ? null : (
      <span className="inline-flex items-center gap-1 rounded-full border border-border bg-muted/40 px-2 py-0.5 text-[10px] text-muted-foreground">
        <span className="h-1.5 w-1.5 rounded-full bg-slate-400/60" />
        —
      </span>
    );
  }
  const meta = STATUS_STYLE[entry.status] ?? STATUS_STYLE.no_data;
  const tooltip = formatPlatformStatusTooltip(entry);
  const pct =
    entry.health_rate !== null && entry.health_rate !== undefined
      ? `${Math.round(entry.health_rate * 100)}%`
      : null;

  if (compact) {
    if (entry.status === "no_data") return null;
    return (
      <span
        className={`inline-block h-1.5 w-1.5 shrink-0 rounded-full ${meta.dot}`}
        title={tooltip}
        aria-label={tooltip}
      />
    );
  }

  return (
    <span
      title={tooltip}
      className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] font-medium whitespace-nowrap ${meta.pill}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${meta.dot}`} />
      <span>{meta.label}</span>
      {pct && entry.effective_samples >= 5 && <span className="tabular-nums">{pct}</span>}
    </span>
  );
}
