import { isJobAttentionDismissed, isJobDryRun } from "@/components/tasks/taskStatus";
import type { PublishBatch, PublishJob } from "@/lib/api";

const DAY_MS = 24 * 3600_000;
/** Platforms with their own schedule want up to 2 hours' notice. */
const LEAD_MS = 3 * 3600_000;
/** Closer than this on one account counts as the same slot. */
const SAME_SLOT_MS = 3600_000;

export interface MissedPost {
  batch: PublishBatch;
  jobs: PublishJob[];
  missedAt: string;
  /** Same time of day, on the first later day that is still free for these accounts. */
  newTime: string;
}

const dueOf = (job: PublishJob, batch: PublishBatch) => String(job.payload?.scheduled_at ?? batch.scheduled_at ?? "");

/** Posts that never started because the app was not running at their time. */
function isMissed(job: PublishJob): boolean {
  return (
    job.status === "failed" &&
    !isJobDryRun(job) &&
    !isJobAttentionDismissed(job) &&
    /^(已错过原定|原定定时发布时间已过)/.test(String(job.error_detail ?? ""))
  );
}

export function findMissedPosts(batches: PublishBatch[], now = Date.now()): MissedPost[] {
  const taken: Record<string, number[]> = {};
  const take = (accountId: string, ms: number) => (taken[accountId] ??= []).push(ms);
  const missed: Array<Omit<MissedPost, "newTime">> = [];
  for (const batch of batches) {
    const byTime = new Map<string, PublishJob[]>();
    for (const job of batch.jobs) {
      const due = dueOf(job, batch);
      const ms = new Date(due).getTime();
      if (Number.isNaN(ms)) continue;
      if (isMissed(job)) byTime.set(due, [...(byTime.get(due) ?? []), job]);
      else if (ms > now && ["queued", "running", "success"].includes(job.status)) take(job.account_id, ms);
    }
    for (const [missedAt, jobs] of byTime) missed.push({ batch, jobs, missedAt });
  }
  missed.sort((a, b) => new Date(a.missedAt).getTime() - new Date(b.missedAt).getTime());
  return missed.map((post) => {
    const start = new Date(post.missedAt).getTime();
    let at = start + Math.max(1, Math.ceil((now + LEAD_MS - start) / DAY_MS)) * DAY_MS;
    while (post.jobs.some((j) => (taken[j.account_id] ?? []).some((ms) => Math.abs(ms - at) < SAME_SLOT_MS))) {
      at += DAY_MS;
    }
    for (const job of post.jobs) take(job.account_id, at);
    return { ...post, newTime: new Date(at).toISOString() };
  });
}
