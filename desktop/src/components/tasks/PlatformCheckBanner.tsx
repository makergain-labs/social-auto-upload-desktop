import { useState } from "react";
import { ShieldCheck } from "lucide-react";
import { waitingKind } from "@/components/tasks/taskStatus";
import { Button } from "@/components/ui/button";
import { PLATFORM_LABELS, sauApi, type PublishBatch } from "@/lib/api";

/** 投稿中途平台要验证。窗口已经自动到前面，这里能再把它找回来。 */
export function PlatformCheckBanner({ batches }: { batches: PublishBatch[] }) {
  const [failed, setFailed] = useState<Record<string, string>>({});
  const jobs = batches.flatMap((b) => b.jobs).filter((j) => waitingKind(j) === "check");
  return jobs.map((job) => {
    const reason = (job.payload?.waiting as { reason?: string } | undefined)?.reason;
    const name = PLATFORM_LABELS[job.platform] ?? job.platform;
    return (
      <div
        key={job.id}
        role="status"
        className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-sky-300/70 bg-sky-50/70 px-4 py-3 text-sm text-sky-950 dark:border-sky-900 dark:bg-sky-950/30 dark:text-sky-100"
      >
        <div>
          <div className="font-medium">
            {name}要{reason === "sms_code" ? "输验证码" : "做验证"}
          </div>
          <div className="mt-0.5 text-xs opacity-80">
            {failed[job.id] || "窗口已经到最前面了，内容都还在。处理完会接着发。"}
          </div>
        </div>
        <Button
          size="sm"
          onClick={() =>
            void sauApi.focusJobWindow(job.id).catch((err: unknown) =>
              setFailed((prev) => ({ ...prev, [job.id]: err instanceof Error ? err.message : String(err) })),
            )
          }
        >
          <ShieldCheck className="h-3.5 w-3.5" />
          去处理
        </Button>
      </div>
    );
  });
}
