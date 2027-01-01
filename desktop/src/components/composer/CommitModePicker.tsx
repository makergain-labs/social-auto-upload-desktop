import { AlertTriangle } from "lucide-react";
import { saveShowPublishWindow, useShowPublishWindow } from "@/lib/publishWindow";
import { commitModeHints, type CommitMode } from "@/lib/commitMode";

/** 手动发布 / 自动发布。单篇和批量投稿共用。 */
export function CommitModePicker({
  value,
  onChange,
  scheduled = false,
  platforms = [],
  localPlatforms = [],
  disabled = false,
}: {
  value: CommitMode;
  onChange: (next: CommitMode) => void;
  scheduled?: boolean;
  platforms?: string[];
  localPlatforms?: string[];
  disabled?: boolean;
}) {
  const showWindow = useShowPublishWindow();
  const hints = commitModeHints(value, { scheduled, platforms, localPlatforms });
  return (
    <div className="space-y-1.5">
      <div className="text-xs font-medium">最后一步由谁点</div>
      <div className="grid grid-cols-2 gap-1 rounded-lg bg-muted p-1">
        {(
          [
            { value: "manual", label: "手动发布" },
            { value: "auto", label: "自动发布" },
          ] as const
        ).map((opt) => (
          <button
            key={opt.value}
            type="button"
            disabled={disabled}
            aria-pressed={value === opt.value}
            onClick={() => {
              if (value !== opt.value) onChange(opt.value);
            }}
            className={`rounded-md px-2 py-2 text-center text-xs transition-colors ${
              value === opt.value
                ? "bg-card font-semibold text-foreground shadow-2xs ring-1 ring-border"
                : "font-medium text-muted-foreground hover:text-foreground"
            }`}
          >
            {opt.label}
          </button>
        ))}
      </div>
      {hints.map((hint, i) =>
        value === "auto" ? (
          <p key={hint} className="flex items-start gap-1.5 text-xs text-amber-700 dark:text-amber-300">
            <AlertTriangle className={`mt-0.5 h-3.5 w-3.5 shrink-0 ${i > 0 ? "invisible" : ""}`} />
            <span>{hint}</span>
          </p>
        ) : (
          <p key={hint} className="text-xs text-muted-foreground">
            {hint}
          </p>
        ),
      )}
      {value === "auto" && showWindow !== null && (
        <p className="text-xs text-muted-foreground">
          {showWindow ? "发布时会显示窗口。" : "窗口会收到后面，要验证时才到前面。"}
          <button
            type="button"
            disabled={disabled}
            className="font-medium text-foreground underline underline-offset-2"
            onClick={() => void saveShowPublishWindow(!showWindow).catch(() => undefined)}
          >
            {showWindow ? "改成收到后面" : "改成显示窗口"}
          </button>
        </p>
      )}
    </div>
  );
}
