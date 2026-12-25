import * as React from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { Calendar, ChevronDown, ChevronLeft, ChevronRight, Clock } from "lucide-react";
import { popoverMotionProps } from "@/lib/motion";
import { cn } from "@/lib/utils";

const WEEKDAY_HEADERS = ["一", "二", "三", "四", "五", "六", "日"];
const WEEKDAY_LABELS = ["日", "一", "二", "三", "四", "五", "六"];
const HOURS = Array.from({ length: 24 }, (_, i) => String(i).padStart(2, "0"));
const MINUTES_1 = Array.from({ length: 60 }, (_, i) => String(i).padStart(2, "0"));
const MINUTES_5 = Array.from({ length: 12 }, (_, i) => String(i * 5).padStart(2, "0"));

const TRIGGER_SIZE_CLASSES: Record<"sm" | "md", string> = {
  sm: "h-8 px-2.5 text-xs",
  md: "h-9 px-3 text-xs",
};

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function getTodayStr(): string {
  const now = new Date();
  return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
}

function parseDateStr(dateStr: string): { year: number; month: number; day: number } | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(dateStr)) return null;
  const [y, m, d] = dateStr.split("-").map(Number);
  const check = new Date(y, m - 1, d);
  if (
    Number.isNaN(check.getTime()) ||
    check.getFullYear() !== y ||
    check.getMonth() !== m - 1 ||
    check.getDate() !== d
  ) {
    return null;
  }
  return { year: y, month: m - 1, day: d };
}

function formatDateObj(d: Date): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

function formatSummaryDate(dateStr: string): string {
  const parsed = parseDateStr(dateStr);
  if (!parsed) return "未选日期";
  const d = new Date(parsed.year, parsed.month, parsed.day);
  return `${parsed.month + 1}月${parsed.day}日 周${WEEKDAY_LABELS[d.getDay()]}`;
}

function snapMinute(minute: string, step5: boolean): string {
  const num = Number.parseInt(minute, 10);
  if (Number.isNaN(num) || num < 0 || num > 59) return "00";
  if (step5 && num % 5 !== 0) {
    return pad2(Math.floor(num / 5) * 5);
  }
  return pad2(num);
}

interface PopoverPosition {
  placement: "bottom" | "top";
  left: number;
  top?: number;
  bottom?: number;
}

function usePopoverState({
  popoverWidth,
  popoverHeight,
}: {
  popoverWidth: number;
  popoverHeight: number;
}) {
  const [open, setOpen] = React.useState(false);
  const [position, setPosition] = React.useState<PopoverPosition | null>(null);
  const triggerRef = React.useRef<HTMLButtonElement | null>(null);
  const popoverRef = React.useRef<HTMLDivElement | null>(null);

  const updatePosition = React.useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const gap = 6;
    const margin = 8;

    const spaceBelow = window.innerHeight - rect.bottom - gap - margin;
    const spaceAbove = rect.top - gap - margin;
    const flip = spaceBelow < popoverHeight && spaceAbove > spaceBelow;
    const placement: "bottom" | "top" = flip ? "top" : "bottom";

    const maxLeft = Math.max(margin, window.innerWidth - popoverWidth - margin);
    const left = Math.min(Math.max(margin, rect.left), maxLeft);

    if (placement === "bottom") {
      const maxTop = Math.max(margin, window.innerHeight - popoverHeight - margin);
      const top = Math.min(rect.bottom + gap, maxTop);
      setPosition({ placement, left, top });
    } else {
      const maxBottom = Math.max(margin, window.innerHeight - popoverHeight - margin);
      const bottom = Math.min(window.innerHeight - rect.top + gap, maxBottom);
      setPosition({ placement, left, bottom });
    }
  }, [popoverHeight, popoverWidth]);

  React.useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
  }, [open, updatePosition]);

  React.useEffect(() => {
    if (!open) return;

    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target) || popoverRef.current?.contains(target)) {
        return;
      }
      setOpen(false);
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };

    const handleScrollOrResize = (event: Event) => {
      if (event.type === "scroll") {
        const target = event.target;
        if (target instanceof Node && popoverRef.current?.contains(target)) {
          return;
        }
        const trigger = triggerRef.current;
        if (!trigger) return;
        const rect = trigger.getBoundingClientRect();
        if (rect.bottom < 0 || rect.top > window.innerHeight) {
          setOpen(false);
          return;
        }
      }
      updatePosition();
    };

    document.addEventListener("mousedown", handlePointerDown);
    window.addEventListener("keydown", handleKeyDown, true);
    window.addEventListener("resize", handleScrollOrResize);
    window.addEventListener("scroll", handleScrollOrResize, true);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      window.removeEventListener("keydown", handleKeyDown, true);
      window.removeEventListener("resize", handleScrollOrResize);
      window.removeEventListener("scroll", handleScrollOrResize, true);
    };
  }, [open, updatePosition]);

  return { open, setOpen, position, triggerRef, popoverRef };
}

function CalendarPanel({
  selectedDate,
  viewYear,
  viewMonth,
  onViewChange,
  onSelectDate,
  minDate,
  className,
}: {
  selectedDate: string;
  viewYear: number;
  viewMonth: number;
  onViewChange: (year: number, month: number) => void;
  onSelectDate: (date: string) => void;
  minDate?: string;
  className?: string;
}) {
  const todayStr = React.useMemo(() => getTodayStr(), []);
  const cells = React.useMemo(() => {
    const first = new Date(viewYear, viewMonth, 1);
    const firstDow = (first.getDay() + 6) % 7; // Monday = 0
    return Array.from({ length: 42 }, (_, i) => {
      const d = new Date(viewYear, viewMonth, 1 - firstDow + i);
      const dateStr = formatDateObj(d);
      const isCurrentMonth = d.getMonth() === viewMonth && d.getFullYear() === viewYear;
      const isSelected = dateStr === selectedDate;
      const isToday = dateStr === todayStr;
      const disabled = Boolean(minDate && dateStr < minDate);
      return {
        dateStr,
        day: d.getDate(),
        year: d.getFullYear(),
        month: d.getMonth(),
        isCurrentMonth,
        isSelected,
        isToday,
        disabled,
      };
    });
  }, [minDate, selectedDate, todayStr, viewMonth, viewYear]);

  const shiftMonth = (delta: number) => {
    const next = new Date(viewYear, viewMonth + delta, 1);
    onViewChange(next.getFullYear(), next.getMonth());
  };

  return (
    <div className={cn("p-3", className)}>
      <div className="mb-2 flex items-center justify-between gap-1">
        <button
          type="button"
          onClick={() => shiftMonth(-1)}
          aria-label="上个月"
          className="inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <ChevronLeft className="h-3.5 w-3.5" />
        </button>
        <div className="text-xs font-semibold tabular-nums text-foreground">
          {viewYear}年 {pad2(viewMonth + 1)}月
        </div>
        <button
          type="button"
          onClick={() => shiftMonth(1)}
          aria-label="下个月"
          className="inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
        >
          <ChevronRight className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="mb-1 grid grid-cols-7 text-center">
        {WEEKDAY_HEADERS.map((wd) => (
          <div key={wd} className="py-1 text-[10px] font-medium text-muted-foreground">
            {wd}
          </div>
        ))}
      </div>

      <div className="grid grid-cols-7 gap-0.5">
        {cells.map((cell) => (
          <button
            key={cell.dateStr}
            type="button"
            disabled={cell.disabled}
            onClick={() => {
              if (cell.disabled) return;
              if (!cell.isCurrentMonth) {
                onViewChange(cell.year, cell.month);
              }
              onSelectDate(cell.dateStr);
            }}
            className={cn(
              "inline-flex h-7 w-7 items-center justify-center justify-self-center rounded-md text-[11px] tabular-nums transition-colors",
              cell.isSelected
                ? "bg-primary font-semibold text-primary-foreground shadow-2xs"
                : cell.isToday
                  ? "bg-accent/70 font-semibold text-foreground ring-1 ring-primary/30 hover:bg-accent"
                  : cell.isCurrentMonth
                    ? "text-foreground hover:bg-accent"
                    : "text-muted-foreground/45 hover:bg-accent/50",
              cell.disabled && "pointer-events-none opacity-30",
            )}
          >
            {cell.day}
          </button>
        ))}
      </div>
    </div>
  );
}

function TimeColumnsPanel({
  hour,
  minute,
  step5,
  open,
  onSelectHour,
  onSelectMinute,
  className,
}: {
  hour: string;
  minute: string;
  step5: boolean;
  open: boolean;
  onSelectHour: (h: string) => void;
  onSelectMinute: (m: string) => void;
  className?: string;
}) {
  const hourListRef = React.useRef<HTMLDivElement | null>(null);
  const minuteListRef = React.useRef<HTMLDivElement | null>(null);
  const hourBtnRefs = React.useRef<Record<string, HTMLButtonElement | null>>({});
  const minuteBtnRefs = React.useRef<Record<string, HTMLButtonElement | null>>({});
  const minutes = step5 ? MINUTES_5 : MINUTES_1;
  const snappedMin = snapMinute(minute, step5);

  React.useLayoutEffect(() => {
    if (!open) return;
    const centerInContainer = (
      container: HTMLDivElement | null,
      btn: HTMLButtonElement | null,
    ) => {
      if (!container || !btn) return;
      container.scrollTop = btn.offsetTop - container.clientHeight / 2 + btn.clientHeight / 2;
    };
    centerInContainer(hourListRef.current, hourBtnRefs.current[hour] ?? null);
    centerInContainer(minuteListRef.current, minuteBtnRefs.current[snappedMin] ?? null);
  }, [open, hour, snappedMin]);

  return (
    <div className={cn("flex flex-col", className)}>
      <div className="grid grid-cols-2 border-b border-border/70 py-2 text-center text-[10px] font-medium text-muted-foreground">
        <span>时</span>
        <span>分</span>
      </div>
      <div className="grid h-[212px] grid-cols-2 grid-rows-[minmax(0,1fr)] divide-x divide-border/60 overflow-hidden">
        <div
          ref={hourListRef}
          className="min-h-0 space-y-0.5 overflow-y-auto overscroll-contain p-1 [scrollbar-width:thin]"
        >
          {HOURS.map((h) => {
            const active = h === hour;
            return (
              <button
                key={h}
                ref={(el) => {
                  hourBtnRefs.current[h] = el;
                }}
                type="button"
                onClick={() => onSelectHour(h)}
                className={cn(
                  "flex h-7 w-full items-center justify-center rounded-md text-[11px] tabular-nums transition-colors",
                  active
                    ? "bg-primary font-semibold text-primary-foreground"
                    : "text-popover-foreground hover:bg-accent",
                )}
              >
                {h}
              </button>
            );
          })}
        </div>
        <div
          ref={minuteListRef}
          className="min-h-0 space-y-0.5 overflow-y-auto overscroll-contain p-1 [scrollbar-width:thin]"
        >
          {minutes.map((m) => {
            const active = m === snappedMin;
            return (
              <button
                key={m}
                ref={(el) => {
                  minuteBtnRefs.current[m] = el;
                }}
                type="button"
                onClick={() => onSelectMinute(m)}
                className={cn(
                  "flex h-7 w-full items-center justify-center rounded-md text-[11px] tabular-nums transition-colors",
                  active
                    ? "bg-primary font-semibold text-primary-foreground"
                    : "text-popover-foreground hover:bg-accent",
                )}
              >
                {m}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}

export function DateTimePicker({
  date,
  hour,
  minute,
  onChange,
  step5 = false,
  minDate,
  placeholder = "选择日期",
  size = "md",
  disabled = false,
  className,
  "aria-label": ariaLabel = "选择日期和时间",
}: {
  date: string;
  hour: string;
  minute: string;
  onChange: (next: { date: string; hour: string; minute: string }) => void;
  step5?: boolean;
  minDate?: string;
  placeholder?: string;
  size?: "sm" | "md";
  disabled?: boolean;
  className?: string;
  "aria-label"?: string;
}) {
  const { open, setOpen, position, triggerRef, popoverRef } = usePopoverState({
    popoverWidth: 344,
    popoverHeight: 324,
  });

  const safeHour = HOURS.includes(hour.padStart(2, "0")) ? hour.padStart(2, "0") : "12";
  const snappedMin = snapMinute(minute, step5);

  const [viewYear, setViewYear] = React.useState(() => {
    const parsed = parseDateStr(date);
    return parsed ? parsed.year : new Date().getFullYear();
  });
  const [viewMonth, setViewMonth] = React.useState(() => {
    const parsed = parseDateStr(date);
    return parsed ? parsed.month : new Date().getMonth();
  });

  React.useLayoutEffect(() => {
    if (!open) return;
    const parsed = parseDateStr(date);
    const base = parsed ?? {
      year: new Date().getFullYear(),
      month: new Date().getMonth(),
      day: new Date().getDate(),
    };
    setViewYear(base.year);
    setViewMonth(base.month);
  }, [date, open]);

  const handleSelectToday = () => {
    const now = new Date();
    const todayStr = formatDateObj(now);
    setViewYear(now.getFullYear());
    setViewMonth(now.getMonth());
    onChange({ date: todayStr, hour: safeHour, minute: snappedMin });
  };

  const todayDisabled = Boolean(minDate && getTodayStr() < minDate);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={ariaLabel}
        onClick={() => {
          if (!disabled) setOpen((prev) => !prev);
        }}
        className={cn(
          "inline-flex w-full items-center justify-between gap-2 whitespace-nowrap rounded-lg border border-input bg-card text-foreground shadow-2xs transition-colors hover:border-foreground/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
          TRIGGER_SIZE_CLASSES[size],
          open && "border-ring/60 ring-2 ring-ring/20",
          className,
        )}
      >
        <div className="flex min-w-0 items-center gap-2">
          <Calendar className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <span className={cn("font-medium tabular-nums", !date && "font-normal text-placeholder")}>
            {date || placeholder}
          </span>
          <span className="h-3.5 w-px shrink-0 bg-border" />
          <span className="font-medium tabular-nums">
            {safeHour}:{snappedMin}
          </span>
        </div>
        <ChevronDown
          className={cn(
            "h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-150 ease-[var(--ease-apple)]",
            open && "rotate-180",
          )}
        />
      </button>

      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {open && position && (
              <motion.div
                ref={popoverRef}
                role="dialog"
                aria-label={ariaLabel}
                initial={popoverMotionProps(position.placement).initial}
                animate={popoverMotionProps(position.placement).animate}
                exit={popoverMotionProps(position.placement).exit}
                transition={popoverMotionProps(position.placement).transition}
                style={{
                  position: "fixed",
                  left: position.left,
                  top: position.top,
                  bottom: position.bottom,
                  width: 344,
                  transformOrigin: popoverMotionProps(position.placement).transformOrigin,
                }}
                className="z-[70] rounded-xl border border-border bg-popover text-popover-foreground shadow-xl ring-1 ring-black/5 dark:ring-white/10"
              >
                <div className="flex divide-x divide-border">
                  <CalendarPanel
                    selectedDate={date}
                    viewYear={viewYear}
                    viewMonth={viewMonth}
                    onViewChange={(y, m) => {
                      setViewYear(y);
                      setViewMonth(m);
                    }}
                    onSelectDate={(nextDate) =>
                      onChange({ date: nextDate, hour: safeHour, minute: snappedMin })
                    }
                    minDate={minDate}
                    className="w-[236px] shrink-0"
                  />
                  <TimeColumnsPanel
                    hour={safeHour}
                    minute={snappedMin}
                    step5={step5}
                    open={open}
                    onSelectHour={(nextHour) =>
                      onChange({
                        date: date || getTodayStr(),
                        hour: nextHour,
                        minute: snappedMin,
                      })
                    }
                    onSelectMinute={(nextMinute) =>
                      onChange({
                        date: date || getTodayStr(),
                        hour: safeHour,
                        minute: nextMinute,
                      })
                    }
                    className="w-[108px] shrink-0"
                  />
                </div>
                <div className="flex items-center justify-between gap-2 rounded-b-xl border-t border-border bg-surface-subtle/40 px-3 py-2">
                  <span className="truncate text-[11px] tabular-nums text-muted-foreground">
                    {formatSummaryDate(date)} {safeHour}:{snappedMin}
                  </span>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      disabled={todayDisabled}
                      onClick={handleSelectToday}
                      className="inline-flex h-6 items-center rounded-md px-2 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
                    >
                      今天
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setOpen(false);
                        triggerRef.current?.focus();
                      }}
                      className="inline-flex h-6 items-center rounded-md bg-primary px-2.5 text-[11px] font-medium text-primary-foreground transition-opacity hover:opacity-90"
                    >
                      确定
                    </button>
                  </div>
                </div>
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )}
    </>
  );
}

export function DatePicker({
  value,
  onChange,
  minDate,
  placeholder = "选择日期",
  size = "md",
  disabled = false,
  className,
  "aria-label": ariaLabel = "选择日期",
}: {
  value: string;
  onChange: (date: string) => void;
  minDate?: string;
  placeholder?: string;
  size?: "sm" | "md";
  disabled?: boolean;
  className?: string;
  "aria-label"?: string;
}) {
  const { open, setOpen, position, triggerRef, popoverRef } = usePopoverState({
    popoverWidth: 252,
    popoverHeight: 320,
  });

  const [viewYear, setViewYear] = React.useState(() => {
    const parsed = parseDateStr(value);
    return parsed ? parsed.year : new Date().getFullYear();
  });
  const [viewMonth, setViewMonth] = React.useState(() => {
    const parsed = parseDateStr(value);
    return parsed ? parsed.month : new Date().getMonth();
  });

  React.useLayoutEffect(() => {
    if (!open) return;
    const parsed = parseDateStr(value);
    const base = parsed ?? {
      year: new Date().getFullYear(),
      month: new Date().getMonth(),
      day: new Date().getDate(),
    };
    setViewYear(base.year);
    setViewMonth(base.month);
  }, [open, value]);

  const todayDisabled = Boolean(minDate && getTodayStr() < minDate);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={ariaLabel}
        onClick={() => {
          if (!disabled) setOpen((prev) => !prev);
        }}
        className={cn(
          "inline-flex w-full items-center justify-between gap-2 whitespace-nowrap rounded-lg border border-input bg-card text-foreground shadow-2xs transition-colors hover:border-foreground/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
          TRIGGER_SIZE_CLASSES[size],
          open && "border-ring/60 ring-2 ring-ring/20",
          className,
        )}
      >
        <div className="flex min-w-0 items-center gap-2">
          <Calendar className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <span className={cn("font-medium tabular-nums", !value && "font-normal text-placeholder")}>
            {value || placeholder}
          </span>
        </div>
        <ChevronDown
          className={cn(
            "h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-150 ease-[var(--ease-apple)]",
            open && "rotate-180",
          )}
        />
      </button>

      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {open && position && (
              <motion.div
                ref={popoverRef}
                role="dialog"
                aria-label={ariaLabel}
                initial={popoverMotionProps(position.placement).initial}
                animate={popoverMotionProps(position.placement).animate}
                exit={popoverMotionProps(position.placement).exit}
                transition={popoverMotionProps(position.placement).transition}
                style={{
                  position: "fixed",
                  left: position.left,
                  top: position.top,
                  bottom: position.bottom,
                  width: 252,
                  transformOrigin: popoverMotionProps(position.placement).transformOrigin,
                }}
                className="z-[70] rounded-xl border border-border bg-popover text-popover-foreground shadow-xl ring-1 ring-black/5 dark:ring-white/10"
              >
                <CalendarPanel
                  selectedDate={value}
                  viewYear={viewYear}
                  viewMonth={viewMonth}
                  onViewChange={(y, m) => {
                    setViewYear(y);
                    setViewMonth(m);
                  }}
                  onSelectDate={(nextDate) => {
                    onChange(nextDate);
                    setOpen(false);
                    triggerRef.current?.focus();
                  }}
                  minDate={minDate}
                />
                <div className="flex items-center justify-between gap-2 rounded-b-xl border-t border-border bg-surface-subtle/40 px-3 py-2">
                  <span className="truncate text-[11px] tabular-nums text-muted-foreground">
                    {formatSummaryDate(value)}
                  </span>
                  <button
                    type="button"
                    disabled={todayDisabled}
                    onClick={() => {
                      const todayStr = getTodayStr();
                      onChange(todayStr);
                      setOpen(false);
                      triggerRef.current?.focus();
                    }}
                    className="inline-flex h-6 items-center rounded-md px-2 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-40"
                  >
                    今天
                  </button>
                </div>
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )}
    </>
  );
}

export function TimePicker({
  value,
  onChange,
  step5 = false,
  size = "md",
  disabled = false,
  className,
  "aria-label": ariaLabel = "选择时间",
}: {
  value: string;
  onChange: (hm: string) => void;
  step5?: boolean;
  size?: "sm" | "md";
  disabled?: boolean;
  className?: string;
  "aria-label"?: string;
}) {
  const { open, setOpen, position, triggerRef, popoverRef } = usePopoverState({
    popoverWidth: 148,
    popoverHeight: 292,
  });

  const [rawH = "12", rawM = "00"] = (value || "12:00").split(":");
  const safeHour = HOURS.includes(rawH.padStart(2, "0")) ? rawH.padStart(2, "0") : "12";
  const snappedMin = snapMinute(rawM, step5);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={ariaLabel}
        onClick={() => {
          if (!disabled) setOpen((prev) => !prev);
        }}
        className={cn(
          "inline-flex w-full items-center justify-between gap-2 whitespace-nowrap rounded-lg border border-input bg-card text-foreground shadow-2xs transition-colors hover:border-foreground/25 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
          TRIGGER_SIZE_CLASSES[size],
          open && "border-ring/60 ring-2 ring-ring/20",
          className,
        )}
      >
        <div className="flex min-w-0 items-center gap-2">
          <Clock className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <span className="font-medium tabular-nums">
            {safeHour}:{snappedMin}
          </span>
        </div>
        <ChevronDown
          className={cn(
            "h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-150 ease-[var(--ease-apple)]",
            open && "rotate-180",
          )}
        />
      </button>

      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {open && position && (
              <motion.div
                ref={popoverRef}
                role="dialog"
                aria-label={ariaLabel}
                initial={popoverMotionProps(position.placement).initial}
                animate={popoverMotionProps(position.placement).animate}
                exit={popoverMotionProps(position.placement).exit}
                transition={popoverMotionProps(position.placement).transition}
                style={{
                  position: "fixed",
                  left: position.left,
                  top: position.top,
                  bottom: position.bottom,
                  width: 148,
                  transformOrigin: popoverMotionProps(position.placement).transformOrigin,
                }}
                className="z-[70] rounded-xl border border-border bg-popover text-popover-foreground shadow-xl ring-1 ring-black/5 dark:ring-white/10"
              >
                <TimeColumnsPanel
                  hour={safeHour}
                  minute={snappedMin}
                  step5={step5}
                  open={open}
                  onSelectHour={(nextHour) => onChange(`${nextHour}:${snappedMin}`)}
                  onSelectMinute={(nextMinute) => onChange(`${safeHour}:${nextMinute}`)}
                />
                <div className="flex items-center justify-between gap-2 rounded-b-xl border-t border-border bg-surface-subtle/40 px-2.5 py-2">
                  <span className="text-[11px] font-medium tabular-nums text-muted-foreground">
                    {safeHour}:{snappedMin}
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setOpen(false);
                      triggerRef.current?.focus();
                    }}
                    className="inline-flex h-6 items-center rounded-md bg-primary px-2.5 text-[11px] font-medium text-primary-foreground transition-opacity hover:opacity-90"
                  >
                    确定
                  </button>
                </div>
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )}
    </>
  );
}
