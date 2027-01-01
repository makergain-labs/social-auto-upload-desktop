import { useEffect, useMemo, useState } from "react";
import { Check, Plus, Search } from "lucide-react";
import { AccountAvatar, PlatformIcon, getGroupColor } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  CONTENT_TYPE_LABELS,
  getPlatformDisabledReason,
  isPlatformSelectable,
  PLATFORM_LABELS,
  type Account,
  type AccountGroup,
  type ContentType,
  type PlatformPolicyItem,
} from "@/lib/api";
import { groupAccountsOnPlatform, matchesPlatform, type PlatformFilter } from "@/lib/accountFilter";

export function AccountPickerDialog({
  open,
  onClose,
  accounts,
  groups,
  policies,
  contentType,
  selectedIds,
  onCommit,
  onOpenAddAccount,
  supportsContentType,
}: {
  open: boolean;
  onClose: () => void;
  accounts: Account[];
  groups: AccountGroup[];
  policies: Record<string, PlatformPolicyItem>;
  contentType: ContentType;
  selectedIds: string[];
  onCommit: (nextIds: string[]) => void;
  onOpenAddAccount?: () => void;
  supportsContentType: (platform: string, ct: ContentType) => boolean;
}) {
  const [tempIds, setTempIds] = useState<Set<string>>(() => new Set(selectedIds));
  const [search, setSearch] = useState("");
  const [platform, setPlatform] = useState<PlatformFilter>(null);

  useEffect(() => {
    if (open) {
      setTempIds(new Set(selectedIds));
      setSearch("");
      setPlatform(null);
    }
  }, [open, selectedIds]);

  const canSelectAccount = (acc: Account) =>
    isPlatformSelectable(acc.platform, policies) && supportsContentType(acc.platform, contentType);

  // Same platform side by side, so several accounts of one platform are easy to compare.
  const visibleAccounts = useMemo(() => {
    const q = search.trim().toLowerCase();
    return accounts
      .filter((acc) => {
        if (!matchesPlatform(acc, platform)) return false;
        if (!q) return true;
        const names = (acc.groups ?? []).map((g) => g.name).join(" ");
        const label = PLATFORM_LABELS[acc.platform] ?? acc.platform;
        return `${acc.display_name} ${acc.platform_nickname ?? ""} ${label} ${acc.platform} ${names} ${acc.notes ?? ""}`
          .toLowerCase()
          .includes(q);
      })
      .sort((a, b) => a.platform.localeCompare(b.platform));
  }, [accounts, platform, search]);

  const toggleOne = (acc: Account) => {
    if (!canSelectAccount(acc)) return;
    setTempIds((prev) => {
      const next = new Set(prev);
      if (next.has(acc.id)) next.delete(acc.id);
      else next.add(acc.id);
      return next;
    });
  };

  const groupMembers = (group: AccountGroup) =>
    groupAccountsOnPlatform(accounts, group, platform).filter(canSelectAccount);

  /** Selects all of them, or clears them when all are already selected. */
  const toggleMany = (members: Account[]) => {
    setTempIds((prev) => {
      const allIn = members.every((a) => prev.has(a.id));
      const next = new Set(prev);
      members.forEach((a) => (allIn ? next.delete(a.id) : next.add(a.id)));
      return next;
    });
  };

  const renderCard = (acc: Account) => {
    const selectable = isPlatformSelectable(acc.platform, policies);
    const supported = supportsContentType(acc.platform, contentType);
    const canSelect = selectable && supported;
    const checked = canSelect && tempIds.has(acc.id);
    const disabledReason = !selectable ? getPlatformDisabledReason(acc.platform, policies) : undefined;

    return (
      <button
        key={acc.id}
        type="button"
        disabled={!canSelect}
        title={disabledReason || acc.notes || undefined}
        onClick={() => toggleOne(acc)}
        className={`flex items-center justify-between gap-2.5 rounded-xl border p-2.5 text-left transition-colors ${
          !canSelect
            ? "cursor-not-allowed border-border/60 bg-muted/40 opacity-55"
            : checked
              ? "border-primary bg-primary/5 ring-1 ring-primary/30"
              : "border-border bg-card hover:border-foreground/25 hover:bg-surface-subtle/60"
        }`}
      >
        <div className="flex min-w-0 flex-1 items-center gap-2.5">
          <AccountAvatar account={acc} size="md" showPlatformBadge={false} showStatusDot />
          <div className="min-w-0 flex-1">
            <div className="truncate text-xs font-semibold text-foreground" title={acc.display_name}>
              {acc.display_name}
            </div>
            <div className="mt-0.5 flex min-w-0 items-center gap-1 text-[11px] text-muted-foreground">
              <PlatformIcon platform={acc.platform} size="xs" />
              <span className="truncate">
                {PLATFORM_LABELS[acc.platform] ?? acc.platform}
                {acc.notes ? ` · ${acc.notes}` : ""}
              </span>
              {canSelect && acc.health_status === "auth_required" ? (
                <>
                  <span className="text-border">·</span>
                  <span className="shrink-0 text-amber-700 dark:text-amber-300">需重登</span>
                </>
              ) : canSelect && acc.health_status !== "ok" ? (
                <>
                  <span className="text-border">·</span>
                  <span className="shrink-0 text-muted-foreground">待登录</span>
                </>
              ) : null}
            </div>
            {(!selectable || !supported) && (
              <div className="mt-1 flex flex-wrap items-center gap-1.5">
                {!selectable ? (
                  <Badge variant="warning" className="px-1.5 py-0 text-[10px]">
                    暂不支持投稿
                  </Badge>
                ) : (
                  <Badge variant="outline" className="px-1.5 py-0 text-[10px]">
                    还不能发{CONTENT_TYPE_LABELS[contentType]}
                  </Badge>
                )}
              </div>
            )}
          </div>
        </div>
        <span
          className={`flex h-4.5 w-4.5 shrink-0 items-center justify-center rounded border text-[10px] ${
            checked
              ? "border-primary bg-primary text-primary-foreground"
              : "border-border bg-background text-transparent"
          }`}
        >
          <Check className="h-3 w-3" />
        </span>
      </button>
    );
  };

  const eligibleVisible = visibleAccounts.filter(canSelectAccount);
  const quickPicks: Array<{ key: string; label: string; members: Account[]; color?: string }> = [
    { key: "all", label: search.trim() ? "全选搜到的" : "全选", members: eligibleVisible },
    ...groups.map((g) => ({ key: g.id, label: g.name, members: groupMembers(g), color: getGroupColor(g.id) })),
  ].filter((p) => p.members.length > 0);
  const platformOptions = Array.from(new Set(accounts.filter(canSelectAccount).map((a) => a.platform))).sort(
    (a, b) => a.localeCompare(b),
  );
  const visibleIds = new Set(visibleAccounts.map((a) => a.id));
  const hiddenSelectedCount = accounts.filter((a) => tempIds.has(a.id) && !visibleIds.has(a.id)).length;

  return (
    <Dialog open={open} onClose={onClose} title="发到哪些账号？" maxWidthClass="max-w-3xl">
      <div className="flex flex-col gap-3">
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="搜索账号或平台"
            aria-label="搜索账号或平台"
            className="h-9 pl-8 text-xs"
          />
        </div>

        {platformOptions.length > 1 && (
          <div
            role="group"
            aria-label="只看哪个平台"
            className="flex max-h-20 flex-wrap items-center gap-1 overflow-y-auto"
          >
            {[null, ...platformOptions].map((key) => (
              <button
                key={key ?? "all"}
                type="button"
                aria-pressed={platform === key}
                onClick={() => setPlatform(key)}
                className={`inline-flex h-7 items-center gap-1.5 rounded-md px-2 text-xs transition-colors ${
                  platform === key
                    ? "bg-secondary font-medium text-foreground"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                {key && <PlatformIcon platform={key} size="xs" />}
                {key ? (PLATFORM_LABELS[key] ?? key) : "所有平台"}
              </button>
            ))}
          </div>
        )}

        {quickPicks.length > 0 && (
          <div className="flex max-h-20 flex-wrap items-center gap-1.5 overflow-y-auto">
            {quickPicks.map((p) => {
              const allIn = p.members.every((a) => tempIds.has(a.id));
              return (
                <button
                  key={p.key}
                  type="button"
                  aria-pressed={allIn}
                  onClick={() => toggleMany(p.members)}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                    allIn
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-card hover:border-foreground/30"
                  }`}
                >
                  {p.color && <span className="h-2 w-2 rounded-full" style={{ backgroundColor: p.color }} />}
                  {p.label}
                  <span className={`tabular-nums ${allIn ? "opacity-85" : "text-muted-foreground"}`}>
                    {p.members.length}
                  </span>
                </button>
              );
            })}
          </div>
        )}

        <div className="max-h-[min(52vh,520px)] min-h-32 overflow-y-auto overscroll-contain p-0.5">
          {visibleAccounts.length === 0 ? (
            <div className="rounded-xl border border-dashed border-border py-10 text-center text-xs text-muted-foreground">
              {accounts.length === 0 ? "还没有账号，先去添加一个。" : "没有找到，换个词试试。"}
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {visibleAccounts.map(renderCard)}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="font-semibold tabular-nums">已选 {tempIds.size} 个</span>
            {hiddenSelectedCount > 0 && (
              <span className="tabular-nums text-muted-foreground">其中 {hiddenSelectedCount} 个没显示在上面</span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {tempIds.size > 0 && (
              <Button type="button" variant="ghost" size="sm" onClick={() => setTempIds(new Set())}>
                清空
              </Button>
            )}
            {onOpenAddAccount && (
              <Button type="button" variant="outline" size="sm" onClick={onOpenAddAccount}>
                <Plus className="h-3.5 w-3.5" />
                添加账号
              </Button>
            )}
            <Button
              type="button"
              size="sm"
              onClick={() => {
                onCommit(Array.from(tempIds));
                onClose();
              }}
            >
              选好了
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  );
}
