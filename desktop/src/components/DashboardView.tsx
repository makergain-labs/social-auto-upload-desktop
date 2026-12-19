import { useState } from "react";
import { motion } from "framer-motion";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  RefreshCw,
  ScrollText,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { TabsBar } from "@/components/ui/tabs";
import {
  PLATFORM_LABELS,
  sauApi,
  type PublishBatch,
  type PublishJob,
} from "@/lib/api";

function statusMeta(status: PublishJob["status"]) {
  switch (status) {
    case "success":
      return { label: "已发布", variant: "success" as const, icon: CheckCircle2 };
    case "running":
      return { label: "执行中", variant: "info" as const, icon: RefreshCw };
    case "waiting_human":
      return { label: "待验证", variant: "warning" as const, icon: ShieldAlert };
    case "unknown":
      return { label: "结果待确认", variant: "warning" as const, icon: AlertTriangle };
    case "failed":
      return { label: "失败", variant: "danger" as const, icon: XCircle };
    case "cancelled":
      return { label: "已取消", variant: "secondary" as const, icon: XCircle };
    default:
      return { label: "队列中", variant: "outline" as const, icon: Clock };
  }
}

export function DashboardView({
  batches,
  progressMap,
  onRefresh,
  onOpenLogs,
  onNavigatePublish,
}: {
  batches: PublishBatch[];
  progressMap: Record<string, { percent: number; phase: string }>;
  onRefresh: () => void;
  onOpenLogs: (job: PublishJob) => void;
  onNavigatePublish: () => void;
}) {
  const [filter, setFilter] = useState("all");
  const [resolveTarget, setResolveTarget] = useState<PublishJob | null>(null);
  const [workUrl, setWorkUrl] = useState("");
  const [note, setNote] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);

  const allJobs = batches.flatMap((b) => b.jobs);
  const stats = {
    total: allJobs.length,
    running: allJobs.filter((j) => j.status === "running" || j.status === "queued").length,
    success: allJobs.filter((j) => j.status === "success").length,
    attention: allJobs.filter((j) => j.status === "unknown" || j.status === "waiting_human" || j.status === "failed").length,
  };

  const visibleBatches = batches.filter((b) => {
    if (filter === "all") return true;
    if (filter === "attention") {
      return b.jobs.some((j) => ["unknown", "waiting_human", "failed"].includes(j.status));
    }
    if (filter === "running") {
      return b.jobs.some((j) => ["running", "queued"].includes(j.status));
    }
    return b.jobs.every((j) => j.status === "success");
  });

  const handleRetryFailed = async (batchId: string) => {
    setBusyId(batchId);
    try {
      await sauApi.retryFailedBatch(batchId);
      onRefresh();
    } finally {
      setBusyId(null);
    }
  };

  const handleResolve = async (resolution: "success" | "failed") => {
    if (!resolveTarget) return;
    setBusyId(resolveTarget.id);
    try {
      await sauApi.resolveUnknown(resolveTarget.id, {
        resolution,
        work_url: workUrl || undefined,
        note: note || (resolution === "success" ? "已确认发布成功" : "已确认未发布"),
      });
      setResolveTarget(null);
      setWorkUrl("");
      setNote("");
      onRefresh();
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">发布看板</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            一站查看多平台发布进度；遇到断网或结果待确认时，绝不盲目重复发布。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={onRefresh}>
            <RefreshCw className="h-3.5 w-3.5" />
            刷新
          </Button>
          <Button size="sm" onClick={onNavigatePublish}>
            新建投稿批次
          </Button>
        </div>
      </div>

      {/* KPI Metrics — MakerGain neutral editorial cards */}
      <motion.div
        initial="hidden"
        animate="show"
        variants={{
          hidden: {},
          show: { transition: { staggerChildren: 0.04 } },
        }}
        className="grid grid-cols-2 gap-4 lg:grid-cols-4"
      >
        {[
          { label: "累计任务", value: stats.total, hint: "按单账号统计" },
          { label: "排队 / 发布中", value: stats.running, hint: "同平台自动错峰" },
          { label: "已成功发布", value: stats.success, hint: "已收到平台回执" },
          { label: "需要关注", value: stats.attention, hint: "失败 · 待验证 · 待确认" },
        ].map((metric) => (
          <motion.div
            key={metric.label}
            variants={{
              hidden: { opacity: 0, y: 10 },
              show: { opacity: 1, y: 0 },
            }}
            whileHover={{ y: -2 }}
            transition={{ type: "spring", stiffness: 400, damping: 28 }}
          >
            <Card className="hover:border-foreground/20">
              <CardHeader className="pb-2">
                <CardDescription>{metric.label}</CardDescription>
                <CardTitle className="text-3xl font-semibold tabular-nums tracking-tight">
                  {metric.value}
                </CardTitle>
              </CardHeader>
              <CardContent>
                <p className="text-[11px] text-muted-foreground">{metric.hint}</p>
              </CardContent>
            </Card>
          </motion.div>
        ))}
      </motion.div>

      {/* Filter tabs */}
      <TabsBar
        value={filter}
        onChange={setFilter}
        layoutId="dashboard-filter-tab"
        options={[
          { value: "all", label: "全部批次", count: batches.length },
          { value: "running", label: "进行中" },
          { value: "attention", label: "需关注" },
          { value: "done", label: "全部成功" },
        ]}
      />

      {/* Batches */}
      {visibleBatches.length === 0 ? (
        <Card className="border-dashed py-14 text-center">
          <div className="mx-auto max-w-sm space-y-2">
            <p className="text-sm font-medium">暂无匹配的投稿批次</p>
            <p className="text-xs text-muted-foreground">
              点击右上角「新建投稿批次」，把视频和封面拖进去即可开始多平台发布。
            </p>
          </div>
        </Card>
      ) : (
        <div className="space-y-4">
          {visibleBatches.map((batch) => {
            const hasFailed = batch.jobs.some((j) => j.status === "failed");
            return (
              <motion.div
                key={batch.id}
                layout
                initial={{ opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
              >
                <Card>
                  <CardHeader className="flex-row flex-wrap items-start justify-between gap-3 space-y-0 border-b border-border/70 pb-4">
                    <div className="space-y-1">
                      <div className="flex items-center gap-2">
                        <CardTitle className="text-base">
                          {batch.title_hint || "未命名投稿批次"}
                        </CardTitle>
                        <Badge variant="outline" className="font-mono text-[10px]">
                          {batch.id}
                        </Badge>
                        {batch.ai_declaration && <Badge variant="secondary">含 AI 声明</Badge>}
                      </div>
                      <CardDescription className="truncate text-[11px]" title={batch.video_path}>
                        {batch.video_path.split("/").pop() || batch.video_path}
                        {batch.scheduled_at ? ` · 定时 ${new Date(batch.scheduled_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false })}` : ""}
                      </CardDescription>
                    </div>
                    {hasFailed && (
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busyId === batch.id}
                        onClick={() => handleRetryFailed(batch.id)}
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                        仅补投失败平台
                      </Button>
                    )}
                  </CardHeader>
                  <CardContent className="grid gap-3 pt-4 md:grid-cols-2">
                    {batch.jobs.map((job) => {
                      const meta = statusMeta(job.status);
                      const Icon = meta.icon;
                      const prog = progressMap[job.id];
                      return (
                        <div
                          key={job.id}
                          className="rounded-lg border border-border bg-surface-subtle/50 p-3.5 transition-colors hover:border-foreground/20"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                              <span className="text-sm font-medium">
                                {PLATFORM_LABELS[job.platform] ?? job.platform}
                              </span>
                              <span className="font-mono text-[10px] text-muted-foreground">
                                {job.account_id}
                              </span>
                            </div>
                            <Badge variant={meta.variant}>
                              <Icon
                                className={`h-3 w-3 ${job.status === "running" ? "animate-spin" : ""}`}
                              />
                              {meta.label}
                            </Badge>
                          </div>

                          {job.status === "running" && (
                            <div className="mt-3 space-y-1">
                              <div className="flex justify-between text-[11px] text-muted-foreground">
                                <span>{prog?.phase ?? "上传中"}</span>
                                <span className="tabular-nums">{prog?.percent ?? 15}%</span>
                              </div>
                              <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                                <div
                                  className="progress-shimmer h-full rounded-full transition-all duration-300"
                                  style={{ width: `${Math.max(10, prog?.percent ?? 15)}%` }}
                                />
                              </div>
                            </div>
                          )}

                          {job.error_detail && (
                            <p className="mt-2 line-clamp-2 text-[11px] text-muted-foreground">
                              {job.error_code ? `[${job.error_code}] ` : ""}
                              {job.error_detail}
                            </p>
                          )}

                          <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                              <Button variant="ghost" size="sm" onClick={() => onOpenLogs(job)}>
                                <ScrollText className="h-3.5 w-3.5" />
                                日志
                              </Button>
                              {job.work_url && (
                                <a
                                  href={job.work_url}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                                >
                                  回执
                                  <ExternalLink className="h-3 w-3" />
                                </a>
                              )}
                            </div>
                            <div className="flex items-center gap-1.5">
                              {job.status === "unknown" && (
                                <Button
                                  variant="outline"
                                  size="sm"
                                  onClick={() => setResolveTarget(job)}
                                >
                                  人工核对
                                </Button>
                              )}
                              {job.status === "failed" && (
                                <Button
                                  variant="outline"
                                  size="sm"
                                  onClick={async () => {
                                    await sauApi.retryJob(job.id);
                                    onRefresh();
                                  }}
                                >
                                  补投
                                </Button>
                              )}
                              {["queued", "running", "waiting_human"].includes(job.status) && (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={async () => {
                                    await sauApi.cancelJob(job.id);
                                    onRefresh();
                                  }}
                                >
                                  取消
                                </Button>
                              )}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </CardContent>
                </Card>
              </motion.div>
            );
          })}
        </div>
      )}

      {/* Manual resolution dialog for unknown state */}
      <Dialog
        open={Boolean(resolveTarget)}
        onClose={() => setResolveTarget(null)}
        title="确认发布结果"
        description="这条任务在点击发布后遇到中断或超时。请先打开创作者后台看一眼是否已发布成功，再选择状态，以免重复发稿。"
      >
        <div className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-medium">作品链接（可选）</label>
            <Input
              value={workUrl}
              onChange={(e) => setWorkUrl(e.target.value)}
              placeholder="https://..."
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium">核对备注</label>
            <Input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="已在创作者中心核对..."
            />
          </div>
          <div className="flex items-center justify-end gap-2 pt-2">
            <Button
              variant="outline"
              disabled={Boolean(busyId)}
              onClick={() => handleResolve("failed")}
            >
              确认未发布（允许补投）
            </Button>
            <Button disabled={Boolean(busyId)} onClick={() => handleResolve("success")}>
              确认已发布
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
