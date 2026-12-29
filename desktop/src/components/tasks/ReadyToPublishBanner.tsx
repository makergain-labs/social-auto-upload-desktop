import { useState } from "react";
import { Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PLATFORM_LABELS, sauApi, type PublishBatch, type PublishJob } from "@/lib/api";
import { waitingKind } from "@/components/tasks/taskStatus";

export function readyToPublishJobs(batches: Array<Pick<PublishBatch, "jobs">>): PublishJob[] {
  const jobs = batches.flatMap((b) => b.jobs);
  // 还有账号在填的时候先不打扰，全部填好再提醒
  if (jobs.some((j) => j.status === "running" || j.status === "validating")) return [];
  return jobs.filter((j) => {
    const kind = waitingKind(j);
    return kind === "publish" || kind === "confirm";
  });
}

/** 全部填好之后提醒一次：“开始检查”把第一个窗口放到最前面。 */
export function ReadyToPublishBanner({
  batches,
  onChanged,
  onOpen,
}: {
  batches: PublishBatch[];
  onChanged: () => void;
  onOpen: (batchId?: string, jobId?: string) => void;
}) {
  const jobs = readyToPublishJobs(batches);
  const key = jobs
    .map((j) => j.id)
    .sort()
    .join(",");
  const [later, setLater] = useState<string[]>([]);
  const [failure, setFailure] = useState("");

  // 点了“稍后”就不再提醒这些，除非又有新填好的
  if (jobs.length === 0 || jobs.every((j) => later.includes(j.id))) return null;

  const start = async () => {
    setFailure("");
    try {
      const res = await sauApi.focusNextWaiting();
      // 只剩官方接口的平台：没有窗口，到任务中心点“确认发布”
      if (!res.ok) onOpen(jobs[0].batch_id, jobs[0].id);
    } catch (err) {
      setFailure(err instanceof Error ? err.message : String(err));
      onChanged();
    }
  };

  const first = PLATFORM_LABELS[jobs[0].platform] ?? jobs[0].platform;
  return (
    <div
      key={key}
      role="status"
      className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-300/70 bg-emerald-50/70 px-4 py-3 text-sm text-emerald-950 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-100"
    >
      <div>
        <div className="font-medium">{jobs.length === 1 ? `${first}填好了` : `${jobs.length} 个账号都填好了`}</div>
        <div className="mt-0.5 text-xs opacity-80">
          {failure ||
            (jobs.length === 1
              ? "看一遍内容，没问题就点发布。"
              : "从第一个开始，看一遍再点发布。点完一个，下一个窗口会自动到前面。")}
        </div>
      </div>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" onClick={() => setLater(jobs.map((j) => j.id))}>
          稍后
        </Button>
        <Button size="sm" onClick={() => void start()}>
          <Send className="h-3.5 w-3.5" />
          开始检查
        </Button>
      </div>
    </div>
  );
}
