import * as React from "react";
import { createPortal } from "react-dom";
import { ExternalLink, Loader2 } from "lucide-react";
import { cn } from "@/lib/utils";

interface TooltipCoords {
  placement: "top" | "bottom";
  align: "center" | "end";
  left: number;
  top?: number;
  bottom?: number;
}

const GAP = 6;
const FLIP_TOP_THRESHOLD = 40;
const RIGHT_ALIGN_THRESHOLD = 80;

const BUTTON_CLASSES =
  "inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-transparent bg-transparent text-muted-foreground transition-[transform,background-color,color,border-color,opacity] duration-150 active:scale-[0.97] disabled:pointer-events-none disabled:opacity-50 group-hover:border-border group-hover:bg-card hover:border-foreground/30 hover:bg-card hover:text-foreground group-hover:hover:border-foreground/30 group-hover:hover:bg-card group-hover:hover:text-foreground focus-visible:outline-none focus-visible:border-foreground/30 focus-visible:bg-card focus-visible:text-foreground focus-visible:ring-2 focus-visible:ring-ring/60";

export interface OpenBackendButtonProps {
  loading?: boolean;
  disabled?: boolean;
  tooltip?: string;
  ariaLabel?: string;
  onClick?: (e: React.MouseEvent<HTMLButtonElement>) => void;
  href?: string;
  className?: string;
}

export function OpenBackendButton({
  loading = false,
  disabled = false,
  tooltip = "打开创作后台",
  ariaLabel,
  onClick,
  href,
  className,
}: OpenBackendButtonProps) {
  const [open, setOpen] = React.useState(false);
  const [coords, setCoords] = React.useState<TooltipCoords | null>(null);
  const triggerRef = React.useRef<HTMLElement | null>(null);
  const isDisabled = disabled || loading;

  const updatePosition = React.useCallback(() => {
    const el = triggerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const placement: "top" | "bottom" = rect.top < FLIP_TOP_THRESHOLD ? "bottom" : "top";
    const align: "center" | "end" =
      window.innerWidth - rect.right < RIGHT_ALIGN_THRESHOLD ? "end" : "center";
    const left = align === "end" ? rect.right : rect.left + rect.width / 2;

    setCoords({
      placement,
      align,
      left,
      top: placement === "bottom" ? rect.bottom + GAP : undefined,
      bottom: placement === "top" ? window.innerHeight - rect.top + GAP : undefined,
    });
  }, []);

  const hide = React.useCallback(() => {
    setOpen(false);
  }, []);

  const show = React.useCallback(() => {
    if (disabled) return;
    updatePosition();
    setOpen(true);
  }, [disabled, updatePosition]);

  React.useEffect(() => {
    if (disabled) {
      setOpen(false);
    }
  }, [disabled]);

  React.useEffect(() => {
    if (!open) return;
    const handleDismiss = () => setOpen(false);
    window.addEventListener("scroll", handleDismiss, true);
    window.addEventListener("resize", handleDismiss);
    return () => {
      window.removeEventListener("scroll", handleDismiss, true);
      window.removeEventListener("resize", handleDismiss);
    };
  }, [open]);

  const icon = loading ? (
    <Loader2 className="h-3.5 w-3.5 animate-spin" />
  ) : (
    <ExternalLink className="h-3.5 w-3.5" />
  );

  const label = ariaLabel ?? tooltip;
  const mergedClassName = cn(BUTTON_CLASSES, className);

  const tooltipNode =
    open && coords && typeof document !== "undefined"
      ? createPortal(
          <div
            role="tooltip"
            style={{
              left: coords.left,
              top: coords.top,
              bottom: coords.bottom,
              transform: coords.align === "end" ? "translateX(-100%)" : "translateX(-50%)",
            }}
            className="pointer-events-none fixed z-[120] whitespace-nowrap rounded-md bg-foreground px-2 py-1 text-[11px] font-medium leading-tight text-background shadow-md"
          >
            {tooltip}
          </div>,
          document.body,
        )
      : null;

  if (href && !onClick) {
    return (
      <>
        <a
          ref={(node) => {
            triggerRef.current = node;
          }}
          href={href}
          target="_blank"
          rel="noreferrer"
          aria-label={label}
          onMouseEnter={show}
          onMouseLeave={hide}
          onFocus={show}
          onBlur={hide}
          onClick={hide}
          className={mergedClassName}
        >
          {icon}
        </a>
        {tooltipNode}
      </>
    );
  }

  return (
    <>
      <button
        ref={(node) => {
          triggerRef.current = node;
        }}
        type="button"
        disabled={isDisabled}
        aria-label={label}
        onMouseEnter={show}
        onMouseLeave={hide}
        onFocus={show}
        onBlur={hide}
        onClick={(e) => {
          hide();
          onClick?.(e);
        }}
        className={mergedClassName}
      >
        {icon}
      </button>
      {tooltipNode}
    </>
  );
}
