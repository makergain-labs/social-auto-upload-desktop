import { cn } from "@/lib/utils";

export type WorkspaceTab = "accounts" | "groups";
export type AccountLayoutMode = "card" | "list";

export const LAYOUT_STORAGE_KEY = "sau_accounts_layout_mode";
export const GROUP_BY_PLATFORM_STORAGE_KEY = "sau_accounts_group_by_platform";

export function readInitialLayoutMode(): AccountLayoutMode {
  try {
    return localStorage.getItem(LAYOUT_STORAGE_KEY) === "list" ? "list" : "card";
  } catch {
    return "card";
  }
}

export function readInitialGroupByPlatform(): boolean {
  try {
    return localStorage.getItem(GROUP_BY_PLATFORM_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

export function healthLabel(status: string): string {
  if (status === "ok") return "已登录";
  if (status === "auth_required") return "需重登";
  return "待登录";
}

export function StatusPill({ status }: { status: string }) {
  const dotClass =
    status === "ok"
      ? "bg-emerald-500"
      : status === "auth_required"
        ? "bg-amber-500"
        : "bg-zinc-400";
  const pillClass =
    status === "ok"
      ? "border-emerald-200/80 bg-emerald-50/70 text-emerald-700 dark:border-emerald-900/80 dark:bg-emerald-950/40 dark:text-emerald-300"
      : status === "auth_required"
        ? "border-amber-300/90 bg-amber-50/80 text-amber-800 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-300"
        : "border-border bg-muted/50 text-muted-foreground";
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium leading-none",
        pillClass,
      )}
    >
      <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", dotClass)} />
      <span>{healthLabel(status)}</span>
    </span>
  );
}

export function toggleId(list: string[], id: string): string[] {
  return list.includes(id) ? list.filter((x) => x !== id) : [...list, id];
}
