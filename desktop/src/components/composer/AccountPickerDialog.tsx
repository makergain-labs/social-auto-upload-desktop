import { useEffect, useMemo, useState } from "react";
import { Check, LayoutGrid, Layers, Plus, Search } from "lucide-react";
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
  onOpenAddAccount: () => void;
  supportsContentType: (platform: string, ct: ContentType) => boolean;
}) {
  const [tempIds, setTempIds] = useState<Set<string>>(() => new Set(selectedIds));
  const [groupFilter, setGroupFilter] = useState<string>("all");
  const [platformFilter, setPlatformFilter] = useState<string>("all");
  const [search, setSearch] = useState("");
  const [onlyReady, setOnlyReady] = useState(false);
  const [viewMode, setViewMode] = useState<"grouped" | "grid">("grouped");

  useEffect(() => {
    if (open) {
      setTempIds(new Set(selectedIds));
    }
  }, [open, selectedIds]);

  const canSelectAccount = (acc: Account) =>
    isPlatformSelectable(acc.platform, policies) && supportsContentType(acc.platform, contentType);

  const platformOrder = useMemo(() => {
    const present = Array.from(new Set(accounts.map((a) => a.platform)));
    return present.sort((a, b) => a.localeCompare(b));
  }, [accounts]);

  const visibleAccounts = useMemo(() => {
    const q = search.trim().toLowerCase();
    return accounts.filter((acc) => {
      if (groupFilter === "selected" && !tempIds.has(acc.id)) return false;
      if (groupFilter === "attention" && acc.health_status === "ok") return false;
      if (groupFilter === "ungrouped" && (acc.group_ids?.length ?? 0) > 0) return false;
      if (
        !["all", "selected", "attention", "ungrouped"].includes(groupFilter) &&
        !(acc.group_ids ?? []).includes(groupFilter)
      ) {
        return false;
      }
      if (platformFilter !== "all" && acc.platform !== platformFilter) return false;
      if (onlyReady && acc.health_status !== "ok") return false;
      if (q) {
        const gNames = (acc.groups ?? []).map((g) => g.name).join(" ");
        const pLabel = PLATFORM_LABELS[acc.platform] ?? acc.platform;
        const hay = `${acc.display_name} ${acc.platform_nickname ?? ""} ${pLabel} ${acc.platform} ${gNames} ${acc.notes ?? ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [accounts, groupFilter, onlyReady, platformFilter, search, tempIds]);

  const groupedByPlatform = useMemo(() => {
    const map: Record<string, Account[]> = {};
    for (const acc of visibleAccounts) {
      (map[acc.platform] ||= []).push(acc);
    }
    return map;
  }, [visibleAccounts]);

  const toggleOne = (acc: Account) => {
    if (!canSelectAccount(acc)) return;
    setTempIds((prev) => {
      const next = new Set(prev);
      if (next.has(acc.id)) next.delete(acc.id);
      else next.add(acc.id);
      return next;
    });
  };

  const toggleGroupAll = (group: AccountGroup) => {
    const eligible = accounts.filter(
      (a) => (group.account_ids ?? []).includes(a.id) && canSelectAccount(a) && !(group.excluded_platforms ?? []).includes(a.platform),
    );
    if (eligible.length === 0) return;
    setTempIds((prev) => {
      const allIn = eligible.every((a) => prev.has(a.id));
      const next = new Set(prev);
      eligible.forEach((a) => {
        if (allIn) next.delete(a.id);
        else next.add(a.id);
      });
      return next;
    });
  };

  const togglePlatformSection = (plat: string) => {
    const eligible = (groupedByPlatform[plat] ?? []).filter(canSelectAccount);
    if (eligible.length === 0) return;
    setTempIds((prev) => {
      const allIn = eligible.every((a) => prev.has(a.id));
      const next = new Set(prev);
      eligible.forEach((a) => {
        if (allIn) next.delete(a.id);
        else next.add(a.id);
      });
      return next;
    });
  };

  const setVisibleSelection = (select: boolean) => {
    const eligible = visibleAccounts.filter(canSelectAccount);
    setTempIds((prev) => {
      const next = new Set(prev);
      eligible.forEach((a) => {
        if (select) next.add(a.id);
        else next.delete(a.id);
      });
      return next;
    });
  };

  const keepOnlyReady = () => {
    setTempIds((prev) => {
      const next = new Set<string>();
      prev.forEach((id) => {
        const a = accounts.find((x) => x.id === id);
        if (a && a.health_status === "ok" && canSelectAccount(a)) next.add(id);
      });
      return next;
    });
  };

  const selectedPlatformCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    tempIds.forEach((id) => {
      const a = accounts.find((x) => x.id === id);
      if (a) counts[a.platform] = (counts[a.platform] || 0) + 1;
    });
    return counts;
  }, [accounts, tempIds]);

  const ungroupedCount = useMemo(
    () => accounts.filter((a) => (a.group_ids?.length ?? 0) === 0).length,
    [accounts],
  );
  const attentionCount = useMemo(
    () => accounts.filter((a) => a.health_status !== "ok").length,
    [accounts],
  );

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
                    风控停用
                  </Badge>
                ) : (
                  <Badge variant="outline" className="px-1.5 py-0 text-[10px]">
                    不支持{CONTENT_TYPE_LABELS[contentType]}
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

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`选择目标账号（共 ${accounts.length} 个）`}
      description="左侧按分组筛选或整组勾选，顶部按平台与状态秒搜，确认后在三栏工作台逐号精修与预览。"
      maxWidthClass="max-w-5xl"
    >
      <div className="flex flex-col gap-3">
        <div className="grid h-[clamp(280px,62vh,680px)] grid-cols-1 grid-rows-[auto_minmax(0,1fr)] overflow-hidden rounded-xl border border-border md:grid-cols-[216px_minmax(0,1fr)] md:grid-rows-[minmax(0,1fr)]">
          {/* Left group tree */}
          <div className="flex min-h-0 gap-1 overflow-x-auto border-b border-border bg-surface-subtle/50 p-2.5 md:flex-col md:overflow-x-hidden md:overflow-y-auto md:overscroll-contain md:border-b-0 md:border-r">
            {[
              { id: "all", label: "全部账号", count: accounts.length },
              { id: "selected", label: "仅看已选", count: tempIds.size },
              { id: "attention", label: "需重登 / 待登录", count: attentionCount },
            ].map((item) => {
              const active = groupFilter === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setGroupFilter(item.id)}
                  className={`flex shrink-0 items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors md:w-full ${
                    active
                      ? "bg-primary text-primary-foreground"
                      : "text-foreground hover:bg-accent"
                  }`}
                >
                  <span className="truncate">{item.label}</span>
                  <span className={`tabular-nums ${active ? "opacity-90" : "text-muted-foreground"}`}>
                    {item.count}
                  </span>
                </button>
              );
            })}

            {groups.length > 0 && (
              <>
                <div className="my-1.5 hidden border-t border-border md:block" />
                <div className="hidden px-2 pb-0.5 text-[11px] font-medium text-muted-foreground md:block">
                  账号分组（勾选整组）
                </div>
                {groups.map((g) => {
                  const members = accounts.filter(
                    (a) =>
                      (g.account_ids ?? []).includes(a.id) &&
                      canSelectAccount(a) &&
                      !(g.excluded_platforms ?? []).includes(a.platform),
                  );
                  const selCount = members.filter((a) => tempIds.has(a.id)).length;
                  const allChecked = members.length > 0 && selCount === members.length;
                  const active = groupFilter === g.id;
                  return (
                    <div
                      key={g.id}
                      className={`flex shrink-0 items-center gap-1.5 rounded-lg px-2 py-1.5 md:w-full ${
                        active ? "bg-accent" : "hover:bg-accent/60"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={allChecked}
                        disabled={members.length === 0}
                        aria-label={`全选分组 ${g.name}`}
                        onChange={() => toggleGroupAll(g)}
                        className="h-3.5 w-3.5 shrink-0 cursor-pointer accent-primary"
                      />
                      <button
                        type="button"
                        onClick={() => setGroupFilter(g.id)}
                        className="flex min-w-0 flex-1 items-center justify-between gap-2 text-left text-xs"
                      >
                        <span className="flex min-w-0 items-center gap-1.5">
                          <span
                            className="h-2 w-2 shrink-0 rounded-full"
                            style={{ backgroundColor: getGroupColor(g.id) }}
                          />
                          <span className="truncate font-medium">{g.name}</span>
                        </span>
                        <span className="shrink-0 tabular-nums text-muted-foreground">
                          {selCount}/{members.length}
                        </span>
                      </button>
                    </div>
                  );
                })}
              </>
            )}

            {ungroupedCount > 0 && (
              <button
                type="button"
                onClick={() => setGroupFilter("ungrouped")}
                className={`flex shrink-0 items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors md:w-full ${
                  groupFilter === "ungrouped"
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:bg-accent hover:text-foreground"
                }`}
              >
                <span>未分组</span>
                <span className="tabular-nums">{ungroupedCount}</span>
              </button>
            )}
          </div>

          {/* Right search + platform filter + grid */}
          <div className="flex min-h-0 flex-col bg-background">
            <div className="shrink-0 space-y-2 border-b border-border p-3">
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative min-w-[180px] flex-1">
                  <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    placeholder="搜索账号名、平台、分组或备注..."
                    className="h-8 pl-8 text-xs"
                  />
                </div>
                <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-border bg-card px-2.5 py-1.5 text-xs">
                  <input
                    type="checkbox"
                    checked={onlyReady}
                    onChange={(e) => setOnlyReady(e.target.checked)}
                    className="h-3.5 w-3.5 accent-primary"
                  />
                  仅看已登录
                </label>
                <div className="inline-flex rounded-lg border border-border bg-card p-0.5 text-xs">
                  <button
                    type="button"
                    onClick={() => setViewMode("grouped")}
                    className={`inline-flex items-center gap-1 rounded-md px-2 py-1 ${
                      viewMode === "grouped" ? "bg-primary text-primary-foreground" : "text-muted-foreground"
                    }`}
                  >
                    <Layers className="h-3 w-3" />
                    按平台
                  </button>
                  <button
                    type="button"
                    onClick={() => setViewMode("grid")}
                    className={`inline-flex items-center gap-1 rounded-md px-2 py-1 ${
                      viewMode === "grid" ? "bg-primary text-primary-foreground" : "text-muted-foreground"
                    }`}
                  >
                    <LayoutGrid className="h-3 w-3" />
                    网格
                  </button>
                </div>
                <button
                  type="button"
                  onClick={() => setVisibleSelection(true)}
                  className="rounded-lg border border-border bg-card px-2 py-1.5 text-xs font-medium hover:bg-accent"
                >
                  全选当前
                </button>
                <button
                  type="button"
                  onClick={() => setVisibleSelection(false)}
                  className="rounded-lg border border-border bg-card px-2 py-1.5 text-xs text-muted-foreground hover:text-foreground"
                >
                  取消当前
                </button>
              </div>

              <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
                <button
                  type="button"
                  onClick={() => setPlatformFilter("all")}
                  className={`shrink-0 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
                    platformFilter === "all"
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-card text-foreground hover:border-foreground/30"
                  }`}
                >
                  全部平台 ({accounts.length})
                </button>
                {platformOrder.map((pk) => {
                  const cnt = accounts.filter((a) => a.platform === pk).length;
                  const active = platformFilter === pk;
                  return (
                    <button
                      key={pk}
                      type="button"
                      onClick={() => setPlatformFilter(pk)}
                      className={`inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium transition-colors ${
                        active
                          ? "border-primary bg-primary text-primary-foreground"
                          : "border-border bg-card text-foreground hover:border-foreground/30"
                      }`}
                    >
                      <PlatformIcon platform={pk} size="xs" />
                      <span>{PLATFORM_LABELS[pk] ?? pk}</span>
                      <span className={active ? "opacity-85" : "text-muted-foreground"}>{cnt}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain p-3">
              {visibleAccounts.length === 0 ? (
                <div className="rounded-xl border border-dashed border-border py-10 text-center text-xs text-muted-foreground">
                  没有符合条件的账号，试试清空搜索词或切换分组。
                </div>
              ) : viewMode === "grid" ? (
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {visibleAccounts.map(renderCard)}
                </div>
              ) : (
                platformOrder
                  .filter((pk) => (groupedByPlatform[pk]?.length ?? 0) > 0)
                  .map((pk) => {
                    const list = groupedByPlatform[pk];
                    const eligible = list.filter(canSelectAccount);
                    const selCnt = eligible.filter((a) => tempIds.has(a.id)).length;
                    const allIn = eligible.length > 0 && selCnt === eligible.length;
                    return (
                      <div key={pk} className="space-y-2">
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2 text-xs font-semibold">
                            <PlatformIcon platform={pk} size="xs" />
                            <span>{PLATFORM_LABELS[pk] ?? pk}</span>
                            <span className="font-normal tabular-nums text-muted-foreground">
                              {selCnt}/{eligible.length}
                            </span>
                          </div>
                          {eligible.length > 0 && (
                            <button
                              type="button"
                              onClick={() => togglePlatformSection(pk)}
                              className="rounded-md border border-border bg-card px-2 py-0.5 text-[11px] font-medium hover:bg-accent"
                            >
                              {allIn ? "取消本平台" : "全选本平台"}
                            </button>
                          )}
                        </div>
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                          {list.map(renderCard)}
                        </div>
                      </div>
                    );
                  })
              )}
            </div>
          </div>
        </div>

        {/* Footer */}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="font-semibold tabular-nums">已选 {tempIds.size} 个</span>
            {Object.entries(selectedPlatformCounts).map(([pk, cnt]) => (
              <span
                key={pk}
                className="inline-flex items-center gap-1 rounded bg-secondary px-1.5 py-0.5 text-[11px] tabular-nums"
              >
                <PlatformIcon platform={pk} size="xs" />
                {cnt}
              </span>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" variant="ghost" size="sm" onClick={onOpenAddAccount}>
              <Plus className="h-3.5 w-3.5" />
              添加并登录
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={keepOnlyReady}>
              仅留已登录
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={() => setTempIds(new Set())}>
              清空
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              取消
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={() => {
                onCommit(Array.from(tempIds));
                onClose();
              }}
            >
              确认选择 ({tempIds.size})
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  );
}
