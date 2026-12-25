import * as React from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, motion } from "framer-motion";
import { Check, ChevronDown, Search, X } from "lucide-react";
import { popoverMotionProps } from "@/lib/motion";
import { cn } from "@/lib/utils";

export const BILIBILI_LEAF_CATEGORY_PRESETS: string[] = [
  "财经商业",
  "数码",
  "软件应用",
  "计算机技术",
  "科学科普",
  "职业职场",
  "人文历史",
  "社科·法律·心理",
  "校园学习",
  "日常",
  "搞笑",
  "出行",
  "家居房产",
  "娱乐杂谈",
  "影视杂谈",
  "AI影像",
  "单机游戏",
  "电子竞技",
  "美食记录",
  "汽车生活",
  "新能源车",
  "健身",
  "穿搭",
  "原创音乐",
];

interface PopoverPosition {
  placement: "bottom" | "top";
  left: number;
  width: number;
  top?: number;
  bottom?: number;
  maxHeight: number;
}

export function CategoryCombobox({
  id,
  value,
  onChange,
  options,
  placeholder = "请选择分区 / 分类",
  quickPickCount = 0,
  hint,
  className,
}: {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  options: string[];
  placeholder?: string;
  quickPickCount?: number;
  hint?: string;
  className?: string;
}) {
  const [open, setOpen] = React.useState(false);
  const [filterQuery, setFilterQuery] = React.useState("");
  const [position, setPosition] = React.useState<PopoverPosition | null>(null);
  const containerRef = React.useRef<HTMLDivElement | null>(null);
  const triggerRef = React.useRef<HTMLButtonElement | null>(null);
  const allButtonRef = React.useRef<HTMLButtonElement | null>(null);
  const popoverRef = React.useRef<HTMLDivElement | null>(null);
  const listboxId = React.useId();

  const uniqueOptions = React.useMemo(
    () => Array.from(new Set(options.map((o) => o.trim()).filter(Boolean))),
    [options],
  );

  const trimmedValue = value.trim();
  const normalizedQuery = filterQuery.trim().toLowerCase();
  const filteredOptions = React.useMemo(() => {
    if (!normalizedQuery) return uniqueOptions;
    return uniqueOptions.filter((opt) => opt.toLowerCase().includes(normalizedQuery));
  }, [normalizedQuery, uniqueOptions]);

  const showSearch = uniqueOptions.length > 8;

  const updatePosition = React.useCallback(() => {
    const el = containerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const gap = 6;
    const margin = 8;
    const spaceBelow = window.innerHeight - rect.bottom - gap - margin;
    const spaceAbove = rect.top - gap - margin;
    const flip = spaceBelow < 220 && spaceAbove > spaceBelow;
    const placement: "bottom" | "top" = flip ? "top" : "bottom";
    const avail = Math.max(140, Math.min(280, flip ? spaceAbove : spaceBelow));
    const width = Math.min(Math.max(rect.width, 280), window.innerWidth - margin * 2);
    const maxLeft = Math.max(margin, window.innerWidth - width - margin);
    const left = Math.min(Math.max(margin, rect.left), maxLeft);
    setPosition({
      placement,
      left,
      width,
      top: placement === "bottom" ? rect.bottom + gap : undefined,
      bottom: placement === "top" ? window.innerHeight - rect.top + gap : undefined,
      maxHeight: avail,
    });
  }, []);

  React.useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
  }, [open, updatePosition, filteredOptions.length, trimmedValue]);

  React.useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (
        containerRef.current?.contains(target) ||
        popoverRef.current?.contains(target) ||
        allButtonRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
      setFilterQuery("");
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        setFilterQuery("");
        triggerRef.current?.focus();
        return;
      }
      if (event.key === "Tab") {
        setOpen(false);
        setFilterQuery("");
      }
    };
    const handleScrollOrResize = (event: Event) => {
      if (event.type === "scroll") {
        const target = event.target;
        if (target instanceof Node && popoverRef.current?.contains(target)) {
          return;
        }
        const el = containerRef.current;
        if (!el) return;
        const rect = el.getBoundingClientRect();
        if (rect.bottom < 0 || rect.top > window.innerHeight) {
          setOpen(false);
          setFilterQuery("");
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

  const handleSelect = (nextValue: string) => {
    onChange(nextValue);
    setOpen(false);
    setFilterQuery("");
    triggerRef.current?.focus();
  };

  const quickItems = quickPickCount > 0 ? uniqueOptions.slice(0, quickPickCount) : [];
  const gridMaxHeight = position
    ? Math.max(100, Math.min(220, position.maxHeight - (showSearch ? 40 : 0) - (hint ? 32 : 0) - 16))
    : 220;

  return (
    <div className={cn("space-y-1.5", className)}>
      <div
        ref={containerRef}
        className={cn(
          "relative flex h-9 w-full items-center rounded-lg border border-input bg-card text-foreground shadow-2xs transition-colors hover:border-foreground/25 focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/20",
          open && "border-ring ring-2 ring-ring/20",
        )}
      >
        <button
          ref={triggerRef}
          id={id}
          type="button"
          role="combobox"
          aria-expanded={open}
          aria-haspopup="listbox"
          aria-controls={open ? listboxId : undefined}
          onClick={() => {
            setFilterQuery("");
            setOpen((prev) => !prev);
          }}
          onKeyDown={(e) => {
            if (!open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
              e.preventDefault();
              setFilterQuery("");
              setOpen(true);
            }
          }}
          className="flex h-full min-w-0 flex-1 cursor-pointer select-none items-center px-3 text-left text-xs focus:outline-none"
        >
          <span className={cn("truncate", !trimmedValue && "text-placeholder")}>
            {trimmedValue || placeholder}
          </span>
        </button>
        {trimmedValue && (
          <button
            type="button"
            tabIndex={-1}
            aria-label="清空分区"
            onClick={() => {
              onChange("");
              setFilterQuery("");
              setOpen(false);
              triggerRef.current?.focus();
            }}
            className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        )}
        <button
          type="button"
          tabIndex={-1}
          aria-label={open ? "收起分区列表" : "展开分区列表"}
          onClick={() => {
            setFilterQuery("");
            setOpen((prev) => !prev);
          }}
          className="mr-1 flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
        >
          <ChevronDown
            className={cn("h-3.5 w-3.5 transition-transform duration-150", open && "rotate-180")}
          />
        </button>
      </div>

      {quickItems.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {quickItems.map((item) => {
            const active = trimmedValue === item;
            return (
              <button
                key={item}
                type="button"
                onClick={() => {
                  onChange(item);
                  setOpen(false);
                  setFilterQuery("");
                }}
                className={cn(
                  "rounded-md border px-2 py-0.5 text-[11px] leading-4 transition-colors",
                  active
                    ? "border-primary/40 bg-primary/10 font-medium text-primary"
                    : "border-border bg-card text-muted-foreground hover:border-foreground/25 hover:text-foreground",
                )}
              >
                {item}
              </button>
            );
          })}
          {uniqueOptions.length > quickItems.length && (
            <button
              ref={allButtonRef}
              type="button"
              onClick={() => {
                setFilterQuery("");
                setOpen((prev) => !prev);
              }}
              className="rounded-md border border-dashed border-border px-2 py-0.5 text-[11px] leading-4 text-muted-foreground transition-colors hover:border-foreground/30 hover:text-foreground"
            >
              全部 ({uniqueOptions.length})
            </button>
          )}
        </div>
      )}

      {typeof document !== "undefined" &&
        createPortal(
          <AnimatePresence>
            {open && position && (
              <motion.div
                ref={popoverRef}
                id={listboxId}
                role="listbox"
                initial={popoverMotionProps(position.placement).initial}
                animate={popoverMotionProps(position.placement).animate}
                exit={popoverMotionProps(position.placement).exit}
                transition={popoverMotionProps(position.placement).transition}
                style={{
                  position: "fixed",
                  left: position.left,
                  width: position.width,
                  top: position.top,
                  bottom: position.bottom,
                  zIndex: 120,
                  transformOrigin: popoverMotionProps(position.placement).transformOrigin,
                }}
                className="rounded-xl border border-border bg-popover p-2 text-popover-foreground shadow-lg ring-1 ring-black/5 dark:ring-white/10"
              >
                {showSearch && (
                  <div className="mb-1.5 flex h-8 items-center gap-1.5 rounded-lg border border-input bg-background px-2 focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/20">
                    <Search className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                    <input
                      type="text"
                      autoComplete="off"
                      value={filterQuery}
                      onChange={(e) => setFilterQuery(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && filteredOptions.length === 1) {
                          e.preventDefault();
                          handleSelect(filteredOptions[0]);
                        }
                      }}
                      placeholder="搜索分区..."
                      className="h-full min-w-0 flex-1 bg-transparent text-xs text-foreground placeholder:text-placeholder focus:outline-none"
                    />
                    {filterQuery && (
                      <button
                        type="button"
                        aria-label="清空搜索"
                        onClick={() => setFilterQuery("")}
                        className="flex h-5 w-5 shrink-0 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                )}

                {filteredOptions.length > 0 ? (
                  <div
                    style={{ maxHeight: gridMaxHeight }}
                    className="grid grid-cols-2 gap-1 overflow-y-auto pr-0.5 sm:grid-cols-3"
                  >
                    {filteredOptions.map((opt) => {
                      const active = trimmedValue === opt;
                      return (
                        <button
                          key={opt}
                          type="button"
                          role="option"
                          aria-selected={active}
                          onClick={() => handleSelect(opt)}
                          className={cn(
                            "flex items-center justify-between gap-1.5 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors",
                            active
                              ? "bg-primary/10 font-medium text-primary"
                              : "text-foreground hover:bg-accent hover:text-accent-foreground",
                          )}
                        >
                          <span className="truncate">{opt}</span>
                          {active && <Check className="h-3.5 w-3.5 shrink-0" />}
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <div className="px-2 py-3 text-center text-[11px] text-muted-foreground">
                    未找到匹配分区
                  </div>
                )}

                {hint && (
                  <div className="mt-1.5 border-t border-border/60 px-1 pt-1.5 text-[11px] text-muted-foreground">
                    {hint}
                  </div>
                )}
              </motion.div>
            )}
          </AnimatePresence>,
          document.body,
        )}
    </div>
  );
}
