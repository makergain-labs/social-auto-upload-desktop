import * as React from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { Info } from "lucide-react";
import { popoverMotionProps } from "@/lib/motion";
import { cn } from "@/lib/utils";

interface TooltipPosition {
  placement: "top" | "bottom";
  left: number;
  top?: number;
  bottom?: number;
}

const GAP = 8;
const MARGIN = 12;
const CLOSE_DELAY_MS = 120;
const FALLBACK_WIDTH = 288;
const FALLBACK_HEIGHT = 160;

export function InfoTooltip({
  label,
  title,
  children,
  side = "bottom",
  align = "center",
  widthClassName = "w-72",
  className,
  iconClassName,
  contentClassName,
}: {
  label: string;
  title?: string;
  children: React.ReactNode;
  side?: "top" | "bottom";
  align?: "center" | "start" | "end";
  widthClassName?: string;
  className?: string;
  iconClassName?: string;
  contentClassName?: string;
}) {
  const [open, setOpen] = React.useState(false);
  const [position, setPosition] = React.useState<TooltipPosition | null>(null);
  const triggerRef = React.useRef<HTMLButtonElement | null>(null);
  const tooltipRef = React.useRef<HTMLDivElement | null>(null);
  const closeTimerRef = React.useRef<number | null>(null);
  const tooltipId = React.useId();

  const clearCloseTimer = React.useCallback(() => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  }, []);

  const show = React.useCallback(() => {
    clearCloseTimer();
    setOpen(true);
  }, [clearCloseTimer]);

  const close = React.useCallback(() => {
    clearCloseTimer();
    setOpen(false);
  }, [clearCloseTimer]);

  const scheduleClose = React.useCallback(() => {
    clearCloseTimer();
    closeTimerRef.current = window.setTimeout(() => {
      setOpen(false);
      closeTimerRef.current = null;
    }, CLOSE_DELAY_MS);
  }, [clearCloseTimer]);

  React.useEffect(() => {
    return () => {
      clearCloseTimer();
    };
  }, [clearCloseTimer]);

  const updatePosition = React.useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;

    const rect = trigger.getBoundingClientRect();
    const tooltipRect = tooltipRef.current?.getBoundingClientRect();
    const panelWidth = tooltipRect?.width || FALLBACK_WIDTH;
    const panelHeight = tooltipRect?.height || FALLBACK_HEIGHT;

    const spaceBelow = window.innerHeight - rect.bottom - GAP - MARGIN;
    const spaceAbove = rect.top - GAP - MARGIN;

    let placement: "top" | "bottom" = side;
    if (side === "bottom" && spaceBelow < panelHeight && spaceAbove > spaceBelow) {
      placement = "top";
    } else if (side === "top" && spaceAbove < panelHeight && spaceBelow > spaceAbove) {
      placement = "bottom";
    }

    let rawLeft: number;
    if (align === "start") {
      rawLeft = rect.left;
    } else if (align === "end") {
      rawLeft = rect.right - panelWidth;
    } else {
      rawLeft = rect.left + rect.width / 2 - panelWidth / 2;
    }

    const maxLeft = Math.max(MARGIN, window.innerWidth - panelWidth - MARGIN);
    const left = Math.min(Math.max(MARGIN, rawLeft), maxLeft);

    const next: TooltipPosition = {
      placement,
      left,
      top: placement === "bottom" ? rect.bottom + GAP : undefined,
      bottom: placement === "top" ? window.innerHeight - rect.top + GAP : undefined,
    };

    setPosition((prev) => {
      if (
        prev &&
        prev.placement === next.placement &&
        Math.abs(prev.left - next.left) < 0.5 &&
        prev.top === next.top &&
        prev.bottom === next.bottom
      ) {
        return prev;
      }
      return next;
    });
  }, [align, side]);

  React.useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
  }, [open, updatePosition]);

  // Re-measure after the portal element mounts so actual height/width are used for clamping/flipping.
  const hasPosition = position !== null;
  React.useLayoutEffect(() => {
    if (!open || !hasPosition) return;
    updatePosition();
  }, [open, hasPosition, updatePosition, children]);

  React.useEffect(() => {
    if (!open) return;

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        clearCloseTimer();
        setOpen(false);
      }
    };

    const handleScrollOrResize = (event: Event) => {
      if (event.type === "scroll") {
        const trigger = triggerRef.current;
        if (!trigger) return;
        const rect = trigger.getBoundingClientRect();
        if (rect.bottom < 0 || rect.top > window.innerHeight) {
          clearCloseTimer();
          setOpen(false);
          return;
        }
      }
      updatePosition();
    };

    window.addEventListener("keydown", handleKeyDown);
    window.addEventListener("resize", handleScrollOrResize);
    window.addEventListener("scroll", handleScrollOrResize, true);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("resize", handleScrollOrResize);
      window.removeEventListener("scroll", handleScrollOrResize, true);
    };
  }, [open, clearCloseTimer, updatePosition]);

  const handleBlur = (event: React.FocusEvent<HTMLElement>) => {
    const nextTarget = event.relatedTarget as Node | null;
    if (
      nextTarget &&
      (triggerRef.current?.contains(nextTarget) || tooltipRef.current?.contains(nextTarget))
    ) {
      return;
    }
    scheduleClose();
  };

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        aria-label={label}
        aria-describedby={open ? tooltipId : undefined}
        title=""
        onMouseEnter={show}
        onMouseLeave={scheduleClose}
        onFocus={show}
        onBlur={handleBlur}
        onClick={(e) => {
          e.stopPropagation();
          e.preventDefault();
          if (open) close();
          else show();
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.stopPropagation();
            e.preventDefault();
            if (open) close();
            else show();
          }
        }}
        className={cn(
          "inline-flex h-4 w-4 cursor-help items-center justify-center rounded-full text-muted-foreground/80 transition-colors hover:bg-foreground/10 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          className,
        )}
      >
        <Info className={cn("h-3.5 w-3.5", iconClassName)} />
      </button>

      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {open && position && (() => {
              const pop = popoverMotionProps(position.placement);
              return (
                <motion.div
                  ref={tooltipRef}
                  id={tooltipId}
                  role="tooltip"
                  initial={pop.initial}
                  animate={pop.animate}
                  exit={pop.exit}
                  transition={pop.transition}
                  onMouseEnter={show}
                  onMouseLeave={scheduleClose}
                  onClick={(e) => e.stopPropagation()}
                  onKeyDown={(e) => e.stopPropagation()}
                  style={{
                    position: "fixed",
                    left: position.left,
                    top: position.top,
                    bottom: position.bottom,
                    transformOrigin: pop.transformOrigin,
                  }}
                  className={cn(
                    "z-[70] rounded-xl border border-border bg-popover p-3.5 text-left text-xs leading-relaxed text-popover-foreground shadow-lg ring-1 ring-black/5 dark:ring-white/10",
                    widthClassName,
                    contentClassName,
                  )}
                >
                  {title && <div className="mb-1.5 font-semibold text-foreground">{title}</div>}
                  {children}
                </motion.div>
              );
            })()}
          </AnimatePresence>,
          document.body,
        )}
    </>
  );
}
