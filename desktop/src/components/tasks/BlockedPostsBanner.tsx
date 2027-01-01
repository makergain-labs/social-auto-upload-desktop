import { useState } from "react";
import { AppWindow, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PLATFORM_LABELS, sauApi, type BlockedPost } from "@/lib/api";
import { blockedNotices } from "@/lib/blockedPosts";

/** 账号后台窗口开着时，这个账号的投稿发不出去。提醒用户，不自己关，免得丢掉没保存的内容。 */
export function BlockedPostsBanner({ posts, onChanged }: { posts: BlockedPost[]; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [failure, setFailure] = useState("");

  const run = async (accountId: string, action: (id: string) => Promise<unknown>) => {
    setBusy(accountId);
    setFailure("");
    try {
      await action(accountId);
    } catch (err) {
      setFailure(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
      onChanged();
    }
  };

  return blockedNotices(posts, (p) => PLATFORM_LABELS[p] ?? p).map((n) => (
    <div
      key={n.accountId}
      role="status"
      className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-300/70 bg-amber-50/70 px-4 py-3 text-sm text-amber-950 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100"
    >
      <div>
        <div className="font-medium">{n.title}</div>
        <div className="mt-0.5 text-xs opacity-80">{failure || n.detail}</div>
      </div>
      <div className="flex gap-2">
        <Button
          size="sm"
          variant="outline"
          disabled={busy !== null}
          onClick={() => void run(n.accountId, sauApi.focusAccountBrowser)}
        >
          <AppWindow className="h-3.5 w-3.5" />
          去看窗口
        </Button>
        <Button
          size="sm"
          disabled={busy !== null}
          onClick={() => void run(n.accountId, sauApi.closeAccountBrowser)}
        >
          <X className="h-3.5 w-3.5" />
          {n.overdue ? "关掉并投稿" : "现在关掉"}
        </Button>
      </div>
    </div>
  ));
}
