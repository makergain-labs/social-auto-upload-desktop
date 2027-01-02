import { useSyncExternalStore } from "react";
import { toBeijingParts } from "@/lib/beijingTime";

export interface CheckProgress {
  done: number;
  total: number;
}

let progress: CheckProgress | null = null;
const listeners = new Set<() => void>();

/** 批量检测的进度，由本机服务的事件更新。 */
export function setAccountsCheckProgress(next: CheckProgress | null): void {
  progress = next;
  listeners.forEach((fn) => fn());
}

export function useAccountsCheckProgress(): CheckProgress | null {
  return useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    () => progress,
  );
}

export function summarizeAccountChecks(items: Array<{ ok: boolean; inconclusive: boolean }>): {
  text: string;
  allOk: boolean;
} {
  const ok = items.filter((item) => item.ok).length;
  const unclear = items.filter((item) => !item.ok && item.inconclusive).length;
  const expired = items.length - ok - unclear;
  const parts = [`已登录 ${ok} 个`];
  if (expired > 0) parts.push(`需要登录 ${expired} 个`);
  if (unclear > 0) parts.push(`没查清 ${unclear} 个（网页没打开或账号正在使用，可以稍后再试）`);
  return { text: `检测完成：共 ${items.length} 个账号，${parts.join("，")}。`, allOk: ok === items.length };
}

/** 账号页上的一行说明：自动检测一直开着，最近一次是什么时候。 */
export function describeAutoCheck(
  accounts: Array<{ last_checked_at?: string | null }>,
  now = new Date().toISOString(),
): string {
  const latest = accounts
    .map((acc) => acc.last_checked_at ?? "")
    .filter((iso) => !Number.isNaN(Date.parse(iso)))
    .sort((a, b) => Date.parse(a) - Date.parse(b))
    .at(-1);
  if (!latest) return "账号登录每天自动检测";
  const at = toBeijingParts(latest);
  const day = at.date === toBeijingParts(now).date ? "今天" : at.date.slice(5).replace("-", "月") + "日";
  return `账号登录每天自动检测，最近一次：${day} ${at.hour}:${at.minute}`;
}
