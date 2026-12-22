import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

export type UiFontScalePreset = "auto" | "md" | "lg" | "xl";

interface StageMeta {
  key: UiFontScalePreset;
  title: string;
  subtitle: string;
  fillPct: number;
  thumbLeft: string;
  color: string;
  ringShadow: string;
  badgeClass: string;
}

const STAGES: StageMeta[] = [
  {
    key: "auto",
    title: "小豆 · 自动",
    subtitle: "适配当前屏幕",
    fillPct: 0,
    thumbLeft: "10%",
    color: "#22C55E",
    ringShadow: "0 0 0 3px rgba(34, 197, 94, 0.18)",
    badgeClass: "bg-emerald-500/12",
  },
  {
    key: "md",
    title: "发芽 · +8%",
    subtitle: "稍大一号更舒展",
    fillPct: 33.33,
    thumbLeft: "36.66%",
    color: "#22C55E",
    ringShadow: "0 0 0 3px rgba(34, 197, 94, 0.18)",
    badgeClass: "bg-emerald-500/15",
  },
  {
    key: "lg",
    title: "长高 · +16%",
    subtitle: "阅读更省力",
    fillPct: 66.66,
    thumbLeft: "63.33%",
    color: "#16A34A",
    ringShadow: "0 0 0 3px rgba(22, 163, 74, 0.2)",
    badgeClass: "bg-emerald-500/18",
  },
  {
    key: "xl",
    title: "金豆大字 · +24%",
    subtitle: "满格金豆视野",
    fillPct: 100,
    thumbLeft: "90%",
    color: "#F59E0B",
    ringShadow: "0 0 0 3px rgba(245, 158, 11, 0.25)",
    badgeClass: "bg-amber-500/18",
  },
];

const BEAN_BODY =
  "M 0,-6.6 C 5.6,-6.6 9.6,-3.2 9.4,1.4 C 9.2,5.4 5.8,7.0 2.8,5.0 C 1.0,3.8 -1.0,3.8 -2.8,5.0 C -5.8,7.0 -9.2,5.4 -9.4,1.4 C -9.6,-3.2 -5.6,-6.6 0,-6.6 Z";
const BEAN_HIGHLIGHT = "M -4.2,-3.0 C -1.8,-4.2 1.6,-4.2 4.0,-3.0";

function SproutIcon({ stage }: { stage: UiFontScalePreset }) {
  if (stage === "auto") {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <g transform="translate(12, 13.5) rotate(-18) scale(0.72)">
          <path d={BEAN_BODY} fill="#22C55E" />
          <path
            d={BEAN_HIGHLIGHT}
            stroke="#BBF7D0"
            strokeWidth="1.5"
            strokeLinecap="round"
          />
        </g>
      </svg>
    );
  }

  if (stage === "md") {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <path
          d="M12 14.5 C12 10.5 11.2 9.2 9.2 8.2"
          stroke="#16A34A"
          strokeWidth="1.8"
          strokeLinecap="round"
        />
        <path
          d="M12 10.2 C13.8 7.4 16.2 7.2 17 8.4 C15.8 10.2 13.8 10.8 12 10.2 Z"
          fill="#4ADE80"
        />
        <g transform="translate(12, 16) rotate(-10) scale(0.68)">
          <path d={BEAN_BODY} fill="#22C55E" />
          <path
            d={BEAN_HIGHLIGHT}
            stroke="#BBF7D0"
            strokeWidth="1.5"
            strokeLinecap="round"
          />
        </g>
      </svg>
    );
  }

  if (stage === "lg") {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <path
          d="M12 15.5 L12 8.5"
          stroke="#15803D"
          strokeWidth="1.9"
          strokeLinecap="round"
        />
        <path
          d="M12 9.8 C9.2 6.8 6 7 5.2 8.5 C6.8 10.8 9.6 11 12 9.8 Z"
          fill="#4ADE80"
        />
        <path
          d="M12 8.8 C14.6 5.2 18 5.2 18.8 7 C17.2 9.5 14.4 9.8 12 8.8 Z"
          fill="#22C55E"
        />
        <circle cx="17.8" cy="4.2" r="1.2" fill="#4ADE80" />
        <g transform="translate(12, 17.5) scale(0.62)">
          <path d={BEAN_BODY} fill="#16A34A" />
          <path
            d={BEAN_HIGHLIGHT}
            stroke="#BBF7D0"
            strokeWidth="1.4"
            strokeLinecap="round"
          />
        </g>
      </svg>
    );
  }

  return (
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M19 3.2L19.7 5L21.5 5.7L19.7 6.4L19 8.2L18.3 6.4L16.5 5.7L18.3 5Z"
        fill="#F59E0B"
      />
      <path
        d="M5.2 6.2L5.7 7.5L7 8L5.7 8.5L5.2 9.8L4.7 8.5L3.4 8L4.7 7.5Z"
        fill="#FBBF24"
      />
      <path
        d="M12 10.5 L12 6.5"
        stroke="#D97706"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
      <path
        d="M12 7.5 C9.4 4.8 6.8 5.2 6.2 6.6 C7.8 8.4 10 8.5 12 7.5 Z"
        fill="#FBBF24"
      />
      <path
        d="M12 7.5 C14.6 4.8 17.2 5.2 17.8 6.6 C16.2 8.4 14 8.5 12 7.5 Z"
        fill="#F59E0B"
      />
      <g transform="translate(12, 15.2) rotate(-14) scale(0.88)">
        <path d={BEAN_BODY} fill="#F59E0B" />
        <path
          d={BEAN_HIGHLIGHT}
          stroke="#FEF3C7"
          strokeWidth="1.6"
          strokeLinecap="round"
        />
      </g>
    </svg>
  );
}

export function FontScalePopover({
  value,
  onChange,
  collapsed = false,
}: {
  value: UiFontScalePreset;
  onChange: (preset: UiFontScalePreset) => void;
  collapsed?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const shouldReduceMotion = useReducedMotion();

  const stageIndex = Math.max(
    0,
    STAGES.findIndex((s) => s.key === value),
  );
  const stage = STAGES[stageIndex];
  const isScaled = value !== "auto";
  const isMax = value === "xl";

  useEffect(() => {
    setOpen(false);
  }, [collapsed]);

  useEffect(() => {
    if (!open) return;

    const handlePointerDown = (event: PointerEvent) => {
      if (
        containerRef.current &&
        !containerRef.current.contains(event.target as Node)
      ) {
        setOpen(false);
      }
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
      }
    };

    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  const springTransition = shouldReduceMotion
    ? { duration: 0 }
    : { type: "spring" as const, stiffness: 460, damping: 28 };

  return (
    <div ref={containerRef} className="relative overflow-visible">
      <button
        type="button"
        onClick={() => setOpen((curr) => !curr)}
        aria-label="文字大小"
        aria-haspopup="dialog"
        aria-expanded={open}
        title={`文字大小：${stage.title}`}
        className={cn(
          "relative flex items-center justify-center rounded-md text-[12px] font-semibold tracking-tight transition-colors hover:bg-muted/70 hover:text-foreground select-none",
          collapsed ? "h-8 w-8" : "h-7 w-7",
          open || isScaled
            ? "bg-muted/60 text-foreground"
            : "text-muted-foreground",
        )}
      >
        <span>Aa</span>
        <AnimatePresence>
          {isScaled && (
            <motion.span
              key={isMax ? "gold-dot" : "green-dot"}
              initial={shouldReduceMotion ? { opacity: 1 } : { scale: 0, opacity: 0 }}
              animate={{ scale: 1, opacity: 1 }}
              exit={shouldReduceMotion ? { opacity: 0 } : { scale: 0, opacity: 0 }}
              transition={springTransition}
              style={{ backgroundColor: stage.color }}
              className="pointer-events-none absolute right-0.5 top-0.5 h-2 w-2 rounded-full ring-1 ring-background"
            />
          )}
        </AnimatePresence>
      </button>

      <AnimatePresence>
        {open && (
          <motion.div
            role="dialog"
            aria-label="文字大小调节"
            initial={
              shouldReduceMotion
                ? { opacity: 0 }
                : collapsed
                  ? { opacity: 0, x: -6, scale: 0.94 }
                  : { opacity: 0, y: 6, scale: 0.94 }
            }
            animate={{ opacity: 1, x: 0, y: 0, scale: 1 }}
            exit={
              shouldReduceMotion
                ? { opacity: 0 }
                : collapsed
                  ? { opacity: 0, x: -6, scale: 0.94 }
                  : { opacity: 0, y: 6, scale: 0.94 }
            }
            transition={
              shouldReduceMotion
                ? { duration: 0.1 }
                : { type: "spring", stiffness: 480, damping: 30 }
            }
            className={cn(
              "absolute z-40 w-[13rem] rounded-xl border border-border bg-popover/95 p-3 text-popover-foreground shadow-lg backdrop-blur-md",
              collapsed
                ? "bottom-0 left-full ml-2.5 origin-bottom-left"
                : "bottom-full right-0 mb-2.5 origin-bottom-right",
            )}
          >
            {/* Top preview strip */}
            <div className="mb-2.5 flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2">
                <motion.div
                  key={value}
                  initial={
                    shouldReduceMotion ? { opacity: 1 } : { scale: 0.78, y: 3 }
                  }
                  animate={{ scale: 1, y: 0 }}
                  transition={springTransition}
                  className={cn(
                    "flex h-8 w-8 shrink-0 items-center justify-center rounded-lg",
                    stage.badgeClass,
                  )}
                >
                  <SproutIcon stage={value} />
                </motion.div>
                <div className="min-w-0 leading-tight">
                  <div
                    className={cn(
                      "truncate text-xs font-semibold",
                      isMax
                        ? "text-amber-600 dark:text-amber-400"
                        : "text-foreground",
                    )}
                  >
                    {stage.title}
                  </div>
                  <div className="truncate text-[11px] text-muted-foreground">
                    {stage.subtitle}
                  </div>
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                {isScaled && (
                  <button
                    type="button"
                    onClick={() => onChange("auto")}
                    className="rounded-md bg-muted px-1.5 py-0.5 text-[10.5px] font-medium text-foreground transition-opacity hover:opacity-80"
                  >
                    重置
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setOpen(false)}
                  aria-label="收起文字大小调节"
                  className="flex h-5 w-5 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            </div>

            {/* Bottom 4-detent magnetic track */}
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={stageIndex === 0}
                onClick={() =>
                  onChange(STAGES[Math.max(0, stageIndex - 1)].key)
                }
                aria-label="减小文字"
                className="flex h-6 w-5 items-center justify-center rounded text-[10.5px] font-semibold text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground disabled:opacity-35 disabled:hover:bg-transparent disabled:hover:text-muted-foreground"
              >
                A
              </button>

              <div className="relative flex h-7 flex-1 items-center">
                <div className="relative h-1.5 w-full overflow-hidden rounded-full bg-muted">
                  <motion.div
                    initial={false}
                    animate={{
                      width: `${stage.fillPct}%`,
                      backgroundColor: stage.color,
                    }}
                    transition={springTransition}
                    className="absolute left-0 top-0 h-full rounded-full"
                  />
                </div>

                {/* Clickable detent stops aligned to thumb centers */}
                {STAGES.map((item) => {
                  const active = item.key === value;
                  return (
                    <button
                      key={item.key}
                      type="button"
                      onClick={() => onChange(item.key)}
                      aria-label={item.title}
                      aria-pressed={active}
                      style={{ left: item.thumbLeft }}
                      className="absolute top-1/2 z-10 flex h-7 w-7 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <span className="h-1.5 w-1.5 rounded-full bg-muted-foreground/35" />
                    </button>
                  );
                })}

                {/* Spring thumb */}
                <motion.div
                  initial={false}
                  animate={{
                    left: stage.thumbLeft,
                    backgroundColor: stage.color,
                    boxShadow: stage.ringShadow,
                  }}
                  transition={springTransition}
                  className="pointer-events-none absolute top-1/2 z-20 h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white dark:border-card"
                />
              </div>

              <button
                type="button"
                disabled={stageIndex === STAGES.length - 1}
                onClick={() =>
                  onChange(
                    STAGES[Math.min(STAGES.length - 1, stageIndex + 1)].key,
                  )
                }
                aria-label="放大文字"
                className="flex h-6 w-5 items-center justify-center rounded text-[15px] font-bold text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground disabled:opacity-35 disabled:hover:bg-transparent disabled:hover:text-muted-foreground"
              >
                A
              </button>
            </div>

            {/* Pointer tail */}
            <div
              aria-hidden="true"
              className={cn(
                "pointer-events-none absolute h-3 w-3 rotate-45 border-border bg-popover/95",
                collapsed
                  ? "bottom-2.5 -left-1.5 border-b border-l"
                  : "-bottom-1.5 right-2.5 border-b border-r",
              )}
            />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
