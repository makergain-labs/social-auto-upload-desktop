import { useEffect, useMemo, useState } from "react";
import {
  Check,
  Copy,
  Download,
  ExternalLink,
  FileText,
  Film,
  HardDrive,
  Images,
  ScrollText,
  Search,
  Trash2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  CONTENT_TYPE_LABELS,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type ContentType,
  type JobLogEntry,
  type PublishBatch,
  type PublishJob,
  type StorageSummary,
} from "@/lib/api";

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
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

function statusBadge(status: PublishJob["status"]): {
  label: string;
  variant: "success" | "warning" | "danger" | "info" | "secondary" | "outline";
} {
  switch (status) {
    case "success":
      return { label: "已发布", variant: "success" };
    case "running":
      return { label: "执行中", variant: "info" };
    case "waiting_human":
      return { label: "待验证", variant: "warning" };
    case "unknown":
      return { label: "结果待确认", variant: "warning" };
    case "failed":
      return { label: "失败", variant: "danger" };
    case "cancelled":
      return { label: "已取消", variant: "secondary" };
    default:
      return { label: "队列中", variant: "outline" };
  }
}

function contentIcon(ct: ContentType) {
  if (ct === "image_note") return Images;
  if (ct === "article") return FileText;
  return Film;
}

export function LogsView({
  batches,
  accounts,
  initialBatchId,
  initialJobId,
  onClearFocus,
}: {
  batches: PublishBatch[];
  accounts: Account[];
  initialBatchId: string | null;
  initialJobId: string | null;
  onClearFocus: () => void;
}) {
  const [storage, setStorage] = useState<StorageSummary | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [typeFilter, setTypeFilter] = useState<string>("all");
  const [statusFilter, setStatusFilter] = useState<string>("all");
  const [levelFilter, setLevelFilter] = useState<string>("all");
  const [selectedJobId, setSelectedJobId] = useState<string | null>(initialJobId);
  const [logs, setLogs] = useState<JobLogEntry[]>([]);
  const [loadingLogs, setLoadingLogs] = useState(false);
  const [copied, setCopied] = useState(false);

  const accountNameMap = useMemo(() => {
    const m: Record<string, string> = {};
    accounts.forEach((a) => {
      m[a.id] = a.display_name;
    });
    return m;
  }, [accounts]);

  const loadStorage = async () => {
    try {
      const s = await sauApi.storage();
      setStorage(s);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    void loadStorage();
  }, []);

  // Filter batches
  const filteredBatches = useMemo(() => {
    const q = search.trim().toLowerCase();
    return batches.filter((b) => {
      const ct = b.content_type || "video";
      if (typeFilter !== "all" && ct !== typeFilter) return false;
      if (statusFilter === "success" && !b.jobs.every((j) => j.status === "success")) return false;
      if (statusFilter === "failed" && !b.jobs.some((j) => j.status === "failed")) return false;
      if (
        statusFilter === "attention" &&
        !b.jobs.some((j) => ["failed", "waiting_human", "unknown"].includes(j.status))
      ) {
        return false;
      }
      if (q) {
        const hay = `${b.title_hint} ${b.id} ${b.jobs.map((j) => `${j.id} ${j.platform}`).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [batches, search, statusFilter, typeFilter]);

  // Honor navigation focus from Dashboard
  useEffect(() => {
    if (initialJobId) {
      setSelectedJobId(initialJobId);
      onClearFocus();
      return;
    }
    if (initialBatchId) {
      const found = batches.find((b) => b.id === initialBatchId);
      if (found?.jobs[0]) {
        setSelectedJobId(found.jobs[0].id);
      }
      onClearFocus();
      return;
    }
  }, [batches, initialBatchId, initialJobId, onClearFocus]);

  // Ensure a default job is selected
  useEffect(() => {
    if (selectedJobId) {
      const exists = batches.some((b) => b.jobs.some((j) => j.id === selectedJobId));
      if (exists) return;
    }
    const firstJob = filteredBatches.find((b) => b.jobs.length > 0)?.jobs[0];
    setSelectedJobId(firstJob?.id ?? null);
  }, [batches, filteredBatches, selectedJobId]);

  const selectedContext = useMemo(() => {
    if (!selectedJobId) return null;
    for (const b of batches) {
      const j = b.jobs.find((item) => item.id === selectedJobId);
      if (j) return { batch: b, job: j };
    }
    return null;
  }, [batches, selectedJobId]);

  useEffect(() => {
    if (!selectedJobId) {
      setLogs([]);
      return;
    }
    let active = true;
    setLoadingLogs(true);
    sauApi
      .getJobLogs(selectedJobId)
      .then((entries) => {
        if (active) setLogs(entries);
      })
      .finally(() => {
        if (active) setLoadingLogs(false);
      });
    return () => {
      active = false;
    };
  }, [selectedJobId]);

  const visibleLogs = useMemo(() => {
    if (levelFilter === "all") return logs;
    return logs.filter((entry) => entry.level.toLowerCase() === levelFilter);
  }, [levelFilter, logs]);

  const handleExportAllZip = async () => {
    await sauApi.downloadLogsZip();
    setNotice("已导出全部脱敏运行日志包 sau-desktop-logs.zip");
  };

  const handlePrune = async () => {
    const res = await sauApi.pruneLogs(7);
    setNotice(
      `已清理 ${res.deleted_log_files} 个旧日志文件与 ${res.deleted_job_log_rows} 条过期记录（保留最近 ${res.retention_days} 天）。`,
    );
    await loadStorage();
  };

  const handleExportJobDiagnostic = async () => {
    if (!selectedContext) return;
    const bundle = await sauApi.exportDiagnostic(selectedContext.job.id);
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `sau-diagnostic-${selectedContext.job.id}.json`;
    a.click();
    URL.revokeObjectURL(url);
    setNotice(`已导出本次投稿的脱敏诊断包 sau-diagnostic-${selectedContext.job.id}.json`);
  };

  const handleCopyLogs = async () => {
    const text = visibleLogs
      .map((entry) => `[${formatBeijingTime(entry.ts)}] [${entry.level.toUpperCase()}] ${entry.message}`)
      .join("\n");
    await navigator.clipboard.writeText(text || "暂无日志");
    setCopied(true);
    setTimeout(() => setCopied(false), 1600);
  };

  return (
    <div className="space-y-6">
      {/* Header & Unified Export Bar */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">日志中心</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            统一导出本机全部运行日志，或按每次投稿查看单平台执行明细；敏感信息自动脱敏。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" onClick={handlePrune}>
            <Trash2 className="h-3.5 w-3.5" />
            清理 7 天前日志
          </Button>
          <Button size="sm" onClick={handleExportAllZip}>
            <Download className="h-3.5 w-3.5" />
            导出全部脱敏日志 (.zip)
          </Button>
        </div>
      </div>

      {notice && (
        <div className="rounded-lg border border-border bg-card px-4 py-2.5 text-xs text-foreground">
          {notice}
        </div>
      )}

      {/* Storage summary strip */}
      <Card>
        <CardContent className="flex flex-wrap items-center justify-between gap-4 py-4 text-xs">
          <div className="flex items-center gap-2.5">
            <HardDrive className="h-4 w-4 text-muted-foreground" />
            <div>
              <span className="font-medium">日志保留策略：自动保留最近 {storage?.log_retention_days ?? 7} 天</span>
              <span className="ml-2 text-muted-foreground">（投稿记录本身永久保留，不受清理影响）</span>
            </div>
          </div>
          {storage && (
            <div className="flex flex-wrap items-center gap-4 text-[11px] text-muted-foreground">
              <span>文件：{storage.log_file_count} 个（{formatBytes(storage.logs_size_bytes)}）</span>
              <span>任务记录：{storage.job_log_count} 条</span>
              <span className="max-w-[260px] truncate font-mono" title={storage.logs_dir}>
                {storage.logs_dir}
              </span>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Filters */}
      <div className="flex flex-wrap items-center gap-3">
        <div className="relative min-w-[220px] flex-1 max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="搜索标题、批次编号或平台"
            className="pl-8"
          />
        </div>
        <div className="flex flex-wrap gap-1.5">
          {(["all", "video", "image_note", "article"] as const).map((ct) => (
            <button
              key={ct}
              type="button"
              onClick={() => setTypeFilter(ct)}
              className={`rounded-md border px-2.5 py-1 text-xs transition-colors ${
                typeFilter === ct
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-card text-muted-foreground hover:text-foreground"
              }`}
            >
              {ct === "all" ? "全部形态" : CONTENT_TYPE_LABELS[ct]}
            </button>
          ))}
        </div>
        <div className="flex flex-wrap gap-1.5">
          {([
            ["all", "全部状态"],
            ["success", "成功"],
            ["failed", "失败"],
            ["attention", "需关注"],
          ] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setStatusFilter(key)}
              className={`rounded-md border px-2.5 py-1 text-xs transition-colors ${
                statusFilter === key
                  ? "border-foreground/40 bg-secondary font-medium text-foreground"
                  : "border-border bg-card text-muted-foreground hover:text-foreground"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* Master-Detail Split View */}
      <div className="grid gap-5 lg:grid-cols-12">
        {/* Left: Submission list */}
        <Card className="lg:col-span-5">
          <CardHeader className="pb-3">
            <CardTitle className="text-sm">每次投稿记录（{filteredBatches.length}）</CardTitle>
            <CardDescription className="text-[11px]">点击任一平台任务即可在右侧展开完整日志</CardDescription>
          </CardHeader>
          <CardContent className="max-h-[540px] space-y-2.5 overflow-y-auto pr-2">
            {filteredBatches.length === 0 ? (
              <div className="py-12 text-center text-xs text-muted-foreground">暂无匹配的投稿记录</div>
            ) : (
              filteredBatches.map((batch) => {
                const ct = (batch.content_type || "video") as ContentType;
                const Icon = contentIcon(ct);
                return (
                  <div
                    key={batch.id}
                    className="rounded-lg border border-border bg-surface-subtle/50 p-3 space-y-2"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 text-xs font-medium">
                          <Icon className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                          <span className="truncate">{batch.title_hint || "未命名稿件"}</span>
                        </div>
                        <div className="mt-0.5 text-[10px] text-muted-foreground">
                          {CONTENT_TYPE_LABELS[ct] ?? ct} · {formatBeijingTime(batch.created_at)}
                        </div>
                      </div>
                      <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
                        {batch.id}
                      </span>
                    </div>

                    <div className="flex flex-wrap gap-1.5">
                      {batch.jobs.map((job) => {
                        const meta = statusBadge(job.status);
                        const active = job.id === selectedJobId;
                        return (
                          <button
                            key={job.id}
                            type="button"
                            onClick={() => setSelectedJobId(job.id)}
                            className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] transition-colors ${
                              active
                                ? "border-primary bg-primary text-primary-foreground"
                                : "border-border bg-card text-foreground hover:border-foreground/30"
                            }`}
                          >
                            <span>{PLATFORM_LABELS[job.platform] ?? job.platform}</span>
                            <span className={active ? "opacity-80" : "text-muted-foreground"}>
                              · {meta.label}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                );
              })
            )}
          </CardContent>
        </Card>

        {/* Right: Single-job log stream */}
        <Card className="lg:col-span-7 flex flex-col">
          <CardHeader className="border-b border-border/70 pb-3">
            {selectedContext ? (
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
                    <ScrollText className="h-4 w-4 text-muted-foreground" />
                    <span className="truncate">
                      {selectedContext.batch.title_hint || "未命名稿件"}
                    </span>
                    <Badge variant={statusBadge(selectedContext.job.status).variant}>
                      {statusBadge(selectedContext.job.status).label}
                    </Badge>
                  </CardTitle>
                  <CardDescription className="mt-1 flex flex-wrap items-center gap-2 text-[11px]">
                    <span>
                      {PLATFORM_LABELS[selectedContext.job.platform] ?? selectedContext.job.platform}
                    </span>
                    <span>·</span>
                    <span>
                      {accountNameMap[selectedContext.job.account_id] ?? selectedContext.job.account_id}
                    </span>
                    {selectedContext.job.work_url && (
                      <a
                        href={selectedContext.job.work_url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 text-foreground underline underline-offset-2"
                      >
                        作品回执
                        <ExternalLink className="h-3 w-3" />
                      </a>
                    )}
                  </CardDescription>
                </div>

                <div className="flex items-center gap-2">
                  <Button variant="outline" size="sm" onClick={handleCopyLogs}>
                    {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
                    {copied ? "已复制" : "复制"}
                  </Button>
                  <Button variant="outline" size="sm" onClick={handleExportJobDiagnostic}>
                    <Download className="h-3.5 w-3.5" />
                    导出本次诊断包
                  </Button>
                </div>
              </div>
            ) : (
              <CardTitle className="text-sm text-muted-foreground">未选择投稿任务</CardTitle>
            )}
          </CardHeader>

          <CardContent className="flex-1 space-y-3 pt-4">
            {selectedContext && (
              <div className="flex flex-wrap items-center gap-1.5">
                {([
                  ["all", "全部级别"],
                  ["info", "信息"],
                  ["warning", "警告"],
                  ["error", "错误"],
                ] as const).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setLevelFilter(key)}
                    className={`rounded-md border px-2 py-0.5 text-[11px] transition-colors ${
                      levelFilter === key
                        ? "border-foreground/40 bg-secondary font-medium text-foreground"
                        : "border-border text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}

            <div className="max-h-[450px] overflow-y-auto rounded-lg border border-border bg-surface-subtle/60 p-3 font-mono text-xs">
              {!selectedContext ? (
                <div className="py-16 text-center font-sans text-xs text-muted-foreground">
                  从左侧点击一次投稿中的平台任务，即可查看该次投稿的完整执行日志。
                </div>
              ) : loadingLogs ? (
                <div className="py-10 text-center font-sans text-xs text-muted-foreground">
                  正在读取日志...
                </div>
              ) : visibleLogs.length === 0 ? (
                <div className="py-10 text-center font-sans text-xs text-muted-foreground">
                  当前筛选条件下暂无日志记录
                </div>
              ) : (
                <div className="space-y-2">
                  {visibleLogs.map((entry) => {
                    const lv = entry.level.toLowerCase();
                    const lvClass =
                      lv === "error"
                        ? "text-rose-600 dark:text-rose-400"
                        : lv === "warning"
                          ? "text-amber-700 dark:text-amber-300"
                          : "text-muted-foreground";
                    return (
                      <div
                        key={entry.id}
                        className="rounded-md border border-border/70 bg-card px-3 py-2"
                      >
                        <div className="mb-1 flex items-center justify-between text-[10px]">
                          <span className="text-muted-foreground">
                            {formatBeijingTime(entry.ts)}
                          </span>
                          <span className={`font-semibold uppercase ${lvClass}`}>
                            {entry.level}
                          </span>
                        </div>
                        <div className="whitespace-pre-wrap break-words leading-relaxed text-foreground">
                          {entry.message}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
