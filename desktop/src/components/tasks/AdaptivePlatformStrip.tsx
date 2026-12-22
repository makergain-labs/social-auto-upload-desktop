import { useEffect, useMemo, useRef, useState } from "react";
import { PlatformIcon } from "@/components/PlatformIcon";
import { PLATFORM_LABELS } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { PlatformAggregateState } from "@/components/tasks/taskStatus";

function estimatePillWidth(platform: string): number {
  const label = PLATFORM_LABELS[platform] ?? platform;
  let units = 0;
  for (const ch of label) {
    units += ch.charCodeAt(0) > 127 ? 11.5 : 6.8;
  }
  // icon (16) + gap (4) + horizontal padding (12) + border (2) + small status dot slack (4)
  return Math.ceil(38 + units);
}

function statusDotClass(state?: PlatformAggregateState): string | null {
  switch (state) {
    case "error":
      return "bg-rose-500";
    case "warning":
      return "bg-amber-500";
    case "running":
      return "bg-sky-500 animate-pulse";
    default:
      return null;
  }
}

function statusStateLabel(state?: PlatformAggregateState): string {
  switch (state) {
    case "error":
      return "异常/失败";
    case "warning":
      return "待处理";
    case "running":
      return "执行中";
    case "queued":
      return "排队/定时";
    case "success":
      return "已成功";
    case "dismissed":
      return "已忽略";
    default:
      return "";
  }
}

export function AdaptivePlatformStrip({
  platforms,
  platformStates,
  accountCount,
  compact = false,
  platformAccountNames,
}: {
  platforms: string[];
  platformStates: Record<string, PlatformAggregateState>;
  accountCount: number;
  compact?: boolean;
  platformAccountNames?: Record<string, string[]>;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState<number>(240);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const update = () => {
      const next = Math.floor(el.getBoundingClientRect().width);
      if (next > 0) setWidth(next);
    };
    update();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", update);
      return () => window.removeEventListener("resize", update);
    }
    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const next = Math.floor(entry.contentRect.width);
        if (next > 0) setWidth(next);
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const allLabels = useMemo(
    () => platforms.map((p) => PLATFORM_LABELS[p] ?? p),
    [platforms],
  );

  const fullSummaryTooltip = useMemo(() => {
    if (platforms.length === 0) return `共 ${accountCount} 个账号`;
    return platforms
      .map((p) => {
        const label = PLATFORM_LABELS[p] ?? p;
        const names = platformAccountNames?.[p];
        const stateText = statusStateLabel(platformStates[p]);
        const acctText = names && names.length > 0 ? `：${names.join("、")}` : "";
        const stSuffix = stateText ? ` [${stateText}]` : "";
        return `${label}${acctText}${stSuffix}`;
      })
      .join("\n");
  }, [accountCount, platformAccountNames, platformStates, platforms]);

  // First check: can ALL platforms fit cleanly as labeled real-logo pills?
  const pillGap = 4;
  const totalLabeledWidth = useMemo(() => {
    if (platforms.length === 0) return 0;
    return (
      platforms.reduce((sum, p) => sum + estimatePillWidth(p), 0) +
      Math.max(0, platforms.length - 1) * pillGap
    );
  }, [platforms]);

  const canShowAllLabeled =
    platforms.length > 0 && !compact && totalLabeledWidth <= Math.max(width, 160);

  // Fallback: render crisp real logos, expanding to as many as fit before +N
  const logoSlot = compact ? 22 : 26;
  const allLogosFit = platforms.length * logoSlot <= Math.max(width, 160);
  const visibleLogoCount = allLogosFit
    ? platforms.length
    : Math.max(2, Math.floor((Math.max(width, 120) - 36) / logoSlot));
  const hiddenCount = Math.max(0, platforms.length - visibleLogoCount);
  const hiddenTooltip = useMemo(() => {
    if (hiddenCount <= 0) return "";
    return platforms
      .slice(visibleLogoCount)
      .map((p) => {
        const label = PLATFORM_LABELS[p] ?? p;
        const st = statusStateLabel(platformStates[p]);
        return st ? `${label}（${st}）` : label;
      })
      .join("、");
  }, [hiddenCount, platformStates, platforms, visibleLogoCount]);

  if (platforms.length === 0) {
    return (
      <div ref={containerRef} className="w-full text-xs text-muted-foreground">
        {accountCount} 个账号
      </div>
    );
  }

  return (
    <div ref={containerRef} className="w-full min-w-0 space-y-1" title={fullSummaryTooltip}>
      {canShowAllLabeled ? (
        <div className="flex flex-nowrap items-center gap-1 overflow-hidden">
          {platforms.map((p) => {
            const dot = statusDotClass(platformStates[p]);
            const label = PLATFORM_LABELS[p] ?? p;
            const names = platformAccountNames?.[p];
            const tip =
              names && names.length > 0
                ? `${label}（${names.join("、")}）${statusStateLabel(platformStates[p]) ? ` · ${statusStateLabel(platformStates[p])}` : ""}`
                : label;
            return (
              <span
                key={p}
                title={tip}
                className={cn(
                  "relative inline-flex shrink-0 items-center gap-1 rounded-md border bg-card px-1.5 py-0.5 text-[11px] leading-none text-foreground",
                  platformStates[p] === "error"
                    ? "border-rose-300 dark:border-rose-800/80"
                    : platformStates[p] === "warning"
                      ? "border-amber-300 dark:border-amber-800/80"
                      : "border-border/80",
                )}
              >
                <PlatformIcon platform={p} size="xs" />
                <span>{label}</span>
                {dot && (
                  <span
                    className={cn(
                      "h-1.5 w-1.5 shrink-0 rounded-full",
                      dot,
                    )}
                  />
                )}
              </span>
            );
          })}
        </div>
      ) : (
        <div className="flex flex-nowrap items-center gap-1.5 overflow-hidden">
          {platforms.slice(0, visibleLogoCount).map((p) => {
            const dot = statusDotClass(platformStates[p]);
            const label = PLATFORM_LABELS[p] ?? p;
            const names = platformAccountNames?.[p];
            const tip =
              names && names.length > 0
                ? `${label}（${names.join("、")}）${statusStateLabel(platformStates[p]) ? ` · ${statusStateLabel(platformStates[p])}` : ""}`
                : label;
            return (
              <span key={p} title={tip} className="relative inline-flex shrink-0">
                <PlatformIcon platform={p} size={compact ? "xs" : "sm"} />
                {dot && (
                  <span
                    className={cn(
                      "absolute -right-0.5 -top-0.5 h-2 w-2 rounded-full ring-2 ring-card",
                      dot,
                    )}
                  />
                )}
              </span>
            );
          })}
          {hiddenCount > 0 && (
            <span
              title={`其余平台：${hiddenTooltip}`}
              className="inline-flex h-5 shrink-0 items-center rounded-md border border-border bg-muted/70 px-1.5 text-[10px] font-medium tabular-nums text-muted-foreground"
            >
              +{hiddenCount}
            </span>
          )}
        </div>
      )}

      <div className="flex min-w-0 items-center gap-1 text-[11px] text-muted-foreground">
        {!canShowAllLabeled && (
          <>
            <span className="min-w-0 truncate">{allLabels.join("、")}</span>
            <span className="shrink-0">·</span>
          </>
        )}
        <span className="shrink-0 tabular-nums">{accountCount} 个账号</span>
      </div>
    </div>
  );
}
