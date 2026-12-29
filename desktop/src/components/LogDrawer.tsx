import { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Download, ExternalLink, Loader2, Sparkles, Terminal, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { formatLogMessage } from "@/lib/logFormat";
import { MOTION_SPRINGS, MOTION_TRANSITIONS } from "@/lib/motion";
import {
  buildGithubIssueUrl,
  sauApi,
  type JobLogEntry,
  type PublishJob,
  type TelemetryStateResponse,
} from "@/lib/api";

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

export function LogDrawer({
  job,
  onClose,
  telemetryState,
  onTelemetryStateChange,
}: {
  job: PublishJob | null;
  onClose: () => void;
  telemetryState?: TelemetryStateResponse | null;
  onTelemetryStateChange?: (next: TelemetryStateResponse) => void;
}) {
  const [logs, setLogs] = useState<JobLogEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [reporting, setReporting] = useState(false);
  const [reportMsg, setReportMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!job) return;
    let active = true;
    setLoading(true);
    sauApi
      .getJobLogs(job.id)
      .then((res) => {
        if (active) setLogs(res);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [job]);

  useEffect(() => {
    if (!job) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [job, onClose]);

  const handleExportDiagnostic = async () => {
    if (!job) return;
    const bundle = await sauApi.exportDiagnostic(job.id);
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `sau-diagnostic-${job.id}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <AnimatePresence>
      {job && (
        <div className="fixed inset-0 z-50 flex justify-end">
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0, transition: MOTION_TRANSITIONS.exit }}
            transition={MOTION_TRANSITIONS.backdrop}
            onClick={onClose}
            className="absolute inset-0 bg-foreground/20 backdrop-blur-[2px]"
          />
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-label="任务日志"
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%", transition: MOTION_TRANSITIONS.exit }}
            transition={MOTION_SPRINGS.drawer}
            className="relative z-10 flex h-full w-full max-w-lg flex-col border-l border-border bg-card shadow-2xl"
          >
            <div className="flex shrink-0 items-center justify-between border-b border-border px-5 py-4">
              <div className="flex items-center gap-2.5">
                <Terminal className="h-4 w-4 text-muted-foreground" />
                <div>
                  <div className="text-sm font-semibold">任务日志 · {job.id}</div>
                  <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
                    <span>{job.platform}</span>
                    <Badge variant="outline">{job.status}</Badge>
                  </div>
                </div>
              </div>
              <div className="flex items-center gap-2">
                {(job.status === "failed" || job.status === "unknown") && (
                  <a
                    href={buildGithubIssueUrl({
                      platform: job.platform,
                      errorCode: job.error_code,
                    })}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex h-8 items-center gap-1.5 rounded-md border border-border bg-background px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-muted"
                    title="打开反馈页面"
                  >
                    <ExternalLink className="h-3.5 w-3.5" />
                    反馈 Issue
                  </a>
                )}
                <Button variant="outline" size="sm" onClick={handleExportDiagnostic}>
                  <Download className="h-3.5 w-3.5" />
                  导出诊断
                </Button>
                <Button variant="ghost" size="icon" onClick={onClose}>
                  <X className="h-4 w-4" />
                </Button>
              </div>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain bg-surface-subtle/60 p-4 font-mono text-xs">
              {job.status === "failed" &&
                job.error_code === "engine_bug" &&
                telemetryState &&
                !telemetryState.settings.share_anonymous_telemetry && (
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50/80 px-3 py-2 font-sans text-xs text-emerald-950 dark:border-emerald-900/60 dark:bg-emerald-950/35 dark:text-emerald-100">
                    <span className="flex items-center gap-1.5">
                      <Sparkles className="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
                      匿名上报这个问题，帮我们更快修好。不含账号和稿件内容。
                    </span>
                    <Button
                      size="sm"
                      disabled={reporting}
                      onClick={async () => {
                        setReporting(true);
                        try {
                          const res = await sauApi.reportJobTelemetry(job.id, false);
                          onTelemetryStateChange?.(res.state);
                          setReportMsg("已上报本次异常，感谢反馈！");
                        } catch (err) {
                          setReportMsg(err instanceof Error ? err.message : String(err));
                        } finally {
                          setReporting(false);
                        }
                      }}
                    >
                      {reporting && <Loader2 className="h-3 w-3 animate-spin" />}
                      只上报这一次
                    </Button>
                  </div>
                )}
              {reportMsg && (
                <div className="mb-3 rounded-lg border border-border bg-card px-3 py-2 font-sans text-xs text-foreground">
                  {reportMsg}
                </div>
              )}
              {loading ? (
                <div className="text-muted-foreground">正在加载日志...</div>
              ) : logs.length === 0 ? (
                <div className="text-muted-foreground">暂无日志记录</div>
              ) : (
                <div className="space-y-2">
                  {logs.map((entry) => (
                    <div
                      key={entry.id}
                      className="rounded-lg border border-border/70 bg-card px-3 py-2"
                    >
                      <div className="mb-1 flex items-center justify-between text-[10px] text-muted-foreground">
                        <span>{formatBeijingTime(entry.ts)}</span>
                        <span className="uppercase">{entry.level}</span>
                      </div>
                      <div className="whitespace-pre-wrap break-words leading-relaxed text-foreground">
                        {formatLogMessage(entry.message)}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
