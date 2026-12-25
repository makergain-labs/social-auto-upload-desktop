import { Check, ChevronDown, Copy, FileText } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { formatLogDetail, formatLogMessage } from "@/lib/logFormat";
import type { Account, SystemLogEntry } from "@/lib/api";

interface AccountLogsDialogProps {
  account: Account | null;
  onClose: () => void;
  logs: SystemLogEntry[];
  loading: boolean;
  copied: boolean;
  onCopyStateChange: (copied: boolean) => void;
  expandedIds: number[];
  onToggleExpand: (id: number) => void;
  onOpenSystemLogs?: (accountId?: string) => void;
}

export function AccountLogsDialog({
  account,
  onClose,
  logs,
  loading,
  copied,
  onCopyStateChange,
  expandedIds,
  onToggleExpand,
  onOpenSystemLogs,
}: AccountLogsDialogProps) {
  return (
    <Dialog
      open={account !== null}
      onClose={onClose}
      title={account ? `登录与检测日志 · ${account.display_name}` : "登录与检测日志"}
      description="显示该账号最近 7 天内的登录、检测及异常记录，过期自动清理。"
      maxWidthClass="max-w-2xl"
    >
      <div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11px] text-muted-foreground">共 {logs.length} 条记录</span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={logs.length === 0}
              onClick={async () => {
                const text = logs
                  .map((entry) => {
                    const ts = new Date(entry.ts).toLocaleString("zh-CN", {
                      timeZone: "Asia/Shanghai",
                      hour12: false,
                    });
                    const msg = formatLogMessage(entry.message);
                    const detail = formatLogDetail(entry.detail);
                    const head = `[${ts}] [${entry.level.toUpperCase()}] [${entry.category}]${entry.error_code ? ` [${entry.error_code}]` : ""} ${msg}`;
                    return detail ? `${head}\n${detail}` : head;
                  })
                  .join("\n---\n");
                await navigator.clipboard.writeText(text);
                onCopyStateChange(true);
                setTimeout(() => onCopyStateChange(false), 1600);
              }}
            >
              {copied ? (
                <Check className="h-3.5 w-3.5 text-emerald-600" />
              ) : (
                <Copy className="h-3.5 w-3.5" />
              )}
              {copied ? "已复制" : "复制日志"}
            </Button>
            {onOpenSystemLogs && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  const targetId = account?.id;
                  onClose();
                  onOpenSystemLogs(targetId);
                }}
              >
                <FileText className="h-3.5 w-3.5" />
                前往运行日志
              </Button>
            )}
          </div>
        </div>
        <div className="max-h-[420px] space-y-2 overflow-y-auto pr-1 text-xs">
          {loading ? (
            <div className="py-8 text-center text-muted-foreground">正在加载日志...</div>
          ) : logs.length === 0 ? (
            <div className="py-8 text-center text-muted-foreground">暂无该账号的登录或检测日志</div>
          ) : (
            logs.map((entry) => {
              const isExpanded = expandedIds.includes(entry.id);
              const levelVariant =
                entry.level === "error"
                  ? "danger"
                  : entry.level === "warning"
                    ? "warning"
                    : "info";
              return (
                <div
                  key={entry.id}
                  className="rounded-lg border border-border bg-surface-subtle/50 px-3 py-2"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={levelVariant}>{entry.level.toUpperCase()}</Badge>
                      <Badge variant="outline">{entry.category}</Badge>
                      {entry.error_code && (
                        <Badge variant="secondary" className="font-mono text-[10px]">
                          {entry.error_code}
                        </Badge>
                      )}
                    </div>
                    <span className="text-[11px] text-muted-foreground tabular-nums">
                      {new Date(entry.ts).toLocaleString("zh-CN", {
                        timeZone: "Asia/Shanghai",
                        hour12: false,
                      })}
                    </span>
                  </div>
                  <div className="mt-1.5 whitespace-pre-wrap break-words text-foreground">
                    {formatLogMessage(entry.message)}
                  </div>
                  {entry.detail && (
                    <div className="mt-1.5">
                      <button
                        type="button"
                        onClick={() => onToggleExpand(entry.id)}
                        className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground"
                      >
                        <ChevronDown
                          className={`h-3 w-3 transition-transform ${isExpanded ? "rotate-180" : ""}`}
                        />
                        {isExpanded ? "收起详情" : "展开详情"}
                      </button>
                      {isExpanded && (
                        <pre className="mt-1 max-h-52 overflow-auto whitespace-pre-wrap break-words rounded border border-border bg-background p-2 font-mono text-[10px] text-muted-foreground">
                          {formatLogDetail(entry.detail)}
                        </pre>
                      )}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      </div>
    </Dialog>
  );
}
