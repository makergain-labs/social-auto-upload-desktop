import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Check,
  ChevronDown,
  Copy,
  Download,
  FileText,
  FolderOpen,
  Loader2,
  RefreshCw,
  Search,
  ShieldCheck,
  X,
} from "lucide-react";
import { PlatformIcon } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { formatLogDetail, formatLogMessage } from "@/lib/logFormat";
import {
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type StorageSummary,
  type SystemLogEntry,
} from "@/lib/api";

const SYSTEM_LOG_CATEGORY_LABELS: Record<string, string> = {
  account_login: "账号登录",
  account_check: "账号检测",
  publish: "投稿异常",
  job_action: "任务操作",
  scheduler: "调度异常",
  api: "接口异常",
  updater: "自动更新",
  frontend: "前端异常",
  system: "系统运行",
};

function systemLevelBadgeVariant(level: string): "danger" | "warning" | "info" | "secondary" {
  const norm = level.toLowerCase();
  if (norm === "error") return "danger";
  if (norm === "warning") return "warning";
  if (norm === "info") return "info";
  return "secondary";
}

function formatBeijingTime(iso: string | null | undefined): string {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      hour12: false,
    });
  } catch {
    return iso;
  }
}

export function SystemLogsSection({
  accounts,
  storage,
  initialAccountId,
  onClearInitialAccount,
  onNotice,
  onExported,
}: {
  accounts: Account[];
  storage: StorageSummary | null;
  initialAccountId?: string | null;
  onClearInitialAccount?: () => void;
  onNotice: (msg: string) => void;
  onExported: (filename: string, revealed: boolean) => void;
}) {
  const [sysLogs, setSysLogs] = useState<SystemLogEntry[]>([]);
  const [sysLoading, setSysLoading] = useState(false);
  const [sysCategory, setSysCategory] = useState("all");
  const [sysLevel, setSysLevel] = useState("all");
  const [sysSearch, setSysSearch] = useState("");
  const [accountIdFilter, setAccountIdFilter] = useState<string | null>(initialAccountId ?? null);
  const [sysCopied, setSysCopied] = useState(false);
  const [expandedSysIds, setExpandedSysIds] = useState<number[]>([]);
  const [exporting, setExporting] = useState(false);

  const accountNameMap = useMemo(() => {
    const m: Record<string, string> = {};
    accounts.forEach((a) => {
      m[a.id] = a.display_name;
    });
    return m;
  }, [accounts]);

  useEffect(() => {
    if (initialAccountId) {
      setAccountIdFilter(initialAccountId);
      onClearInitialAccount?.();
    }
  }, [initialAccountId, onClearInitialAccount]);

  const loadSystemLogs = useCallback(async () => {
    setSysLoading(true);
    try {
      const items = await sauApi.listSystemLogs({
        category: sysCategory,
        level: sysLevel,
        q: sysSearch,
        account_id: accountIdFilter ?? undefined,
        limit: 200,
      });
      setSysLogs(items);
    } catch (err) {
      onNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setSysLoading(false);
    }
  }, [accountIdFilter, onNotice, sysCategory, sysLevel, sysSearch]);

  useEffect(() => {
    let active = true;
    setSysLoading(true);
    void sauApi
      .listSystemLogs({
        category: sysCategory,
        level: sysLevel,
        q: sysSearch,
        account_id: accountIdFilter ?? undefined,
        limit: 200,
      })
      .then((items) => {
        if (active) setSysLogs(items);
      })
      .catch((err) => {
        if (active) onNotice(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (active) setSysLoading(false);
      });
    return () => {
      active = false;
    };
  }, [accountIdFilter, onNotice, sysCategory, sysLevel, sysSearch]);

  const handleOpenLogsDir = async () => {
    try {
      await sauApi.openStorageDir("logs");
    } catch {
      onNotice("无法打开日志目录，请稍后重试。");
    }
  };

  const handleExportLogs = async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const { filename, revealed } = await sauApi.exportLogsToDownloads();
      onExported(filename, revealed);
    } catch (err) {
      onNotice(err instanceof Error ? err.message : "导出脱敏日志包失败，请稍后重试。");
    } finally {
      setExporting(false);
    }
  };

  const handleCopySystemLogs = async () => {
    const text = sysLogs
      .map((entry) => {
        const msg = formatLogMessage(entry.message);
        const detail = formatLogDetail(entry.detail);
        const head = `[${formatBeijingTime(entry.ts)}] [${entry.level.toUpperCase()}] [${entry.category}${entry.action ? `/${entry.action}` : ""}]${entry.platform ? ` [${entry.platform}]` : ""}${entry.error_code ? ` [${entry.error_code}]` : ""} ${msg}`;
        return detail ? `${head}\n${detail}` : head;
      })
      .join("\n---\n");
    await navigator.clipboard.writeText(text || "暂无运行日志");
    setSysCopied(true);
    setTimeout(() => setSysCopied(false), 1600);
  };

  return (
    <div className="space-y-4">
      <Card className="overflow-hidden">
        <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0 border-b border-border/70 px-5 py-3.5">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <FileText className="h-4 w-4 text-muted-foreground" />
              运行日志
            </CardTitle>
            <CardDescription className="mt-0.5 text-xs">
              记录近{" "}
              <strong className="text-foreground">{storage?.log_retention_days ?? 7} 天</strong>{" "}
              的登录、检测、投稿与系统异常，到期自动清理。
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => void handleOpenLogsDir()}>
              <FolderOpen className="h-3.5 w-3.5" />
              打开日志目录
            </Button>
            <Button size="sm" disabled={exporting} onClick={() => void handleExportLogs()}>
              {exporting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Download className="h-3.5 w-3.5" />
              )}
              导出脱敏日志包
            </Button>
          </div>
        </CardHeader>
        <div className="flex items-start gap-2 bg-emerald-50/50 px-5 py-2.5 text-xs text-emerald-900 dark:bg-emerald-950/25 dark:text-emerald-200">
          <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
          <span>
            仅导出运行与异常日志并自动脱敏凭证，不包含账号 Cookie、登录态文件与浏览器配置目录，文字里的账号昵称也会隐去。失败截图里可能看得到账号页面，公开发送前请先看一眼。
          </span>
        </div>
      </Card>

      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[200px] flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={sysSearch}
              onChange={(e) => setSysSearch(e.target.value)}
              placeholder="搜索错误信息、平台、账号 ID 或错误码..."
              className="h-8 pl-8 text-xs"
            />
          </div>
          <Select
            size="sm"
            aria-label="按日志分类筛选"
            value={sysCategory}
            onChange={setSysCategory}
            className="min-w-[112px]"
            options={[
              { value: "all", label: "全部分类" },
              { value: "account_login", label: "账号登录" },
              { value: "account_check", label: "账号检测" },
              { value: "publish", label: "投稿异常" },
              { value: "job_action", label: "任务操作" },
              { value: "api", label: "接口/系统" },
              { value: "frontend", label: "前端异常" },
            ]}
          />
          <Select
            size="sm"
            aria-label="按日志级别筛选"
            value={sysLevel}
            onChange={setSysLevel}
            className="min-w-[104px]"
            options={[
              { value: "all", label: "全部级别" },
              { value: "error", label: "仅看错误" },
              { value: "warning", label: "仅看警告" },
              { value: "info", label: "仅看信息" },
            ]}
          />
          {(sysCategory !== "all" || sysLevel !== "all" || Boolean(accountIdFilter)) && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setSysCategory("all");
                setSysLevel("all");
                setAccountIdFilter(null);
              }}
            >
              重置
            </Button>
          )}
          <div className="ml-auto flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => void handleCopySystemLogs()}>
              {sysCopied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
              {sysCopied ? "已复制" : "复制全部"}
            </Button>
            <Button variant="outline" size="sm" disabled={sysLoading} onClick={() => void loadSystemLogs()}>
              <RefreshCw className={`h-3.5 w-3.5 ${sysLoading ? "animate-spin" : ""}`} />
              刷新
            </Button>
          </div>
        </div>
        {accountIdFilter && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1 rounded-md border border-foreground/25 bg-secondary px-2 py-1 text-xs text-foreground">
              <span>仅看账号：{accountNameMap[accountIdFilter] ?? accountIdFilter}</span>
              <button
                type="button"
                aria-label="清除账号筛选"
                onClick={() => setAccountIdFilter(null)}
                className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
              >
                <X className="h-3 w-3" />
              </button>
            </span>
          </div>
        )}
      </div>

      <Card>
        <CardContent className="max-h-[640px] space-y-2 overflow-y-auto pt-5">
          {sysLoading && sysLogs.length === 0 ? (
            <div className="py-12 text-center text-xs text-muted-foreground">正在读取日志...</div>
          ) : sysLogs.length === 0 ? (
            <div className="py-12 text-center text-xs text-muted-foreground">暂无匹配的运行或异常日志</div>
          ) : (
            sysLogs.map((entry) => {
              const isExpanded = expandedSysIds.includes(entry.id);
              const catLabel = SYSTEM_LOG_CATEGORY_LABELS[entry.category] ?? entry.category;
              return (
                <div
                  key={entry.id}
                  className="rounded-lg border border-border bg-surface-subtle/40 px-3.5 py-2.5 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={systemLevelBadgeVariant(entry.level)}>
                        {entry.level.toUpperCase()}
                      </Badge>
                      <Badge variant="outline">{catLabel}</Badge>
                      {entry.platform && (
                        <span className="inline-flex items-center gap-1 rounded border border-border bg-card px-1.5 py-0.5 text-[11px]">
                          <PlatformIcon platform={entry.platform} size="xs" />
                          {PLATFORM_LABELS[entry.platform] ?? entry.platform}
                        </span>
                      )}
                      {entry.account_id && (
                        <span className="text-[11px] text-muted-foreground">
                          {accountNameMap[entry.account_id] ?? entry.account_id}
                        </span>
                      )}
                      {entry.error_code && (
                        <Badge variant="secondary" className="font-mono text-[10px]">
                          {entry.error_code}
                        </Badge>
                      )}
                      {entry.action && (
                        <span className="font-mono text-[10px] text-muted-foreground">
                          {entry.action}
                        </span>
                      )}
                    </div>
                    <span className="text-[11px] text-muted-foreground tabular-nums">
                      {formatBeijingTime(entry.ts)}
                    </span>
                  </div>
                  <div className="mt-1.5 whitespace-pre-wrap break-words text-foreground">
                    {formatLogMessage(entry.message)}
                  </div>
                  {entry.detail && (
                    <div className="mt-2">
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedSysIds((prev) =>
                            prev.includes(entry.id)
                              ? prev.filter((id) => id !== entry.id)
                              : [...prev, entry.id],
                          )
                        }
                        className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground"
                      >
                        <ChevronDown
                          className={`h-3.5 w-3.5 transition-transform ${isExpanded ? "rotate-180" : ""}`}
                        />
                        {isExpanded ? "收起堆栈/详情" : "展开堆栈/详情"}
                      </button>
                      {isExpanded && (
                        <pre className="mt-1.5 max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-background p-2.5 font-mono text-[11px] text-muted-foreground">
                          {formatLogDetail(entry.detail)}
                        </pre>
                      )}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </CardContent>
      </Card>
    </div>
  );
}
