import { useEffect, useSyncExternalStore } from "react";
import { sauApi } from "@/lib/api";

/** 存在本机服务里，软件、命令行和 AI 助手投稿都按它来。 */
const KEY = "publish.show_window";

let current: boolean | null = null;
let loading: Promise<void> | null = null;
const listeners = new Set<() => void>();

function set(next: boolean) {
  current = next;
  listeners.forEach((fn) => fn());
}

function load() {
  loading ??= sauApi
    .getKv<boolean>(KEY)
    .then((item) => {
      if (current === null) set(item?.value === true);
    })
    .catch(() => undefined)
    .finally(() => {
      loading = null;
    });
}

export async function saveShowPublishWindow(next: boolean): Promise<void> {
  const before = current;
  set(next);
  try {
    await sauApi.setKv(KEY, next);
  } catch (err) {
    set(before ?? false);
    throw err;
  }
}

/** 自动发布时要不要把窗口显示在前面。还没读到时是 null。 */
export function useShowPublishWindow(): boolean | null {
  const value = useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    () => current,
  );
  useEffect(() => {
    if (current === null) load();
  }, []);
  return value;
}
