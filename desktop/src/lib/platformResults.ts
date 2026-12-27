import type { PublishBatch, PublishJob } from "@/lib/api";

export interface PlatformResult {
  /** stable: last real post worked. failing: last real post failed. untested: no real post yet. */
  state: "stable" | "failing" | "untested";
  label: string;
  detail: string;
}

const BEIJING_OFFSET_MS = 8 * 3600_000;
const beijingDay = (ms: number) => Math.floor((ms + BEIJING_OFFSET_MS) / 86_400_000);

function daysAgoText(ms: number, nowMs: number): string {
  const days = beijingDay(nowMs) - beijingDay(ms);
  if (days <= 0) return "今天";
  if (days === 1) return "昨天";
  return `${days} 天前`;
}

/** What really happened on this computer, per platform. Rehearsals never count. */
export function summarizePlatformResults(
  batches: PublishBatch[],
  isDryRun: (job: PublishJob) => boolean,
  nowMs: number = Date.now(),
): Record<string, PlatformResult> {
  const last: Record<string, { ok: number; bad: number }> = {};
  for (const batch of batches) {
    for (const job of batch.jobs) {
      if (isDryRun(job)) continue;
      if (job.status !== "success" && job.status !== "failed") continue;
      const at = new Date(job.updated_at || job.created_at).getTime();
      if (Number.isNaN(at)) continue;
      const cur = (last[job.platform] ??= { ok: 0, bad: 0 });
      if (job.status === "success") cur.ok = Math.max(cur.ok, at);
      else cur.bad = Math.max(cur.bad, at);
    }
  }
  const out: Record<string, PlatformResult> = {};
  for (const [platform, { ok, bad }] of Object.entries(last)) {
    out[platform] =
      bad > ok
        ? {
            state: "failing",
            label: "最近有失败",
            detail: ok > 0 ? `上次成功是${daysAgoText(ok, nowMs)}` : "还没有成功过",
          }
        : { state: "stable", label: "稳定", detail: `${daysAgoText(ok, nowMs)}发布成功` };
  }
  return out;
}

export const UNTESTED_PLATFORM: PlatformResult = {
  state: "untested",
  label: "实验",
  detail: "还没有验证过",
};
