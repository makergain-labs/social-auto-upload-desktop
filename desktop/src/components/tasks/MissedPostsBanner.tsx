import { useMemo, useState } from "react";
import {
  CalendarClock,
  Send,
} from "lucide-react";
import { PlatformIcon } from "@/components/PlatformIcon";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { sauApi, type PublishBatch } from "@/lib/api";
import { formatBeijingDisplay } from "@/lib/beijingTime";
import { findMissedPosts, type MissedPost } from "@/lib/missedPosts";

const shortTime = (iso: string) => formatBeijingDisplay(iso).slice(5).replace("-", "/");

export function MissedPostsBanner({ batches, onDone }: { batches: PublishBatch[]; onDone: () => void }) {
  const missed = useMemo(() => findMissedPosts(batches), [batches]);
  // Kept while the dialog is open, so the list does not change under the user's hand.
  const [open, setOpen] = useState<MissedPost[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [askNow, setAskNow] = useState(false);

  const start = () => {
    setFailure("");
    setAskNow(false);
    setOpen(findMissedPosts(batches));
  };

  const send = async (mode: "later" | "now") => {
    if (!open) return;
    setBusy(true);
    const left: MissedPost[] = [];
    let reason = "";
    for (const post of open) {
      const jobs = [];
      for (const job of post.jobs) {
        try {
          await sauApi.rescheduleJob(
            job.id,
            mode === "now"
              ? { scheduled_at: null, publish_mode: "automatic" }
              : { scheduled_at: post.newTime, publish_mode: "scheduled" },
          );
        } catch (err) {
          jobs.push(job);
          reason = err instanceof Error ? err.message : String(err);
        }
      }
      if (jobs.length > 0) left.push({ ...post, jobs });
    }
    setBusy(false);
    setAskNow(false);
    onDone();
    setFailure(left.length > 0 ? `下面这些没改成：${reason}` : "");
    setOpen(left.length > 0 ? left : null);
  };

  return (
    <>
      {missed.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-300/70 bg-amber-50/70 px-4 py-3 text-sm text-amber-950 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100">
          <span className="flex items-center gap-2">
            <CalendarClock className="h-4 w-4 shrink-0" />
            有 {missed.length} 条投稿到点时软件没开着，没有发出去
          </span>
          <Button size="sm" onClick={start}>
            重新安排
          </Button>
        </div>
      )}
      <Dialog
        open={open !== null}
        hideCloseButton={busy}
        onClose={() => {
          if (!busy) setOpen(null);
        }}
        title="重新安排这些投稿"
        description="还是原来的钟点，往后排到有空的那天。都是北京时间。"
      >
        <div className="space-y-4">
          {failure && <p className="text-xs text-rose-700 dark:text-rose-300">{failure}</p>}
          <ul className="max-h-[45vh] divide-y divide-border overflow-y-auto rounded-xl border border-border">
            {open?.map((post) => (
              <li key={`${post.batch.id}-${post.missedAt}`} className="flex items-center gap-3 px-3.5 py-3">
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium">{post.batch.title_hint || "没有标题"}</div>
                  <div className="mt-1 flex items-center gap-1">
                    {[...new Set(post.jobs.map((j) => j.platform))].map((platform) => (
                      <PlatformIcon key={platform} platform={platform} size="xs" />
                    ))}
                  </div>
                </div>
                <div className="shrink-0 text-right text-xs tabular-nums">
                  <div className="text-muted-foreground line-through">{shortTime(post.missedAt)}</div>
                  <div className="mt-0.5 font-medium">{shortTime(post.newTime)}</div>
                </div>
              </li>
            ))}
          </ul>
          {askNow ? (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <span className="text-sm">这 {open?.length} 条马上公开发布，确定吗？</span>
              <div className="flex gap-2">
                <Button variant="outline" disabled={busy} onClick={() => setAskNow(false)}>
                  返回
                </Button>
                <Button disabled={busy} onClick={() => void send("now")}>
                  <Send className="h-4 w-4" />
                  确定，马上发
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex justify-end gap-2">
              <Button variant="outline" disabled={busy} onClick={() => setAskNow(true)}>
                <Send className="h-4 w-4" />
                现在就发
              </Button>
              <Button disabled={busy} onClick={() => void send("later")}>
                <CalendarClock className="h-4 w-4" />
                {busy ? "正在改…" : "按新时间发"}
              </Button>
            </div>
          )}
        </div>
      </Dialog>
    </>
  );
}
