import { useEffect, useMemo, useRef, useState } from "react";
import { PlatformIcon } from "@/components/PlatformIcon";
import { PLATFORM_LABELS } from "@/lib/api";
import { cn } from "@/lib/utils";
import type { PlatformAggregateState } from "@/components/tasks/taskStatus";

const STATE_PRIORITY: Record<PlatformAggregateState, number> = {
  error: 6,
  warning: 5,
  running: 4,
  queued: 3,
  draft: 2,
  success: 1,
  dismissed: 0,
};

function statusDotClass(state?: PlatformAggregateState): string {
  switch (state) {
    case "success":
      return "bg-emerald-500";
    case "error":
      return "bg-rose-500";
    case "warning":
      return "bg-amber-500";
    case "running":
      return "bg-sky-500 animate-pulse";
    case "draft":
      return "bg-violet-500";
    case "dismissed":
      return "bg-slate-300 dark:bg-slate-600";
    case "queued":
    default:
      return "bg-slate-400 dark:bg-slate-500";
  }
}

function statusStateLabel(state?: PlatformAggregateState): string {
  switch (state) {
    case "error":
      return "失败";
    case "warning":
      return "未知/待确认";
    case "running":
      return "执行中";
    case "queued":
      return "未开始";
    case "draft":
      return "草稿已保存";
    case "success":
      return "已成功";
    case "dismissed":
      return "已忽略";
    default:
      return "未开始";
  }
}

function highestOverflowAlertState(
  hiddenPlatforms: string[],
  platformStates: Record<string, PlatformAggregateState>,
): PlatformAggregateState | null {
  let best: PlatformAggregateState | null = null;
  for (const p of hiddenPlatforms) {
    const st = platformStates[p];
    if (st !== "error" && st !== "warning" && st !== "running") continue;
    if (!best || STATE_PRIORITY[st] > STATE_PRIORITY[best]) {
      best = st;
    }
  }
  return best;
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
  const [width, setWidth] = useState<number>(280);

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

  const fullSummaryTooltip = useMemo(() => {
    if (platforms.length === 0) return `共 ${accountCount} 个账号`;
    return platforms
      .map((p) => {
        const label = PLATFORM_LABELS[p] ?? p;
        const names = platformAccountNames?.[p];
        const stateText = statusStateLabel(platformStates[p]);
        const acctText = names && names.length > 0 ? `：${names.join("、")}` : "";
        return `${label}${acctText} [${stateText}]`;
      })
      .join("\n");
  }, [accountCount, platformAccountNames, platformStates, platforms]);

  // Leave a small right/bottom buffer so bottom-right status dots never clip
  const effectiveWidth = Math.max(width - 6, 120);

  const layout = useMemo(() => {
    const count = platforms.length;
    if (compact) {
      const gap = 6;
      const iconPx = 20;
      const slot = iconPx + gap;
      const perRow = Math.max(3, Math.floor((effectiveWidth + gap) / slot));
      const maxVisible = perRow * 2;
      const overflows = count > maxVisible;
      const visibleCount = overflows ? Math.max(1, maxVisible - 1) : count;
      return {
        iconClass: "h-5 w-5 rounded-[6px]",
        badgeClass: "h-5 min-w-[20px] rounded-[6px] px-1 text-[10px]",
        dotClass: "h-2 w-2",
        gapClass: "gap-1.5",
        wrapClass: "flex-wrap",
        visibleCount,
        hiddenCount: Math.max(0, count - visibleCount),
      };
    }

    // Tier 1: Large single-row logos when only a few platforms are present
    if (count <= 5 && count * 32 + Math.max(0, count - 1) * 8 <= effectiveWidth) {
      return {
        iconClass: "h-8 w-8 rounded-[9px]",
        badgeClass: "h-8 min-w-[32px] rounded-[9px] px-1.5 text-xs",
        dotClass: "h-2.5 w-2.5",
        gapClass: "gap-2",
        wrapClass: "flex-nowrap",
        visibleCount: count,
        hiddenCount: 0,
      };
    }

    // Tier 2: Medium single-row logos when all fit on one line
    if (count * 28 + Math.max(0, count - 1) * 6 <= effectiveWidth) {
      return {
        iconClass: "h-7 w-7 rounded-lg",
        badgeClass: "h-7 min-w-[28px] rounded-lg px-1.5 text-[11px]",
        dotClass: "h-2.5 w-2.5",
        gapClass: "gap-1.5",
        wrapClass: "flex-nowrap",
        visibleCount: count,
        hiddenCount: 0,
      };
    }

    // Tier 3: Wrap cleanly up to 2 rows, capping overflow with +N
    const gap = 6;
    const iconPx = 26;
    const slot = iconPx + gap;
    const perRow = Math.max(3, Math.floor((effectiveWidth + gap) / slot));
    const maxVisible = perRow * 2;
    const overflows = count > maxVisible;
    const visibleCount = overflows ? Math.max(1, maxVisible - 1) : count;
    return {
      iconClass: "h-[26px] w-[26px] rounded-[7px]",
      badgeClass: "h-[26px] min-w-[26px] rounded-[7px] px-1.5 text-[11px]",
      dotClass: "h-2 w-2",
      gapClass: "gap-1.5",
      wrapClass: "flex-wrap",
      visibleCount,
      hiddenCount: Math.max(0, count - visibleCount),
    };
  }, [compact, effectiveWidth, platforms.length]);

  const hiddenPlatforms = useMemo(
    () => (layout.hiddenCount > 0 ? platforms.slice(layout.visibleCount) : []),
    [layout.hiddenCount, layout.visibleCount, platforms],
  );

  const hiddenTooltip = useMemo(() => {
    if (hiddenPlatforms.length === 0) return "";
    return hiddenPlatforms
      .map((p) => {
        const label = PLATFORM_LABELS[p] ?? p;
        const names = platformAccountNames?.[p];
        const st = statusStateLabel(platformStates[p]);
        const acct = names && names.length > 0 ? `（${names.join("、")}）` : "";
        return `${label}${acct}：${st}`;
      })
      .join("\n");
  }, [hiddenPlatforms, platformAccountNames, platformStates]);

  const overflowAlertState = useMemo(
    () => highestOverflowAlertState(hiddenPlatforms, platformStates),
    [hiddenPlatforms, platformStates],
  );

  if (platforms.length === 0) {
    return (
      <div ref={containerRef} className="w-full text-xs text-muted-foreground">
        {accountCount} 个账号
      </div>
    );
  }

  return (
    <div ref={containerRef} className="w-full min-w-0 py-0.5 pr-1" title={fullSummaryTooltip}>
      <div className={cn("flex items-center", layout.gapClass, layout.wrapClass)}>
        {platforms.slice(0, layout.visibleCount).map((p) => {
          const state = platformStates[p];
          const dot = statusDotClass(state);
          const label = PLATFORM_LABELS[p] ?? p;
          const names = platformAccountNames?.[p];
          const stateText = statusStateLabel(state);
          const tip =
            names && names.length > 0
              ? `${label}（${names.join("、")}）· ${stateText}`
              : `${label} · ${stateText}`;
          return (
            <span
              key={p}
              title={tip}
              aria-label={tip}
              className="relative inline-flex shrink-0"
            >
              <PlatformIcon platform={p} size="md" className={layout.iconClass} />
              <span
                className={cn(
                  "absolute -bottom-0.5 -right-0.5 rounded-full ring-2 ring-card",
                  layout.dotClass,
                  dot,
                )}
              />
            </span>
          );
        })}
        {layout.hiddenCount > 0 && (
          <span
            title={`其余 ${layout.hiddenCount} 个平台：\n${hiddenTooltip}`}
            className={cn(
              "relative inline-flex shrink-0 items-center justify-center border border-border bg-muted/70 font-medium tabular-nums text-muted-foreground",
              layout.badgeClass,
            )}
          >
            +{layout.hiddenCount}
            {overflowAlertState && (
              <span
                className={cn(
                  "absolute -bottom-0.5 -right-0.5 rounded-full ring-2 ring-card",
                  layout.dotClass,
                  statusDotClass(overflowAlertState),
                )}
              />
            )}
          </span>
        )}
      </div>
    </div>
  );
}
