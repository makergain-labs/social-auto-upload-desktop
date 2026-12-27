import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertCircle,
  AppWindow,
  CheckCircle2,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { AccountIdentity, PlatformIcon } from "@/components/PlatformIcon";
import {
  getAccountDisplayName,
  matchesPlatformOrAccountSearch,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type OpenBrowserItem,
} from "@/lib/api";
import { MOTION_TRANSITIONS, popoverMotionProps } from "@/lib/motion";
import { cn } from "@/lib/utils";

type TabBusyAction = "focus" | "refresh" | "close";

interface FeedbackNotice {
  id: number;
  kind: "success" | "error";
  text: string;
}

export interface OpenBrowsersBarProps {
  openBrowsers: OpenBrowserItem[];
  accounts: Account[];
  onSyncList: () => Promise<void>;
  onNavigateAccounts?: () => void;
}

export function OpenBrowsersBar({
  openBrowsers,
  accounts,
  onSyncList,
  onNavigateAccounts,
}: OpenBrowsersBarProps) {
  const [activeExternalId, setActiveExternalId] = useState<string | null>(null);
  const [tabBusy, setTabBusy] = useState<Record<string, TabBusyAction>>({});
  const [syncing, setSyncing] = useState(false);
  const [closingAll, setClosingAll] = useState(false);
  const [openingId, setOpeningId] = useState<string | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [notice, setNotice] = useState<FeedbackNotice | null>(null);

  const pickerRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const noticeTimerRef = useRef<number | null>(null);
  const noticeSeqRef = useRef(0);

  const accountMap = useMemo(() => {
    const map = new Map<string, Account>();
    for (const acc of accounts) {
      map.set(acc.id, acc);
    }
    return map;
  }, [accounts]);

  const openIdSet = useMemo(
    () => new Set(openBrowsers.map((item) => item.account_id)),
    [openBrowsers],
  );

  useEffect(() => {
    if (openBrowsers.length === 0) {
      setPickerOpen(false);
    }
    if (activeExternalId && !openIdSet.has(activeExternalId)) {
      setActiveExternalId(openBrowsers[0]?.account_id ?? null);
    }
  }, [activeExternalId, openBrowsers, openIdSet]);

  const showNotice = useCallback((kind: "success" | "error", text: string) => {
    noticeSeqRef.current += 1;
    setNotice({ id: noticeSeqRef.current, kind, text });
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
    }
    noticeTimerRef.current = window.setTimeout(() => {
      noticeTimerRef.current = null;
      setNotice(null);
    }, 3200);
  }, []);

  useEffect(() => {
    return () => {
      if (noticeTimerRef.current !== null) {
        window.clearTimeout(noticeTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (!pickerOpen) return;
    const timer = window.setTimeout(() => {
      searchInputRef.current?.focus();
    }, 30);
    const onPointerDown = (event: MouseEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(event.target as Node)) {
        setPickerOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setPickerOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [pickerOpen]);

  const resolveItemLabel = useCallback(
    (item: { account_id: string; platform: string; display_name?: string }) => {
      const platformLabel = PLATFORM_LABELS[item.platform] ?? item.platform;
      const acc = accountMap.get(item.account_id);
      const accountName = acc
        ? getAccountDisplayName(acc)
        : item.display_name?.trim() || item.account_id;
      return { platformLabel, accountName };
    },
    [accountMap],
  );

  const filteredAccounts = useMemo(() => {
    const matched = accounts.filter((acc) =>
      matchesPlatformOrAccountSearch(query, {
        platform: acc.platform,
        accountName: getAccountDisplayName(acc),
        id: acc.id,
      }),
    );
    return [...matched].sort((a, b) => {
      const aOpen = openIdSet.has(a.id) ? 0 : 1;
      const bOpen = openIdSet.has(b.id) ? 0 : 1;
      if (aOpen !== bOpen) return aOpen - bOpen;
      const aOk = a.health_status === "ok" ? 0 : 1;
      const bOk = b.health_status === "ok" ? 0 : 1;
      if (aOk !== bOk) return aOk - bOk;
      return getAccountDisplayName(a).localeCompare(getAccountDisplayName(b), "zh-CN");
    });
  }, [accounts, openIdSet, query]);

  const setAccountBusy = (accountId: string, action: TabBusyAction | null) => {
    setTabBusy((prev) => {
      if (action === null) {
        if (!(accountId in prev)) return prev;
        const next = { ...prev };
        delete next[accountId];
        return next;
      }
      return { ...prev, [accountId]: action };
    });
  };

  const handleFocus = async (item: OpenBrowserItem) => {
    if (tabBusy[item.account_id]) return;
    setAccountBusy(item.account_id, "focus");
    setActiveExternalId(item.account_id);
    try {
      const res = await sauApi.focusAccountBrowser(item.account_id);
      const { platformLabel, accountName } = resolveItemLabel(item);
      showNotice("success", res.message || `已切换到「${platformLabel} · ${accountName}」窗口`);
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "切换窗口失败，可能已在外部关闭");
      await onSyncList();
    } finally {
      setAccountBusy(item.account_id, null);
    }
  };

  const handleRefreshTab = async (item: OpenBrowserItem) => {
    if (tabBusy[item.account_id]) return;
    setAccountBusy(item.account_id, "refresh");
    try {
      const res = await sauApi.refreshAccountBrowser(item.account_id);
      setActiveExternalId(item.account_id);
      const { platformLabel, accountName } = resolveItemLabel(item);
      showNotice("success", res.message || `已刷新「${platformLabel} · ${accountName}」窗口`);
      await onSyncList();
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "刷新后台窗口失败");
      await onSyncList();
    } finally {
      setAccountBusy(item.account_id, null);
    }
  };

  const handleCloseTab = async (item: OpenBrowserItem) => {
    if (tabBusy[item.account_id]) return;
    setAccountBusy(item.account_id, "close");
    try {
      const res = await sauApi.closeAccountBrowser(item.account_id);
      const { platformLabel, accountName } = resolveItemLabel(item);
      showNotice("success", res.message || `已关闭「${platformLabel} · ${accountName}」并释放账号锁`);
      await onSyncList();
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "关闭后台窗口失败");
      await onSyncList();
    } finally {
      setAccountBusy(item.account_id, null);
    }
  };

  const handleOpenAccount = async (acc: Account) => {
    if (openingId) return;
    setOpeningId(acc.id);
    try {
      const res = await sauApi.openAccountBrowser(acc.id);
      setActiveExternalId(acc.id);
      setPickerOpen(false);
      setQuery("");
      showNotice("success", res.message || `已打开「${getAccountDisplayName(acc)}」后台`);
      await onSyncList();
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "打开平台后台失败");
    } finally {
      setOpeningId(null);
    }
  };

  const handleSyncAll = async () => {
    if (syncing) return;
    setSyncing(true);
    try {
      await onSyncList();
      showNotice("success", "已刷新后台窗口状态");
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "刷新状态失败");
    } finally {
      setSyncing(false);
    }
  };

  const handleCloseAll = async () => {
    if (closingAll || openBrowsers.length === 0) return;
    setClosingAll(true);
    try {
      const res = await sauApi.closeAllAccountBrowsers();
      setActiveExternalId(null);
      showNotice("success", res.message || "已关闭全部后台窗口并释放账号锁");
      await onSyncList();
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "批量关闭失败");
      await onSyncList();
    } finally {
      setClosingAll(false);
    }
  };

  return (
    <AnimatePresence initial={false}>
      {openBrowsers.length > 0 && (
        <motion.div
          key="open-browsers-bar"
          initial={{ opacity: 0, y: -8 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -8, transition: MOTION_TRANSITIONS.exit }}
          transition={MOTION_TRANSITIONS.disclosure}
          className="relative z-30 shrink-0 border-b border-border/75 bg-card/90 backdrop-blur-md"
        >
          <div className="flex h-12 items-center gap-2.5 px-4 sm:px-6">
            <div className="flex shrink-0 items-center gap-1.5 pr-1">
              <AppWindow
                className={cn(
                  "h-4 w-4 shrink-0",
                  openBrowsers.length > 0
                    ? "text-emerald-600 dark:text-emerald-400"
                    : "text-muted-foreground",
                )}
              />
              <span className="hidden text-xs font-semibold text-foreground sm:inline">
                已打开后台
              </span>
              <span
                className={cn(
                  "inline-flex h-5 min-w-[20px] items-center justify-center rounded-full px-1.5 text-[11px] font-semibold tabular-nums transition-colors",
                  openBrowsers.length > 0
                    ? "bg-emerald-500/15 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300"
                    : "bg-muted text-muted-foreground",
                )}
              >
                {openBrowsers.length}
              </span>
            </div>

            <div className="h-4 w-px shrink-0 bg-border/80" />

            <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto py-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
              <AnimatePresence initial={false}>
                {openBrowsers.map((item) => {
                  const { platformLabel, accountName } = resolveItemLabel(item);
                  const busy = tabBusy[item.account_id];
                  const isActive = activeExternalId === item.account_id;
                  return (
                    <motion.div
                      layout="position"
                      initial={{ opacity: 0, scale: 0.94 }}
                      animate={{ opacity: 1, scale: 1 }}
                      exit={{ opacity: 0, scale: 0.94, transition: MOTION_TRANSITIONS.exit }}
                      transition={MOTION_TRANSITIONS.chip}
                      key={item.account_id}
                      title={`${platformLabel} · ${accountName} — 点击将该窗口切到前台`}
                      className={cn(
                        "group flex h-8 shrink-0 items-center gap-1 rounded-xl border pl-2 pr-1 text-xs transition-[background-color,border-color,box-shadow,opacity] duration-150 ease-[var(--ease-apple)]",
                        isActive
                          ? "border-emerald-500/50 bg-emerald-500/12 text-foreground shadow-sm dark:border-emerald-400/45 dark:bg-emerald-500/20"
                          : "border-border/80 bg-background/80 text-foreground hover:border-foreground/25 hover:bg-background",
                        busy && "opacity-75",
                      )}
                    >
                      <button
                        type="button"
                        disabled={Boolean(busy)}
                        onClick={() => void handleFocus(item)}
                        className="flex min-w-0 items-center gap-1.5 py-0.5 text-left outline-none"
                      >
                        <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" />
                        <PlatformIcon platform={item.platform} size="xs" />
                        <span className="font-semibold text-foreground">{platformLabel}</span>
                        <span className="max-w-[96px] truncate text-[11px] text-muted-foreground">
                          {accountName}
                        </span>
                      </button>

                      <button
                        type="button"
                        disabled={Boolean(busy)}
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleRefreshTab(item);
                        }}
                        title="刷新该平台后台"
                        aria-label={`刷新 ${platformLabel} ${accountName}`}
                        className="ml-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:pointer-events-none"
                      >
                        <RefreshCw
                          className={cn(
                            "h-3 w-3",
                            busy === "refresh" && "animate-spin text-emerald-600 dark:text-emerald-400",
                          )}
                        />
                      </button>

                      <button
                        type="button"
                        disabled={Boolean(busy)}
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleCloseTab(item);
                        }}
                        title="关闭该后台窗口并释放账号锁"
                        aria-label={`关闭 ${platformLabel} ${accountName}`}
                        className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-rose-500/15 hover:text-rose-600 dark:hover:text-rose-400 disabled:pointer-events-none"
                      >
                        {busy === "close" ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <X className="h-3 w-3" />
                        )}
                      </button>
                    </motion.div>
                  );
                })}
              </AnimatePresence>
            </div>

            <div className="flex shrink-0 items-center gap-1.5">
              <div ref={pickerRef} className="relative">
                <button
                  type="button"
                  onClick={() => setPickerOpen((prev) => !prev)}
                  className={cn(
                    "inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors",
                    pickerOpen
                      ? "border-primary/50 bg-primary/10 text-primary"
                      : "border-border bg-background text-foreground hover:bg-muted/70",
                  )}
                >
                  <Plus className="h-3.5 w-3.5" />
                  <span>打开后台</span>
                </button>

                <AnimatePresence>
                  {pickerOpen && (
                    <motion.div
                      initial={popoverMotionProps("bottom").initial}
                      animate={popoverMotionProps("bottom").animate}
                      exit={popoverMotionProps("bottom").exit}
                      transition={popoverMotionProps("bottom").transition}
                      style={{ transformOrigin: "top right" }}
                      className="absolute right-0 top-10 z-50 w-80 overflow-hidden rounded-xl border border-border bg-popover text-popover-foreground shadow-xl"
                    >
                      <div className="border-b border-border/70 p-2.5">
                        <div className="relative">
                          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                          <input
                            ref={searchInputRef}
                            type="text"
                            value={query}
                            onChange={(e) => setQuery(e.target.value)}
                            placeholder="搜索平台或账号，如 抖音 / TikTok..."
                            className="h-8 w-full rounded-lg border border-input bg-background pl-8 pr-7 text-xs text-foreground outline-none placeholder:text-muted-foreground focus:border-ring focus:ring-2 focus:ring-ring/20"
                          />
                          {query && (
                            <button
                              type="button"
                              onClick={() => setQuery("")}
                              aria-label="清空搜索"
                              className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                            >
                              <X className="h-3 w-3" />
                            </button>
                          )}
                        </div>
                      </div>

                      <div className="max-h-72 overflow-y-auto p-1.5">
                        {accounts.length === 0 ? (
                          <div className="flex flex-col items-center gap-2 px-3 py-6 text-center text-xs text-muted-foreground">
                            <span>还没有添加任何平台账号</span>
                            {onNavigateAccounts && (
                              <button
                                type="button"
                                onClick={() => {
                                  setPickerOpen(false);
                                  onNavigateAccounts();
                                }}
                                className="rounded-lg border border-border bg-background px-3 py-1 text-xs font-medium text-foreground hover:bg-muted"
                              >
                                前往「账号与分组」
                              </button>
                            )}
                          </div>
                        ) : filteredAccounts.length === 0 ? (
                          <div className="px-3 py-5 text-center text-xs text-muted-foreground">
                            没有匹配的账号，换个关键词试试
                          </div>
                        ) : (
                          filteredAccounts.map((acc) => {
                            const alreadyOpen = openIdSet.has(acc.id);
                            const isOpening = openingId === acc.id;
                            const displayName = getAccountDisplayName(acc);
                            return (
                              <button
                                key={acc.id}
                                type="button"
                                disabled={Boolean(openingId)}
                                onClick={() => void handleOpenAccount(acc)}
                                className="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-2 text-left transition-colors hover:bg-muted/80 disabled:opacity-60"
                              >
                                <AccountIdentity
                                  account={acc}
                                  platform={acc.platform}
                                  displayName={displayName}
                                  size="sm"
                                  showStatusDot
                                  className="min-w-0 flex-1"
                                />
                                <div className="flex shrink-0 items-center gap-1.5">
                                  {isOpening ? (
                                    <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />
                                  ) : alreadyOpen ? (
                                    <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-300">
                                      已打开 · 切换
                                    </span>
                                  ) : acc.health_status === "ok" ? (
                                    <span className="rounded-full bg-muted px-2 py-0.5 text-[10px] font-medium text-muted-foreground">
                                      打开
                                    </span>
                                  ) : (
                                    <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-300">
                                      {acc.health_status === "auth_required" ? "需重登" : "待登录"}
                                    </span>
                                  )}
                                </div>
                              </button>
                            );
                          })
                        )}
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>

              <button
                type="button"
                disabled={syncing}
                onClick={() => void handleSyncAll()}
                title="刷新已打开后台窗口状态"
                aria-label="刷新已打开后台窗口状态"
                className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-border bg-background text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground disabled:opacity-60"
              >
                <RefreshCw className={cn("h-3.5 w-3.5", syncing && "animate-spin")} />
              </button>

              {openBrowsers.length > 0 && (
                <button
                  type="button"
                  disabled={closingAll}
                  onClick={() => void handleCloseAll()}
                  title="关闭全部已打开的平台后台窗口并释放账号锁"
                  className="inline-flex h-8 items-center gap-1 rounded-lg border border-rose-200 bg-rose-50/80 px-2.5 text-xs font-medium text-rose-700 transition-colors hover:bg-rose-100 disabled:opacity-60 dark:border-rose-900/70 dark:bg-rose-950/50 dark:text-rose-300 dark:hover:bg-rose-900/60"
                >
                  {closingAll ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <X className="h-3.5 w-3.5" />
                  )}
                  <span className="hidden md:inline">全部关闭</span>
                </button>
              )}
            </div>
          </div>

          <AnimatePresence>
            {notice && (
              <motion.div
                key={notice.id}
                initial={{ opacity: 0, height: 0 }}
                animate={{ opacity: 1, height: "auto" }}
                exit={{ opacity: 0, height: 0, transition: MOTION_TRANSITIONS.exit }}
                transition={MOTION_TRANSITIONS.disclosure}
                className="overflow-hidden border-t border-border/50"
              >
                <div
                  className={cn(
                    "flex items-center justify-between gap-2 px-4 py-1.5 text-[11px] sm:px-6",
                    notice.kind === "success"
                      ? "bg-emerald-50/80 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300"
                      : "bg-rose-50/85 text-rose-700 dark:bg-rose-950/45 dark:text-rose-300",
                  )}
                >
                  <div className="flex min-w-0 items-center gap-1.5">
                    {notice.kind === "success" ? (
                      <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
                    ) : (
                      <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                    )}
                    <span className="truncate">{notice.text}</span>
                  </div>
                  <button
                    type="button"
                    onClick={() => setNotice(null)}
                    aria-label="关闭提示"
                    className="shrink-0 rounded p-0.5 opacity-70 hover:opacity-100"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </div>
              </motion.div>
            )}
          </AnimatePresence>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
