import { motion } from "framer-motion";
import { MOTION_SPRINGS } from "@/lib/motion";
import { cn } from "@/lib/utils";

export interface TabOption {
  value: string;
  label: string;
  count?: number;
  dot?: boolean;
}

export function TabsBar({
  options,
  value,
  onChange,
  layoutId = "sau-tabs-indicator",
  className,
}: {
  options: TabOption[];
  value: string;
  onChange: (value: string) => void;
  layoutId?: string;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "inline-flex items-center gap-1 rounded-lg border border-border bg-muted/70 p-1",
        className,
      )}
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            onClick={() => onChange(opt.value)}
            className={cn(
              "relative rounded-md px-3 py-1.5 text-xs font-medium transition-colors active:scale-[0.98]",
              active ? "text-foreground" : "text-muted-foreground hover:text-foreground",
            )}
          >
            {active && (
              <motion.span
                layoutId={layoutId}
                transition={MOTION_SPRINGS.indicator}
                className="absolute inset-0 rounded-md border border-border/60 bg-background shadow-xs"
              />
            )}
            <span className="relative z-10 inline-flex items-center gap-1.5">
              {opt.label}
              {opt.dot && (
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-500" />
              )}
              {typeof opt.count === "number" && (
                <span className="rounded-full bg-muted px-1.5 py-0 text-[10px] text-muted-foreground">
                  {opt.count}
                </span>
              )}
            </span>
          </button>
        );
      })}
    </div>
  );
}
