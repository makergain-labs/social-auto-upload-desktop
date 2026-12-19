import { useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { Download, Terminal, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { sauApi, type JobLogEntry, type PublishJob } from "@/lib/api";

export function LogDrawer({
  job,
  onClose,
}: {
  job: PublishJob | null;
  onClose: () => void;
}) {
  const [logs, setLogs] = useState<JobLogEntry[]>([]);
  const [loading, setLoading] = useState(false);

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
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="absolute inset-0 bg-foreground/20 backdrop-blur-[2px]"
          />
          <motion.div
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", stiffness: 360, damping: 34 }}
            className="relative z-10 flex h-full w-full max-w-lg flex-col border-l border-border bg-card shadow-2xl"
          >
            <div className="flex items-center justify-between border-b border-border px-5 py-4">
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
                <Button variant="outline" size="sm" onClick={handleExportDiagnostic}>
                  <Download className="h-3.5 w-3.5" />
                  脱敏诊断包
                </Button>
                <Button variant="ghost" size="icon" onClick={onClose}>
                  <X className="h-4 w-4" />
                </Button>
              </div>
            </div>
            <div className="flex-1 overflow-y-auto bg-surface-subtle/60 p-4 font-mono text-xs">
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
                        <span>{entry.ts}</span>
                        <span className="uppercase">{entry.level}</span>
                      </div>
                      <div className="whitespace-pre-wrap break-words leading-relaxed text-foreground">
                        {entry.message}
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
