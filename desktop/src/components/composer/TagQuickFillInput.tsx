import { useMemo, type ClipboardEvent } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, ChevronLeft, ChevronRight, Scissors, X } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { MOTION_TRANSITIONS } from "@/lib/motion";
import {
  parseTagsInput,
  type TagOverflowPolicy,
} from "@/components/composer/draftStorage";

export function TagQuickFillInput({
  id = "composer-tags",
  value,
  onChange,
  tagOverflowPolicy,
  onTagOverflowPolicyChange,
  tagMaxCount,
  errors,
  placeholder = "例如：AI, 效率工具、创作者（支持粘贴多行）",
}: {
  id?: string;
  value: string;
  onChange: (nextRaw: string) => void;
  tagOverflowPolicy: TagOverflowPolicy;
  onTagOverflowPolicyChange: (next: TagOverflowPolicy) => void;
  tagMaxCount: number | null;
  errors: string[];
  placeholder?: string;
}) {
  const parsedTags = useMemo(() => parseTagsInput(value), [value]);

  const rawPartCount = useMemo(() => {
    return (value || "")
      .split(/[,，、;；\n\r]+/)
      .map((p) => p.trim().replace(/^#+/, "").trim())
      .filter(Boolean).length;
  }, [value]);
  const duplicateCount = Math.max(0, rawPartCount - parsedTags.length);

  const spaceSplitCandidates = useMemo(() => {
    const trimmed = (value || "").trim();
    if (!trimmed) return null;
    if (/[,，、;；\n\r]/.test(trimmed)) return null;
    if (!/\s+/.test(trimmed)) return null;
    const split = parseTagsInput(trimmed, { splitSpaces: true });
    return split.length > 1 ? split : null;
  }, [value]);

  const handlePaste = (e: ClipboardEvent<HTMLInputElement>) => {
    const text = e.clipboardData.getData("text/plain");
    if (!text || !/[\r\n]/.test(text)) return;
    e.preventDefault();
    const pastedTags = parseTagsInput(text);
    if (pastedTags.length === 0) return;
    const merged = parseTagsInput([value, ...pastedTags].filter(Boolean).join(", "));
    onChange(merged.join(", "));
  };

  const handleRemoveTag = (index: number) => {
    const next = parsedTags.filter((_, idx) => idx !== index);
    onChange(next.join(", "));
  };

  const handleMoveTag = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= parsedTags.length) return;
    const next = [...parsedTags];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    onChange(next.join(", "));
  };

  const isAutoFit = tagOverflowPolicy === "auto_fit";

  return (
    <div>
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
        <label htmlFor={id} className="block text-xs font-medium">
          通用标签（支持中英文逗号、顿号、分号或换行粘贴）
        </label>
        <div className="flex flex-wrap items-center gap-2.5">
          {tagMaxCount != null && parsedTags.length > 0 && (
            <span
              className={`text-[11px] tabular-nums ${
                errors.length > 0
                  ? "font-medium text-rose-600 dark:text-rose-400"
                  : isAutoFit && parsedTags.length > tagMaxCount
                    ? "text-amber-600 dark:text-amber-400"
                    : "text-muted-foreground"
              }`}
            >
              {parsedTags.length} / {tagMaxCount} 个
            </span>
          )}
          <label
            className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-muted-foreground hover:text-foreground"
            title="开启后，超出平台上限时自动按标签先后顺序保留前 N 个，并在预览与确认弹窗中明示跳过的标签"
          >
            <input
              type="checkbox"
              checked={isAutoFit}
              onChange={(e) =>
                onTagOverflowPolicyChange(e.target.checked ? "auto_fit" : "strict")
              }
              className="h-3.5 w-3.5 rounded border-border accent-foreground"
            />
            <span>超上限自动取前 N 个</span>
          </label>
        </div>
      </div>

      <Input
        id={id}
        value={value}
        aria-invalid={errors.length > 0 || undefined}
        onChange={(e) => onChange(e.target.value)}
        onPaste={handlePaste}
        placeholder={placeholder}
        className={
          errors.length > 0
            ? "border-rose-500 focus-visible:border-rose-500 focus-visible:ring-rose-500/25"
            : undefined
        }
      />

      {(spaceSplitCandidates || duplicateCount > 0) && (
        <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
          {spaceSplitCandidates && (
            <button
              type="button"
              onClick={() => onChange(spaceSplitCandidates.join(", "))}
              className="inline-flex items-center gap-1 rounded border border-border bg-background px-2 py-0.5 text-[11px] font-medium text-foreground hover:bg-muted"
            >
              <Scissors className="h-3 w-3" />
              按空格拆分为 {spaceSplitCandidates.length} 个标签
            </button>
          )}
          {duplicateCount > 0 && (
            <span>已自动跳过 {duplicateCount} 个重复标签</span>
          )}
        </div>
      )}

      {parsedTags.length > 0 && (
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          <AnimatePresence initial={false}>
            {parsedTags.map((t, idx) => (
              <motion.div
                key={t}
                layout="position"
                initial={{ opacity: 0, scale: 0.9 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: 0.88, transition: MOTION_TRANSITIONS.exit }}
                transition={MOTION_TRANSITIONS.chip}
                className="inline-flex"
              >
                <Badge
                  variant="secondary"
                  className="group inline-flex items-center gap-1 pr-1 font-normal"
                >
                  <span>#{t}</span>
                  {parsedTags.length > 1 && (
                    <>
                      <button
                        type="button"
                        disabled={idx === 0}
                        onClick={() => handleMoveTag(idx, -1)}
                        aria-label={`将标签 ${t} 左移`}
                        className="rounded p-0.5 text-muted-foreground opacity-60 hover:bg-background hover:text-foreground hover:opacity-100 disabled:pointer-events-none disabled:opacity-20"
                      >
                        <ChevronLeft className="h-2.5 w-2.5" />
                      </button>
                      <button
                        type="button"
                        disabled={idx === parsedTags.length - 1}
                        onClick={() => handleMoveTag(idx, 1)}
                        aria-label={`将标签 ${t} 右移`}
                        className="rounded p-0.5 text-muted-foreground opacity-60 hover:bg-background hover:text-foreground hover:opacity-100 disabled:pointer-events-none disabled:opacity-20"
                      >
                        <ChevronRight className="h-2.5 w-2.5" />
                      </button>
                    </>
                  )}
                  <button
                    type="button"
                    onClick={() => handleRemoveTag(idx)}
                    aria-label={`移除标签 ${t}`}
                    className="rounded p-0.5 text-muted-foreground opacity-70 hover:bg-background hover:text-rose-600 hover:opacity-100"
                  >
                    <X className="h-2.5 w-2.5" />
                  </button>
                </Badge>
              </motion.div>
            ))}
          </AnimatePresence>
        </div>
      )}

      {isAutoFit && tagMaxCount != null && parsedTags.length > tagMaxCount && (
        <p className="mt-1.5 text-[11px] text-amber-600 dark:text-amber-400">
          已启用自适应：排在前面的标签优先保留，各平台超出上限部分将在提交确认中明示跳过。
        </p>
      )}

      {errors.length > 0 && (
        <div className="mt-1.5 space-y-1">
          {errors.map((err, i) => (
            <div
              key={i}
              className="flex items-start gap-1.5 text-[11px] text-rose-600 dark:text-rose-400"
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{err}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
