import type { BlockedPost } from "@/lib/api/types";
import { formatBeijingDisplay } from "@/lib/beijingTime";

export interface BlockedNotice {
  accountId: string;
  platform: string;
  posts: BlockedPost[];
  overdue: boolean;
  title: string;
  detail: string;
}

const clock = (iso: string) => formatBeijingDisplay(iso).slice(11, 16);

/** 每个开着后台窗口的账号一条提醒。 */
export function blockedNotices(posts: BlockedPost[], label: (platform: string) => string): BlockedNotice[] {
  const byAccount = new Map<string, BlockedPost[]>();
  for (const post of posts) byAccount.set(post.account_id, [...(byAccount.get(post.account_id) ?? []), post]);
  return [...byAccount].map(([accountId, mine]) => {
    const waiting = mine.filter((p) => p.overdue);
    const overdue = waiting.length > 0;
    const shown = overdue ? waiting : mine;
    // 英文平台名和中文之间空一格
    const name = label(mine[0].platform).replace(/([A-Za-z])$/, "$1 ");
    const save = "窗口里没保存的内容请先保存。";
    if (!overdue) {
      const first = shown.map((p) => p.scheduled_at ?? "").sort()[0];
      return {
        accountId,
        platform: mine[0].platform,
        posts: shown,
        overdue,
        title: `${name}的后台窗口还开着`,
        detail: `${first ? clock(first) : "马上"} 有 ${shown.length} 条投稿要用这个账号，窗口不关就发不出去。${save}`,
      };
    }
    const deadline = shown
      .map((p) => p.deadline)
      .filter((d): d is string => d !== null)
      .sort()[0];
    const until = deadline ? `最晚等到 ${formatBeijingDisplay(deadline).slice(5, 16).replace("-", "/")}。` : "";
    return {
      accountId,
      platform: mine[0].platform,
      posts: shown,
      overdue,
      title: `${shown.length} 条投稿在等${/^[A-Za-z]/.test(name) ? " " : ""}${name}的后台窗口关掉`,
      detail: `关掉后自动开始。${until}${save}`,
    };
  });
}
