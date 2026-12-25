import * as React from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { Check, ChevronDown } from "lucide-react";
import { MOTION_SPRINGS, popoverMotionProps } from "@/lib/motion";
import { cn } from "@/lib/utils";

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

const SIZE_CLASSES: Record<"xs" | "sm" | "md", string> = {
  xs: "h-7 px-2 text-[11px]",
  sm: "h-8 px-2.5 text-xs",
  md: "h-9 px-3 text-xs",
};

interface MenuPosition {
  placement: "bottom" | "top";
  left: number;
  minWidth: number;
  top?: number;
  bottom?: number;
  maxHeight: number;
}

export function Select({
  value,
  onChange,
  options,
  placeholder = "请选择",
  disabled = false,
  id,
  "aria-label": ariaLabel,
  size = "md",
  className,
  menuClassName,
}: {
  value: string;
  onChange: (value: string) => void;
  options: SelectOption[];
  placeholder?: string;
  disabled?: boolean;
  id?: string;
  "aria-label"?: string;
  size?: "xs" | "sm" | "md";
  className?: string;
  menuClassName?: string;
}) {
  const [open, setOpen] = React.useState(false);
  const [activeIndex, setActiveIndex] = React.useState(-1);
  const [position, setPosition] = React.useState<MenuPosition | null>(null);
  const triggerRef = React.useRef<HTMLButtonElement | null>(null);
  const menuRef = React.useRef<HTMLDivElement | null>(null);
  const optionRefs = React.useRef<Array<HTMLButtonElement | null>>([]);
  const listboxId = React.useId();

  const selectedIndex = React.useMemo(
    () => options.findIndex((opt) => opt.value === value),
    [options, value],
  );
  const selectedOption = selectedIndex >= 0 ? options[selectedIndex] : undefined;

  const updatePosition = React.useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const gap = 6;
    const margin = 8;
    const spaceBelow = window.innerHeight - rect.bottom - gap - margin;
    const spaceAbove = rect.top - gap - margin;
    const flip = spaceBelow < 220 && spaceAbove > spaceBelow;
    const placement: "bottom" | "top" = flip ? "top" : "bottom";
    const availHeight = Math.max(120, Math.min(240, flip ? spaceAbove : spaceBelow));
    const minWidth = Math.max(rect.width, 112);
    const maxLeft = Math.max(margin, window.innerWidth - minWidth - margin);
    const left = Math.min(Math.max(margin, rect.left), maxLeft);

    setPosition({
      placement,
      left,
      minWidth,
      top: placement === "bottom" ? rect.bottom + gap : undefined,
      bottom: placement === "top" ? window.innerHeight - rect.top + gap : undefined,
      maxHeight: availHeight,
    });
  }, []);

  const findNextEnabled = React.useCallback(
    (startIndex: number, step: 1 | -1): number => {
      if (options.length === 0) return -1;
      for (let i = 0; i < options.length; i += 1) {
        const idx = (startIndex + i * step + options.length) % options.length;
        if (!options[idx].disabled) return idx;
      }
      return -1;
    },
    [options],
  );

  React.useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
    const initial =
      selectedIndex >= 0 && !options[selectedIndex]?.disabled
        ? selectedIndex
        : findNextEnabled(0, 1);
    setActiveIndex(initial);
  }, [findNextEnabled, open, options, selectedIndex, updatePosition]);

  React.useEffect(() => {
    if (!open || activeIndex < 0) return;
    optionRefs.current[activeIndex]?.scrollIntoView({ block: "nearest" });
  }, [activeIndex, open]);

  React.useEffect(() => {
    if (!open) return;

    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) {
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
        return;
      }
      if (event.key === "Tab") {
        setOpen(false);
        return;
      }
      if (event.key === "ArrowDown") {
        event.preventDefault();
        event.stopPropagation();
        setActiveIndex((prev) => findNextEnabled(prev + 1, 1));
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        event.stopPropagation();
        setActiveIndex((prev) => findNextEnabled(prev <= 0 ? options.length - 1 : prev - 1, -1));
        return;
      }
      if (event.key === "Enter" || event.key === " ") {
        if (activeIndex >= 0 && options[activeIndex] && !options[activeIndex].disabled) {
          event.preventDefault();
          event.stopPropagation();
          onChange(options[activeIndex].value);
          setOpen(false);
          triggerRef.current?.focus();
        }
      }
    };

    const handleScrollOrResize = (event: Event) => {
      if (event.type === "scroll") {
        const target = event.target;
        if (target instanceof Node && menuRef.current?.contains(target)) {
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
  }, [activeIndex, findNextEnabled, onChange, open, options, updatePosition]);

  const handleSelect = (opt: SelectOption) => {
    if (opt.disabled) return;
    onChange(opt.value);
    setOpen(false);
    triggerRef.current?.focus();
  };

  return (
    <>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        role="combobox"
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-controls={open ? listboxId : undefined}
        aria-label={ariaLabel}
        disabled={disabled}
        onClick={() => {
          if (disabled) return;
          setOpen((prev) => !prev);
        }}
        onKeyDown={(e) => {
          if (disabled || open) return;
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            setOpen(true);
          }
        }}
        className={cn(
          "inline-flex items-center justify-between gap-2 rounded-md border border-input bg-background text-left text-foreground shadow-2xs transition-[border-color,box-shadow,transform] duration-150 ease-[var(--ease-apple)] hover:border-foreground/25 active:scale-[0.99] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50",
          SIZE_CLASSES[size],
          open && "border-ring/60 ring-2 ring-ring/20",
          className,
        )}
      >
        <span className={cn("truncate leading-normal", !selectedOption && "text-placeholder")}>
          {selectedOption?.label ?? placeholder}
        </span>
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
            {open && position && (() => {
              const pop = popoverMotionProps(position.placement);
              return (
                <motion.div
                  ref={menuRef}
                  id={listboxId}
                  role="listbox"
                  aria-label={ariaLabel}
                  initial={pop.initial}
                  animate={pop.animate}
                  exit={pop.exit}
                  transition={pop.transition}
                  style={{
                    position: "fixed",
                    left: position.left,
                    minWidth: position.minWidth,
                    top: position.top,
                    bottom: position.bottom,
                    maxHeight: position.maxHeight,
                    transformOrigin: pop.transformOrigin,
                  }}
                  className={cn(
                    "z-[70] overflow-y-auto rounded-lg border border-border bg-popover p-1 text-popover-foreground shadow-lg ring-1 ring-black/5 dark:ring-white/10",
                    menuClassName,
                  )}
                >
                  {options.length === 0 ? (
                    <div className="px-2.5 py-2 text-center text-xs text-muted-foreground">
                      暂无可选项
                    </div>
                  ) : (
                    options.map((opt, idx) => {
                      const isSelected = opt.value === value;
                      const isActive = idx === activeIndex;
                      return (
                        <button
                          key={opt.value}
                          ref={(el) => {
                            optionRefs.current[idx] = el;
                          }}
                          type="button"
                          role="option"
                          aria-selected={isSelected}
                          disabled={opt.disabled}
                          onMouseEnter={() => {
                            if (!opt.disabled) setActiveIndex(idx);
                          }}
                          onClick={() => handleSelect(opt)}
                          className={cn(
                            "flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left text-xs transition-colors",
                            isActive && !opt.disabled && "bg-accent text-accent-foreground",
                            isSelected ? "font-medium text-foreground" : "text-popover-foreground",
                            opt.disabled && "pointer-events-none opacity-45",
                          )}
                        >
                          <span className="truncate">{opt.label}</span>
                          {isSelected && (
                            <motion.span
                              initial={{ scale: 0.6, opacity: 0 }}
                              animate={{ scale: 1, opacity: 1 }}
                              transition={MOTION_SPRINGS.iconSwap}
                              className="inline-flex shrink-0"
                            >
                              <Check className="h-3.5 w-3.5 text-primary" />
                            </motion.span>
                          )}
                        </button>
                      );
                    })
                  )}
                </motion.div>
              );
            })()}
          </AnimatePresence>,
          document.body,
        )}
    </>
  );
}
