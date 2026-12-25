import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertCircle,
  AppWindow,
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  Copy,
  ExternalLink,
  LayoutGrid,
  Loader2,
  Lock,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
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
import { getDesktopBridge, type EmbeddedBrowserTab } from "@/lib/desktopBridge";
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
  embeddedMode?: boolean;
  embeddedTabs?: EmbeddedBrowserTab[];
  activeEmbeddedTabId?: string | null;
  onSelectWorkspace?: () => void;
  onOverlayChange?: (open: boolean) => void;
}

export function OpenBrowsersBar({
  openBrowsers,
  accounts,
  onSyncList,
  onNavigateAccounts,
  embeddedMode = false,
  embeddedTabs = [],
  activeEmbeddedTabId = null,
  onSelectWorkspace,
  onOverlayChange,
}: OpenBrowsersBarProps) {
  const [activeExternalId, setActiveExternalId] = useState<string | null>(null);
  const [tabBusy, setTabBusy] = useState<Record<string, TabBusyAction>>({});
  const [syncing, setSyncing] = useState(false);
  const [closingAll, setClosingAll] = useState(false);
  const [openingId, setOpeningId] = useState<string | null>(null);
  const [openingExternalFallback, setOpeningExternalFallback] = useState(false);
  const [syncingSession, setSyncingSession] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [copiedUrl, setCopiedUrl] = useState(false);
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

  const effectiveItems = useMemo(() => {
    if (embeddedMode) {
      return embeddedTabs.map((t) => ({
        account_id: t.account_id,
        platform: t.platform,
        display_name: t.display_name,
        url: t.url,
        loading: t.loading,
        title: t.title,
        canGoBack: t.canGoBack,
        canGoForward: t.canGoForward,
      }));
    }
    return openBrowsers.map((item) => ({
      account_id: item.account_id,
      platform: item.platform,
      display_name: item.display_name,
      url: item.url,
      loading: false,
      title: item.display_name,
      canGoBack: false,
      canGoForward: false,
    }));
  }, [embeddedMode, embeddedTabs, openBrowsers]);

  const activeEmbeddedTab = useMemo(
    () =>
      embeddedMode && activeEmbeddedTabId
        ? embeddedTabs.find((t) => t.account_id === activeEmbeddedTabId) ?? null
        : null,
    [activeEmbeddedTabId, embeddedMode, embeddedTabs],
  );

  const openIdSet = useMemo(
    () => new Set(effectiveItems.map((item) => item.account_id)),
    [effectiveItems],
  );

  useEffect(() => {
    onOverlayChange?.(pickerOpen);
  }, [onOverlayChange, pickerOpen]);

  useEffect(() => {
    if (effectiveItems.length === 0) {
      setPickerOpen(false);
    }
    if (!embeddedMode && activeExternalId && !openIdSet.has(activeExternalId)) {
      setActiveExternalId(effectiveItems[0]?.account_id ?? null);
    }
  }, [activeExternalId, effectiveItems, embeddedMode, openIdSet]);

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

  const handleFocus = async (item: { account_id: string; platform: string; display_name?: string }) => {
    if (embeddedMode) {
      const bridge = getDesktopBridge();
      if (!bridge) return;
      try {
        await bridge.browserTabs.activate(item.account_id);
      } catch (err) {
        showNotice("error", err instanceof Error ? err.message : "切换内置标签失败");
      }
      return;
    }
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

  const handleRefreshTab = async (item: { account_id: string; platform: string; display_name?: string }) => {
    if (embeddedMode) {
      const bridge = getDesktopBridge();
      if (!bridge) return;
      setAccountBusy(item.account_id, "refresh");
      try {
        await bridge.browserTabs.reload(item.account_id);
      } catch (err) {
        showNotice("error", err instanceof Error ? err.message : "刷新标签失败");
      } finally {
        setAccountBusy(item.account_id, null);
      }
      return;
    }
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

  const handleCloseTab = async (item: { account_id: string; platform: string; display_name?: string }) => {
    if (embeddedMode) {
      const bridge = getDesktopBridge();
      if (!bridge) return;
      setAccountBusy(item.account_id, "close");
      try {
        const res = await bridge.browserTabs.close(item.account_id);
        showNotice("success", res.message || "已关闭标签并释放账号锁");
      } catch (err) {
        showNotice("error", err instanceof Error ? err.message : "关闭标签失败");
      } finally {
        setAccountBusy(item.account_id, null);
      }
      return;
    }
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
      if (!embeddedMode) {
        setActiveExternalId(acc.id);
      }
      setPickerOpen(false);
      setQuery("");
      showNotice("success", res.message || `已打开「${getAccountDisplayName(acc)}」后台`);
      if (!embeddedMode) {
        await onSyncList();
      }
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
      if (embeddedMode && activeEmbeddedTab) {
        const bridge = getDesktopBridge();
        if (bridge) {
          await bridge.browserTabs.reload(activeEmbeddedTab.account_id);
        }
      } else {
        await onSyncList();
      }
      showNotice("success", embeddedMode ? "已刷新当前标签" : "已刷新后台窗口状态");
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "刷新状态失败");
    } finally {
      setSyncing(false);
    }
  };

  const handleCloseAll = async () => {
    if (closingAll || effectiveItems.length === 0) return;
    setClosingAll(true);
    try {
      if (embeddedMode) {
        const bridge = getDesktopBridge();
        if (!bridge) return;
        const res = await bridge.browserTabs.closeAll();
        showNotice("success", res.message || "已关闭全部软件内后台标签并释放账号锁");
      } else {
        const res = await sauApi.closeAllAccountBrowsers();
        setActiveExternalId(null);
        showNotice("success", res.message || "已关闭全部后台窗口并释放账号锁");
        await onSyncList();
      }
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "批量关闭失败");
      if (!embeddedMode) await onSyncList();
    } finally {
      setClosingAll(false);
    }
  };

  const handleOpenActiveInExternal = async () => {
    if (!activeEmbeddedTab || openingExternalFallback) return;
    const bridge = getDesktopBridge();
    if (!bridge) return;
    const targetUrl = activeEmbeddedTab.url;
    const accId = activeEmbeddedTab.account_id;
    setOpeningExternalFallback(true);
    try {
      await bridge.browserTabs.close(accId);
      const res = await sauApi.openAccountBrowserExternal(accId, targetUrl);
      showNotice("success", res.message || "已改用外部 Chrome 打开");
      await onSyncList();
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "打开外部 Chrome 失败");
    } finally {
      setOpeningExternalFallback(false);
    }
  };

  const handleSyncActiveSession = async () => {
    if (!activeEmbeddedTab || syncingSession) return;
    const bridge = getDesktopBridge();
    if (!bridge) return;
    const plat = activeEmbeddedTab.platform.toLowerCase();
    if (plat === "bilibili" || plat === "x") {
      showNotice("error", "该平台使用专用接口凭据，暂不支持从内嵌浏览器回写登录态");
      return;
    }
    setSyncingSession(true);
    try {
      const res = await bridge.browserTabs.syncSession(activeEmbeddedTab.account_id);
      if (res.ok) {
        showNotice("success", res.message || "已安全同步最新登录态");
      } else {
        showNotice("error", res.message || "登录态未回写");
      }
    } catch (err) {
      showNotice("error", err instanceof Error ? err.message : "同步登录态失败");
    } finally {
      setSyncingSession(false);
    }
  };

  const handleCopyUrl = async () => {
    if (!activeEmbeddedTab?.url) return;
    try {
      await navigator.clipboard.writeText(activeEmbeddedTab.url);
      setCopiedUrl(true);
      window.setTimeout(() => setCopiedUrl(false), 1600);
    } catch {
      // ignore
    }
  };

  if (effectiveItems.length === 0) {
    return null;
  }

  return (
    <div className="relative z-30 shrink-0 border-b border-border/75 bg-card/90 backdrop-blur-md">
      <div className="flex h-12 items-center gap-2.5 px-4 sm:px-6">
        {/* Left status label / Return to workspace button */}
        <div className="flex shrink-0 items-center gap-1.5 pr-1">
          {embeddedMode && activeEmbeddedTab ? (
            <button
              type="button"
              onClick={onSelectWorkspace}
              className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-border bg-background px-2 text-xs font-medium text-foreground transition-colors hover:bg-muted"
              title="返回 Sadou 主工作区（已打开标签会保持在后台）"
            >
              <LayoutGrid className="h-3.5 w-3.5 text-muted-foreground" />
              <span>工作区</span>
            </button>
          ) : (
            <>
              <AppWindow
                className={cn(
                  "h-4 w-4 shrink-0",
                  effectiveItems.length > 0
                    ? "text-emerald-600 dark:text-emerald-400"
                    : "text-muted-foreground",
                )}
              />
              <span className="hidden text-xs font-semibold text-foreground sm:inline">
                {embeddedMode ? "内置浏览器" : "已打开后台"}
              </span>
            </>
          )}
          <span
            className={cn(
              "inline-flex h-5 min-w-[20px] items-center justify-center rounded-full px-1.5 text-[11px] font-semibold tabular-nums transition-colors",
              effectiveItems.length > 0
                ? "bg-emerald-500/15 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300"
                : "bg-muted text-muted-foreground",
            )}
          >
            {effectiveItems.length}
          </span>
        </div>

        <div className="h-4 w-px shrink-0 bg-border/80" />

        {/* Center scrollable tab strip */}
        <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto py-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          {effectiveItems.length === 0 ? (
            <span className="truncate text-xs text-muted-foreground">
              {embeddedMode
                ? "点击右侧「打开后台」，直接在软件内打开隔离的平台标签页"
                : "暂未打开平台后台窗口 · 点右侧「打开后台」随时进入，自动发布时无需担心占锁"}
            </span>
          ) : (
            effectiveItems.map((item) => {
              const { platformLabel, accountName } = resolveItemLabel(item);
              const busy = tabBusy[item.account_id];
              const isActive = embeddedMode
                ? activeEmbeddedTabId === item.account_id
                : activeExternalId === item.account_id;
              return (
                <div
                  key={item.account_id}
                  title={
                    embeddedMode
                      ? `${platformLabel} · ${accountName} — 点击在软件内切换到此标签`
                      : `${platformLabel} · ${accountName} — 点击将该窗口切到前台`
                  }
                  className={cn(
                    "group flex h-8 shrink-0 items-center gap-1 rounded-xl border pl-2 pr-1 text-xs transition-all",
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
                    {item.loading ? (
                      <Loader2 className="h-3 w-3 shrink-0 animate-spin text-emerald-600 dark:text-emerald-400" />
                    ) : (
                      <span className="relative flex h-2 w-2 shrink-0">
                        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-45" />
                        <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-500" />
                      </span>
                    )}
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
                    title="关闭该后台标签并释放账号锁"
                    aria-label={`关闭 ${platformLabel} ${accountName}`}
                    className="flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-rose-500/15 hover:text-rose-600 dark:hover:text-rose-400 disabled:pointer-events-none"
                  >
                    {busy === "close" ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <X className="h-3 w-3" />
                    )}
                  </button>
                </div>
              );
            })
          )}
        </div>

        {/* Right actions */}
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
                  initial={{ opacity: 0, y: 4, scale: 0.98 }}
                  animate={{ opacity: 1, y: 0, scale: 1 }}
                  exit={{ opacity: 0, y: 4, scale: 0.98 }}
                  transition={{ duration: 0.14, ease: "easeOut" }}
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
                                  {embeddedMode ? "软件内打开" : "打开"}
                                </span>
                              ) : (
                                <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-300">
                                  待登录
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
            title={embeddedMode ? "刷新当前标签" : "刷新已打开后台窗口状态"}
            aria-label={embeddedMode ? "刷新当前标签" : "刷新已打开后台窗口状态"}
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-border bg-background text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground disabled:opacity-60"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", syncing && "animate-spin")} />
          </button>

          {effectiveItems.length > 0 && (
            <button
              type="button"
              disabled={closingAll}
              onClick={() => void handleCloseAll()}
              title="关闭全部已打开的平台后台标签并释放账号锁"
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

      {/* Mini browser navigation & security bar when viewing an embedded tab */}
      {embeddedMode && activeEmbeddedTab && (
        <div className="flex h-10 items-center gap-1.5 border-t border-border/60 bg-muted/35 px-4 sm:px-6">
          <button
            type="button"
            disabled={!activeEmbeddedTab.canGoBack}
            onClick={() => void getDesktopBridge()?.browserTabs.goBack(activeEmbeddedTab.account_id)}
            title="后退"
            aria-label="后退"
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-background hover:text-foreground disabled:opacity-35"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            disabled={!activeEmbeddedTab.canGoForward}
            onClick={() =>
              void getDesktopBridge()?.browserTabs.goForward(activeEmbeddedTab.account_id)
            }
            title="前进"
            aria-label="前进"
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-background hover:text-foreground disabled:opacity-35"
          >
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => void handleRefreshTab(activeEmbeddedTab)}
            title="刷新当前页面"
            aria-label="刷新当前页面"
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-background hover:text-foreground"
          >
            <RefreshCw
              className={cn(
                "h-3.5 w-3.5",
                activeEmbeddedTab.loading && "animate-spin text-emerald-600 dark:text-emerald-400",
              )}
            />
          </button>

          <div className="flex min-w-0 flex-1 items-center gap-2 rounded-lg border border-border/80 bg-background/95 px-2.5 py-1 text-xs">
            <Lock className="h-3 w-3 shrink-0 text-emerald-600 dark:text-emerald-400" />
            <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-foreground/85">
              {activeEmbeddedTab.url}
            </span>
            <span
              className="hidden shrink-0 items-center gap-1 rounded-full bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 dark:text-emerald-300 lg:inline-flex"
              title="独立内存沙箱会话：已阻断本机回环访问，关闭即销毁缓存"
            >
              <ShieldCheck className="h-3 w-3" />
              安全隔离
            </span>
            <button
              type="button"
              onClick={() => void handleCopyUrl()}
              title="复制当前链接"
              aria-label="复制当前链接"
              className="shrink-0 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
            >
              {copiedUrl ? (
                <Check className="h-3 w-3 text-emerald-600" />
              ) : (
                <Copy className="h-3 w-3" />
              )}
            </button>
          </div>

          <button
            type="button"
            disabled={
              syncingSession ||
              activeEmbeddedTab.platform.toLowerCase() === "bilibili" ||
              activeEmbeddedTab.platform.toLowerCase() === "x"
            }
            onClick={() => void handleSyncActiveSession()}
            title={
              activeEmbeddedTab.platform.toLowerCase() === "bilibili" ||
              activeEmbeddedTab.platform.toLowerCase() === "x"
                ? "该平台使用专用接口凭据，暂不支持回写"
                : "将内嵌页最新的登录 Cookie 安全回写至账号存储"
            }
            className="inline-flex h-7 shrink-0 items-center gap-1 rounded-lg border border-border bg-background px-2 text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground disabled:cursor-not-allowed disabled:opacity-45"
          >
            {syncingSession ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <ShieldCheck className="h-3 w-3" />
            )}
            <span className="hidden sm:inline">同步登录态</span>
          </button>

          <button
            type="button"
            disabled={openingExternalFallback}
            onClick={() => void handleOpenActiveInExternal()}
            title="改用外部原生 Chrome 打开（遇到极少数风控验证时兜底）"
            className="inline-flex h-7 shrink-0 items-center gap-1 rounded-lg border border-border bg-background px-2 text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground disabled:opacity-50"
          >
            {openingExternalFallback ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <ExternalLink className="h-3 w-3" />
            )}
            <span className="hidden sm:inline">外部 Chrome</span>
          </button>

          <button
            type="button"
            onClick={() => void handleCloseTab(activeEmbeddedTab)}
            title="关闭当前标签并释放账号锁"
            className="inline-flex h-7 shrink-0 items-center gap-1 rounded-lg border border-border bg-background px-2 text-[11px] font-medium text-muted-foreground transition-colors hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600 dark:hover:border-rose-900 dark:hover:bg-rose-950/40 dark:hover:text-rose-400"
          >
            <X className="h-3 w-3" />
            <span className="hidden md:inline">关闭</span>
          </button>
        </div>
      )}

      {/* Inline auto-dismissing feedback notice */}
      <AnimatePresence>
        {notice && (
          <motion.div
            key={notice.id}
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            exit={{ opacity: 0, height: 0 }}
            transition={{ duration: 0.14 }}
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
    </div>
  );
}
