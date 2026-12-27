import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertTriangle,
  Activity,
  Bell,
  CheckCircle2,
  Download,
  ExternalLink,
  FileText,
  FolderOpen,
  Globe,
  HardDrive,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { MOTION_TRANSITIONS } from "@/lib/motion";
import { AiConnectSection } from "@/components/AiConnectSection";
import { AiProviderConfigCard } from "@/components/composer/AiProviderConfigCard";
import { BrandLogo } from "@/components/BrandLogo";
import { DISCLAIMER_ITEMS } from "@/components/DisclaimerDialog";
import { MarkdownPreview } from "@/components/MarkdownPreview";
import { PlatformHealthOverview } from "@/components/PlatformHealthOverview";
import { PlatformIcon } from "@/components/PlatformIcon";
import { PlatformStatusBadge } from "@/components/PlatformStatusBadge";
import { SystemLogsSection } from "@/components/SystemLogsSection";
import { isJobDraftSaved, isJobDryRun } from "@/components/tasks/taskStatus";
import { UNTESTED_PLATFORM, summarizePlatformResults } from "@/lib/platformResults";
import { getVersionStage } from "@/lib/version";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { InfoTooltip } from "@/components/ui/info-tooltip";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { TabsBar } from "@/components/ui/tabs";
import {
  CONTENT_TYPE_LABELS,
  DEFAULT_STATUS_PAGE_URL,
  getPlatformDisabledReason,
  isPlatformSelectable,
  matchesPlatformOrAccountSearch,
  PLATFORM_CATALOG,
  sauApi,
  type Account,
  type AIProvider,
  type BrowserListResponse,
  type EngineManifest,
  type NotificationSettings,
  type PlatformLiveStatusResponse,
  type PlatformPolicyItem,
  type PublishBatch,
  type StorageSummary,
  type TelemetryStateResponse,
  type UpdateChannel,
  type UpdateStateResponse,
  type WebhookTarget,
} from "@/lib/api";

const WEBHOOK_KIND_META: Record<
  string,
  { label: string; badge: "info" | "success" | "warning" | "secondary" | "outline" }
> = {
  feishu: { label: "飞书机器人", badge: "info" },
  wecom: { label: "企业微信", badge: "success" },
  dingtalk: { label: "钉钉机器人", badge: "info" },
  discord: { label: "Discord", badge: "secondary" },
  slack: { label: "Slack", badge: "warning" },
  bark: { label: "Bark", badge: "warning" },
  serverchan: { label: "Server酱", badge: "secondary" },
  generic: { label: "群机器人", badge: "outline" },
};

function detectWebhookKindClient(rawUrl: string): string {
  const trimmed = rawUrl.trim();
  if (!trimmed) return "generic";
  try {
    const parsed = new URL(trimmed);
    const host = parsed.hostname.toLowerCase();
    const path = parsed.pathname.toLowerCase();
    if (
      host === "open.feishu.cn" ||
      host === "open.larksuite.com" ||
      `${host}${path}`.includes("feishu.cn/open-apis/bot") ||
      `${host}${path}`.includes("larksuite.com/open-apis/bot")
    ) {
      return "feishu";
    }
    if (host === "qyapi.weixin.qq.com" && path.includes("/cgi-bin/webhook/send")) return "wecom";
    if (host === "oapi.dingtalk.com" && path.includes("/robot/send")) return "dingtalk";
    if (
      (host === "discord.com" ||
        host === "discordapp.com" ||
        host === "canary.discord.com" ||
        host === "ptb.discord.com") &&
      path.includes("/api/webhooks/")
    ) {
      return "discord";
    }
    if (host === "hooks.slack.com" && path.includes("/services/")) return "slack";
    if (host === "api.day.app" || host.includes("bark") || path.includes("/bark/")) return "bark";
    if (host === "sctapi.ftqq.com" || host === "push.ft07.com" || host.endsWith(".ftqq.com")) {
      return "serverchan";
    }
  } catch {
    return "generic";
  }
  return "generic";
}

function friendlyUpdateError(raw: string | null | undefined): string {
  const msg = String(raw ?? "").trim();
  if (!msg) return "检查更新失败，请稍后重试。";
  if (
    /urlopen|Operation not permitted|timed out|timeout|Connection|Network|nodename|Name or service|SSLError|Errno/i.test(
      msg,
    )
  ) {
    return "暂时无法连接更新服务器，请检查网络后重试。";
  }
  if (/[<>]|Traceback/i.test(msg)) {
    return "检查更新失败，请稍后重试。";
  }
  return msg;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function SettingsView({
  manifest,
  policies,
  accounts = [],
  batches = [],
  providers,
  browsers = null,
  onBrowsersChange,
  onRefresh,
  updateState,
  onUpdateStateChange,
  telemetryState,
  onTelemetryStateChange,
  platformStatus,
  onPlatformStatusChange,
  initialTab,
  onConsumedInitialTab,
  initialLogAccountId,
  onClearInitialLogAccount,
}: {
  manifest: EngineManifest | null;
  policies?: Record<string, PlatformPolicyItem>;
  accounts?: Account[];
  batches?: PublishBatch[];
  providers: AIProvider[];
  browsers?: BrowserListResponse | null;
  onBrowsersChange?: (next: BrowserListResponse) => void;
  onRefresh: () => void;
  updateState?: UpdateStateResponse | null;
  onUpdateStateChange?: (next: UpdateStateResponse) => void;
  telemetryState?: TelemetryStateResponse | null;
  onTelemetryStateChange?: (next: TelemetryStateResponse) => void;
  platformStatus?: PlatformLiveStatusResponse | null;
  onPlatformStatusChange?: (next: PlatformLiveStatusResponse) => void;
  initialTab?: string;
  onConsumedInitialTab?: () => void;
  initialLogAccountId?: string | null;
  onClearInitialLogAccount?: () => void;
}) {
  const [tab, setTab] = useState(initialTab || "general");
  useEffect(() => {
    if (initialTab) {
      setTab(initialTab);
      onConsumedInitialTab?.();
    }
  }, [initialTab, onConsumedInitialTab]);
  const [storage, setStorage] = useState<StorageSummary | null>(null);
  const [cleaningMedia, setCleaningMedia] = useState(false);
  const [notif, setNotif] = useState<NotificationSettings | null>(null);
  const [newWebhookName, setNewWebhookName] = useState("");
  const [newWebhookUrl, setNewWebhookUrl] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [lastDeletedWebhook, setLastDeletedWebhook] = useState<WebhookTarget | null>(null);
  const noticeTimerRef = useRef<number | null>(null);
  const [updateBusy, setUpdateBusy] = useState(false);
  const [telemetryBusy, setTelemetryBusy] = useState(false);
  const [compatSearch, setCompatSearch] = useState("");
  const [compatRegion, setCompatRegion] = useState<"all" | "domestic" | "overseas">("all");
  const [compatEngine, setCompatEngine] = useState<"all" | "live" | "protected">("all");
  const [customBrowserPath, setCustomBrowserPath] = useState(browsers?.custom_path ?? "");
  const [browserBusy, setBrowserBusy] = useState(false);
  const [browserError, setBrowserError] = useState<string | null>(null);
  const [browserMessage, setBrowserMessage] = useState<string | null>(null);

  useEffect(() => {
    setCustomBrowserPath(browsers?.custom_path ?? "");
  }, [browsers?.custom_path]);

  const handleRecheckBrowsers = async () => {
    setBrowserBusy(true);
    setBrowserError(null);
    setBrowserMessage(null);
    try {
      const next = await sauApi.browsers();
      onBrowsersChange?.(next);
      onRefresh();
      setBrowserMessage(next.preferred ? `已检测到 ${next.preferred.name}` : "未检测到可用浏览器");
    } catch (err) {
      setBrowserError(err instanceof Error ? err.message : "检测浏览器失败");
    } finally {
      setBrowserBusy(false);
    }
  };

  const handleSaveCustomBrowserPath = async (rawPath: string | null) => {
    setBrowserBusy(true);
    setBrowserError(null);
    setBrowserMessage(null);
    try {
      const next = await sauApi.setCustomBrowserPath(rawPath);
      onBrowsersChange?.(next);
      setCustomBrowserPath(next.custom_path ?? "");
      onRefresh();
      setBrowserMessage(
        rawPath && next.preferred
          ? `已保存并使用 ${next.preferred.name}`
          : "已恢复自动检测",
      );
    } catch (err) {
      setBrowserError(err instanceof Error ? err.message : "保存浏览器路径失败");
    } finally {
      setBrowserBusy(false);
    }
  };

  const handlePickBrowserExecutable = async () => {
    setBrowserError(null);
    setBrowserMessage(null);
    const isWin =
      typeof navigator !== "undefined" && navigator.platform.toLowerCase().includes("win");
    try {
      const picked = await sauApi.pickLocalFiles({
        multiple: false,
        title: "选择 Chrome / Edge / Brave 浏览器",
        extensions: isWin ? ["exe"] : [],
      });
      if (!picked.supported) {
        setBrowserError("当前环境不支持系统文件选择器，请直接粘贴浏览器路径");
        return;
      }
      if (picked.cancelled || picked.paths.length === 0) return;
      const selected = picked.paths[0];
      setCustomBrowserPath(selected);
      await handleSaveCustomBrowserPath(selected);
    } catch (err) {
      setBrowserError(err instanceof Error ? err.message : "选择浏览器失败");
    }
  };

  const showNotice = useCallback((msg: string) => {
    setNotice(msg);
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
    }
    noticeTimerRef.current = window.setTimeout(() => {
      setNotice(null);
      noticeTimerRef.current = null;
    }, 4000);
  }, []);

  useEffect(() => {
    return () => {
      if (noticeTimerRef.current !== null) {
        window.clearTimeout(noticeTimerRef.current);
      }
    };
  }, []);

  const hasUpdateBadge = Boolean(
    updateState && ["available", "downloaded", "waiting_idle"].includes(updateState.status),
  );

  const applyUpdateState = (next: UpdateStateResponse) => {
    onUpdateStateChange?.(next);
  };

  const handleTelemetryToggle = async (patch: {
    share_anonymous_telemetry: boolean;
  }) => {
    setTelemetryBusy(true);
    try {
      const next = await sauApi.saveTelemetrySettings(patch);
      onTelemetryStateChange?.(next);
    } catch {
      showNotice("保存失败，请稍后重试");
    } finally {
      setTelemetryBusy(false);
    }
  };

  const handleRefreshPlatformStatus = async () => {
    setTelemetryBusy(true);
    try {
      const st = await sauApi.getPlatformStatus({ window: "24h", refresh: true });
      onPlatformStatusChange?.(st);
      showNotice(
        st.offline
          ? "暂时无法连接状态页，请稍后重试。"
          : `已刷新（正常 ${st.summary.operational} · 波动 ${st.summary.degraded} · 异常 ${st.summary.outage}）`,
      );
    } catch {
      showNotice("暂时无法连接状态页，请稍后重试。");
    } finally {
      setTelemetryBusy(false);
    }
  };

  const handleUpdateSetting = async (patch: {
    auto_check?: boolean;
    channel?: UpdateChannel;
    skipped_version?: string;
  }) => {
    setUpdateBusy(true);
    try {
      const next = await sauApi.saveUpdateSettings(patch);
      applyUpdateState(next);
      if (patch.skipped_version) {
        showNotice(`已跳过版本 v${patch.skipped_version}`);
      }
    } catch {
      showNotice("保存失败，请稍后重试");
    } finally {
      setUpdateBusy(false);
    }
  };

  const handleCheckUpdates = async () => {
    setUpdateBusy(true);
    try {
      const next = await sauApi.checkForUpdates();
      applyUpdateState(next);
    } catch {
      showNotice("暂时无法连接更新服务器，请检查网络后重试。");
    } finally {
      setUpdateBusy(false);
    }
  };

  const handleDownloadUpdate = async () => {
    setUpdateBusy(true);
    try {
      const next = await sauApi.downloadUpdate(false);
      applyUpdateState(next);
    } catch {
      showNotice("下载更新失败，请稍后重试。");
    } finally {
      setUpdateBusy(false);
    }
  };

  const handleInstallUpdate = async () => {
    setUpdateBusy(true);
    try {
      const res = await sauApi.installUpdate(false);
      applyUpdateState(res.state);
      if (res.launched && res.should_quit_app) {
        showNotice("正在启动安装器，软件即将重启…");
        setTimeout(() => {
          void sauApi.quitApp();
        }, 400);
      } else if (res.launched) {
        showNotice("已打开安装包，请按提示完成更新。");
      }
    } catch {
      showNotice("安装失败，请稍后重试。");
      try {
        applyUpdateState(await sauApi.getUpdateState());
      } catch {
        // ignore
      }
    } finally {
      setUpdateBusy(false);
    }
  };

  const formatBuildTime = (raw: string | null | undefined) => {
    if (!raw) return "";
    const dt = new Date(raw);
    if (Number.isNaN(dt.getTime())) return raw;
    return dt.toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  };

  const loadMeta = async () => {
    try {
      const [s, n] = await Promise.all([sauApi.storage(), sauApi.getNotificationSettings()]);
      setStorage(s);
      setNotif(n);
    } catch {
      // ignore if daemon unavailable
    }
  };

  useEffect(() => {
    void loadMeta();
  }, []);

  const handleOpenDir = async (target: "home" | "logs" | "profiles") => {
    try {
      await sauApi.openStorageDir(target);
    } catch {
      showNotice("无法打开本机目录，请稍后重试。");
    }
  };

  const handleCleanOrphanMedia = async () => {
    setCleaningMedia(true);
    try {
      const res = await sauApi.cleanOrphanMedia();
      const profileCacheFreed = res.freed_profile_cache_bytes ?? 0;
      const skippedLocked = res.skipped_locked_profiles ?? 0;
      if (res.freed_bytes > 0 && profileCacheFreed > 0) {
        showNotice(
          `已释放 ${formatBytes(res.freed_bytes)} 空间（含 ${formatBytes(profileCacheFreed)} 浏览器缓存，登录态不受影响）`,
        );
      } else if (res.freed_bytes > 0) {
        showNotice(`已释放 ${formatBytes(res.freed_bytes)} 缓存空间`);
      } else if (skippedLocked > 0) {
        showNotice(`有 ${skippedLocked} 个账号浏览器正在运行，已跳过清理`);
      } else {
        showNotice("当前暂无可清理的缓存");
      }
      await loadMeta();
    } catch {
      showNotice("清理缓存失败，请稍后重试");
    } finally {
      setCleaningMedia(false);
    }
  };

  const handleSaveNotif = async (nextState?: NotificationSettings) => {
    const target = nextState ?? notif;
    if (!target) return;
    try {
      const saved = await sauApi.saveNotificationSettings({
        desktop_enabled: target.desktop_enabled,
        webhook_url: target.webhooks.find((w) => w.enabled)?.url ?? "",
        webhook_kind: target.webhooks.find((w) => w.enabled)?.kind ?? "generic",
        webhooks: target.webhooks,
        notify_on_complete: true,
        notify_on_waiting_human: true,
        notify_on_unknown: true,
      });
      setNotif(saved);
    } catch {
      showNotice("保存提醒设置失败，请稍后重试");
    }
  };

  const handleAddWebhook = async () => {
    if (!notif) return;
    const url = newWebhookUrl.trim();
    if (!url) return;
    if (!/^https?:\/\//i.test(url)) {
      showNotice("请输入以 http:// 或 https:// 开头的链接");
      return;
    }
    const kind = detectWebhookKindClient(url);
    const meta = WEBHOOK_KIND_META[kind] ?? WEBHOOK_KIND_META.generic;
    const entry: WebhookTarget = {
      id: `wh_${Date.now().toString(36)}_${Math.random().toString(16).slice(2, 6)}`,
      name: newWebhookName.trim(),
      url,
      kind,
      enabled: true,
    };
    const next: NotificationSettings = {
      ...notif,
      webhooks: [...(notif.webhooks ?? []), entry],
    };
    setNewWebhookName("");
    setNewWebhookUrl("");
    setNotif(next);
    await handleSaveNotif(next);
    showNotice(`已添加 ${meta.label} 通知`);
  };

  const handleToggleWebhook = async (id: string, enabled: boolean) => {
    if (!notif) return;
    const next: NotificationSettings = {
      ...notif,
      webhooks: notif.webhooks.map((w) => (w.id === id ? { ...w, enabled } : w)),
    };
    setNotif(next);
    await handleSaveNotif(next);
  };

  const handleDeleteWebhook = async (id: string) => {
    if (!notif) return;
    const removed = notif.webhooks.find((w) => w.id === id) ?? null;
    const next: NotificationSettings = {
      ...notif,
      webhooks: notif.webhooks.filter((w) => w.id !== id),
    };
    setNotif(next);
    setLastDeletedWebhook(removed);
    await handleSaveNotif(next);
    showNotice("已移除该通知");
  };

  const handleUndoDeleteWebhook = async () => {
    if (!notif || !lastDeletedWebhook) return;
    const restore = lastDeletedWebhook;
    setLastDeletedWebhook(null);
    const next: NotificationSettings = {
      ...notif,
      webhooks: [...(notif.webhooks ?? []), restore],
    };
    setNotif(next);
    await handleSaveNotif(next);
    showNotice(`已恢复通知「${restore.name || WEBHOOK_KIND_META[restore.kind]?.label || "群机器人"}」`);
  };

  const platformResults = useMemo(() => summarizePlatformResults(batches, (j) => isJobDryRun(j) || isJobDraftSaved(j)), [batches]);
  const filteredCompatPlatforms = PLATFORM_CATALOG.filter((entry) => {
    if (compatRegion !== "all" && entry.region !== compatRegion) return false;
    const pol = policies?.[entry.key];
    const selectable = isPlatformSelectable(entry.key, policies);
    const engineOk = pol?.engine_supported ?? entry.engineSupported ?? true;
    if (compatEngine === "live" && (!engineOk || !selectable)) return false;
    if (compatEngine === "protected" && selectable) return false;
    if (compatSearch.trim()) {
      return matchesPlatformOrAccountSearch(compatSearch, {
        platform: entry.key,
        accountName: entry.label,
      });
    }
    return true;
  }).sort(
    (a, b) =>
      Number(!isPlatformSelectable(a.key, policies)) -
      Number(!isPlatformSelectable(b.key, policies)),
  );

  const totalContribCount = telemetryState
    ? telemetryState.settings.sent_publish_count + telemetryState.settings.sent_crash_count
    : 0;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">设置</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            提醒方式、AI 接入、存储、运行日志与软件更新。
          </p>
        </div>
        <TabsBar
          layoutId="settings-section-tab"
          value={tab}
          onChange={setTab}
          options={[
            { value: "general", label: "常规" },
            { value: "advanced", label: "AI 接入" },
            { value: "platforms", label: "平台状态" },
            { value: "logs", label: "运行日志" },
            { value: "about", label: "关于与更新", dot: hasUpdateBadge },
          ]}
        />
      </div>

      <AnimatePresence initial={false}>
        {notice && (
          <motion.div
            key="settings-notice"
            initial={{ opacity: 0, y: -6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4, transition: MOTION_TRANSITIONS.exit }}
            transition={MOTION_TRANSITIONS.disclosure}
            className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-card px-3.5 py-2 text-xs text-foreground shadow-2xs"
          >
            <span>{notice}</span>
            <div className="flex items-center gap-2">
              {lastDeletedWebhook && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-7 px-2.5 text-[11px]"
                  onClick={() => void handleUndoDeleteWebhook()}
                >
                  <RotateCcw className="h-3 w-3" />
                  撤销移除
                </Button>
              )}
              <button
                type="button"
                aria-label="关闭提示"
                onClick={() => {
                  setNotice(null);
                  setLastDeletedWebhook(null);
                }}
                className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      <motion.div
        key={tab}
        initial={{ opacity: 0, y: 5 }}
        animate={{ opacity: 1, y: 0 }}
        transition={MOTION_TRANSITIONS.page}
      >
      {tab === "general" && (
        <div className="space-y-4">
          {/* Card 0: Browser Environment */}
          <Card className="overflow-hidden">
            <CardHeader className="flex-row items-center justify-between gap-3 space-y-0 border-b border-border/70 px-5 py-3.5">
              <div>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Globe className="h-4 w-4 text-muted-foreground" />
                  浏览器环境
                  {browsers?.preferred ? (
                    <Badge variant="success" className="px-1.5 py-0 text-[10px]">
                      已就绪
                    </Badge>
                  ) : browsers ? (
                    <Badge variant="warning" className="px-1.5 py-0 text-[10px]">
                      未检测到
                    </Badge>
                  ) : null}
                </CardTitle>
                <CardDescription className="mt-1 text-xs">
                  优先复用本机 Chrome / Edge / Brave，也可手动指定自定义安装目录或可执行文件
                </CardDescription>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={browserBusy}
                onClick={() => void handleRecheckBrowsers()}
              >
                {browserBusy ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="h-3.5 w-3.5" />
                )}
                重新检测
              </Button>
            </CardHeader>
            <CardContent className="space-y-3 px-5 py-4 text-xs">
              {browsers?.preferred ? (
                <div className="rounded-lg border border-border bg-surface-subtle/50 px-3 py-2.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-foreground">{browsers.preferred.name}</span>
                    {browsers.custom_path && (
                      <Badge variant="secondary" className="px-1.5 py-0 text-[10px]">
                        自定义路径
                      </Badge>
                    )}
                  </div>
                  <div className="mt-1 break-all font-mono text-[11px] text-muted-foreground">
                    {browsers.preferred.executable_path}
                  </div>
                </div>
              ) : !browsers ? (
                <p className="text-muted-foreground">正在检测…</p>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-300/70 bg-amber-50/70 px-3 py-2.5 text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                    <span>
                      本软件不内置浏览器。未检测到 Chrome / Edge / Brave，请先自行安装 Chrome
                      或 Edge，或在下方手动指定自定义安装目录 / 可执行文件。
                    </span>
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <Button
                      type="button"
                      size="sm"
                      className="h-7 shrink-0 bg-amber-600 text-xs text-white hover:bg-amber-700 dark:bg-amber-500 dark:text-amber-950 dark:hover:bg-amber-400"
                      onClick={() =>
                        void sauApi.openExternalUrl("https://www.microsoft.com/zh-cn/edge/download")
                      }
                    >
                      <ExternalLink className="h-3.5 w-3.5" />
                      下载 Edge
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-7 shrink-0 border-amber-400/70 bg-background/80 text-xs text-amber-900 hover:bg-background dark:border-amber-800 dark:text-amber-100"
                      onClick={() => void sauApi.openExternalUrl("https://www.google.cn/chrome/")}
                    >
                      <ExternalLink className="h-3.5 w-3.5" />
                      下载 Chrome
                    </Button>
                  </div>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2">
                <Input
                  value={customBrowserPath}
                  onChange={(e) => {
                    setCustomBrowserPath(e.target.value);
                    if (browserError) setBrowserError(null);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !browserBusy) {
                      e.preventDefault();
                      void handleSaveCustomBrowserPath(customBrowserPath.trim() || null);
                    }
                  }}
                  placeholder="自定义路径（如 Chrome.app、chrome.exe 或浏览器安装目录）"
                  className="h-8 min-w-[260px] flex-1 font-mono text-xs"
                  disabled={browserBusy}
                />
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={browserBusy}
                  onClick={() => void handlePickBrowserExecutable()}
                >
                  <FolderOpen className="h-3.5 w-3.5" />
                  选择程序
                </Button>
                <Button
                  type="button"
                  size="sm"
                  disabled={browserBusy}
                  onClick={() => void handleSaveCustomBrowserPath(customBrowserPath.trim() || null)}
                >
                  {browserBusy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  保存路径
                </Button>
                {browsers?.custom_path && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={browserBusy}
                    onClick={() => void handleSaveCustomBrowserPath(null)}
                  >
                    恢复自动检测
                  </Button>
                )}
              </div>

              {browserError && (
                <div className="text-[11px] text-rose-600 dark:text-rose-400">{browserError}</div>
              )}
              {!browserError && browserMessage && (
                <div className="flex items-center gap-1 text-[11px] text-emerald-700 dark:text-emerald-400">
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  <span>{browserMessage}</span>
                </div>
              )}
            </CardContent>
          </Card>

          {/* Card 1: Notifications (Apple-style grouped list) */}
          <Card className="overflow-hidden">
            <CardHeader className="flex-row items-center justify-between gap-3 space-y-0 border-b border-border/70 px-5 py-3.5">
              <div>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Bell className="h-4 w-4 text-muted-foreground" />
                  发布提醒
                </CardTitle>
              </div>
              <Button
                variant="outline"
                size="sm"
                onClick={async () => {
                  const res = await sauApi.testNotification();
                  const total = res.webhook_results?.length ?? 0;
                  const okCount = res.webhook_results?.filter((r) => r.ok).length ?? 0;
                  showNotice(
                    total > 0
                      ? `测试已发送，机器人成功 ${okCount}/${total}`
                      : "已发送桌面测试提醒",
                  );
                }}
              >
                <Send className="h-3.5 w-3.5" />
                测试提醒
              </Button>
            </CardHeader>
            <CardContent className="divide-y divide-border p-0">
              {notif && (
                <>
                  <div className="flex items-center justify-between gap-4 px-5 py-3.5">
                    <div>
                      <div className="text-sm font-medium">桌面弹窗提醒</div>
                      <div className="mt-0.5 text-xs text-muted-foreground">
                        发布完成、需扫码或待确认时弹窗提醒
                      </div>
                    </div>
                    <Switch
                      aria-label="桌面弹窗提醒"
                      checked={notif.desktop_enabled}
                      onCheckedChange={async (v) => {
                        const next = { ...notif, desktop_enabled: v };
                        setNotif(next);
                        await handleSaveNotif(next);
                      }}
                    />
                  </div>

                  <div className="space-y-3 px-5 py-3.5">
                    <div>
                      <div className="text-sm font-medium">群机器人通知</div>
                      <div className="mt-0.5 text-xs text-muted-foreground">
                        粘贴飞书、企业微信、钉钉等机器人链接自动识别，支持多个
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <Input
                        className="h-8 w-full text-xs sm:w-32"
                        value={newWebhookName}
                        onChange={(e) => setNewWebhookName(e.target.value)}
                        placeholder="备注（选填）"
                      />
                      <div className="relative flex min-w-[200px] flex-1 items-center">
                        <Input
                          className="h-8 pr-20 text-xs"
                          value={newWebhookUrl}
                          onChange={(e) => setNewWebhookUrl(e.target.value)}
                          placeholder="粘贴机器人链接（https://...）"
                        />
                        {newWebhookUrl.trim() && (() => {
                          const detected = detectWebhookKindClient(newWebhookUrl);
                          const meta = WEBHOOK_KIND_META[detected] ?? WEBHOOK_KIND_META.generic;
                          return (
                            <Badge
                              variant={meta.badge}
                              className="pointer-events-none absolute right-1.5 text-[10px]"
                            >
                              {meta.label}
                            </Badge>
                          );
                        })()}
                      </div>
                      <Button
                        size="sm"
                        disabled={!newWebhookUrl.trim()}
                        onClick={() => void handleAddWebhook()}
                      >
                        <Plus className="h-3.5 w-3.5" />
                        添加
                      </Button>
                    </div>

                    {notif.webhooks && notif.webhooks.length > 0 && (
                      <div className="divide-y divide-border overflow-hidden rounded-lg border border-border">
                        {notif.webhooks.map((wh) => {
                          const resolvedKind =
                            wh.kind && wh.kind !== "auto" ? wh.kind : detectWebhookKindClient(wh.url);
                          const meta = WEBHOOK_KIND_META[resolvedKind] ?? WEBHOOK_KIND_META.generic;
                          return (
                            <div
                              key={wh.id}
                              className="flex flex-wrap items-center justify-between gap-3 bg-surface-subtle/40 px-3 py-2 text-xs"
                            >
                              <div className="flex min-w-0 flex-1 items-center gap-2">
                                <Badge variant={meta.badge} className="shrink-0">
                                  {meta.label}
                                </Badge>
                                <div className="min-w-0 flex-1">
                                  <div className="truncate font-medium text-foreground">
                                    {wh.name || meta.label}
                                  </div>
                                  <div
                                    className="truncate font-mono text-[11px] text-muted-foreground"
                                    title={wh.url}
                                  >
                                    {wh.url}
                                  </div>
                                </div>
                              </div>
                              <div className="flex items-center gap-2">
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  className="h-7 px-2 text-xs"
                                  onClick={async () => {
                                    const res = await sauApi.testNotification(wh.id);
                                    const r = res.webhook_results?.[0];
                                    showNotice(
                                      r
                                        ? `${wh.name || meta.label} 测试${r.ok ? "成功" : "失败"}`
                                        : "未找到该通知",
                                    );
                                  }}
                                >
                                  测试
                                </Button>
                                <Switch
                                  aria-label={`启用 ${wh.name || meta.label}`}
                                  checked={wh.enabled}
                                  onCheckedChange={(v) => void handleToggleWebhook(wh.id, v)}
                                />
                                <Button
                                  variant="ghost"
                                  size="icon"
                                  className="h-7 w-7"
                                  aria-label={`移除 ${wh.name || meta.label}`}
                                  onClick={() => void handleDeleteWebhook(wh.id)}
                                >
                                  <Trash2 className="h-3.5 w-3.5 text-muted-foreground" />
                                </Button>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </>
              )}
            </CardContent>
          </Card>

          {/* Card 2: Local Storage (clickable folder tiles) */}
          <Card>
            <CardHeader className="flex-row flex-wrap items-center justify-between gap-3 space-y-0 border-b border-border/70 px-5 py-3.5">
              <div>
                <CardTitle className="flex items-center gap-2 text-base">
                  <HardDrive className="h-4 w-4 text-muted-foreground" />
                  本地存储
                </CardTitle>
                <CardDescription className="mt-0.5 text-xs">
                  日志与缩略图自动保留{" "}
                  <strong className="text-foreground">{storage?.log_retention_days ?? 7} 天</strong>
                  ；浏览器缓存自动隔离回收，账号登录态仅存本机
                </CardDescription>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={cleaningMedia}
                  onClick={() => void handleCleanOrphanMedia()}
                >
                  {cleaningMedia && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  清理缓存
                </Button>
              </div>
            </CardHeader>
            <CardContent className="space-y-3 px-5 py-4 text-xs">
              {storage ? (
                <>
                  <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                    <button
                      type="button"
                      title="在文件夹中打开数据目录"
                      onClick={() => void handleOpenDir("home")}
                      className="group rounded-lg border border-border bg-surface-subtle/50 p-3 text-left transition-colors hover:border-foreground/25 hover:bg-surface-subtle"
                    >
                      <div className="flex items-center justify-between gap-1 text-[11px] text-muted-foreground">
                        <span>发布记录</span>
                        <FolderOpen className="h-3 w-3 opacity-45 transition-opacity group-hover:opacity-100" />
                      </div>
                      <div className="mt-1 text-sm font-semibold tabular-nums text-foreground">
                        {formatBytes(storage.db_size_bytes)}
                      </div>
                      <div className="mt-0.5 text-[11px] text-muted-foreground">点击打开</div>
                    </button>
                    <button
                      type="button"
                      title="前往「运行日志」查看与导出脱敏日志包"
                      onClick={() => setTab("logs")}
                      className="group rounded-lg border border-border bg-surface-subtle/50 p-3 text-left transition-colors hover:border-foreground/25 hover:bg-surface-subtle"
                    >
                      <div className="flex items-center justify-between gap-1 text-[11px] text-muted-foreground">
                        <span>运行日志</span>
                        <FileText className="h-3 w-3 opacity-45 transition-opacity group-hover:opacity-100" />
                      </div>
                      <div className="mt-1 text-sm font-semibold tabular-nums text-foreground">
                        {formatBytes(storage.logs_size_bytes)}
                      </div>
                      <div className="mt-0.5 text-[11px] text-muted-foreground tabular-nums">
                        {storage.log_file_count} 个文件 · 查看
                      </div>
                    </button>
                    <div
                      role="button"
                      tabIndex={0}
                      title="在文件夹中打开账号目录"
                      onClick={() => void handleOpenDir("profiles")}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          void handleOpenDir("profiles");
                        }
                      }}
                      className="group cursor-pointer rounded-lg border border-border bg-surface-subtle/50 p-3 text-left transition-colors hover:border-foreground/25 hover:bg-surface-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <div className="flex items-center justify-between gap-1 text-[11px] text-muted-foreground">
                        <span className="inline-flex items-center gap-1">
                          <span>账号数据</span>
                          <InfoTooltip label="账号数据说明" title="账号数据说明">
                            <ul className="space-y-1.5 text-[11px] text-muted-foreground">
                              <li>
                                • 每个需要浏览器的账号均保存独立登录态与隔离环境（Cookie、本地存储、防关联状态），仅存本机不上传；B 站 / X 等接口平台仅存轻量凭证。
                              </li>
                              <li>
                                • 网页缓存与组件已自动分离至临时目录并在关闭后裁剪，避免长期膨胀。
                              </li>
                              {(storage.profiles_cache_bytes ?? 0) > 0 && (
                                <li className="rounded-md bg-surface-subtle px-2 py-1.5 text-foreground">
                                  当前含约{" "}
                                  <strong className="tabular-nums">
                                    {formatBytes(storage.profiles_cache_bytes ?? 0)}
                                  </strong>{" "}
                                  可安全清理的浏览器缓存，点击右上角「清理缓存」即可释放（不影响登录态）。
                                </li>
                              )}
                            </ul>
                          </InfoTooltip>
                        </span>
                        <FolderOpen className="h-3 w-3 opacity-45 transition-opacity group-hover:opacity-100" />
                      </div>
                      <div className="mt-1 text-sm font-semibold tabular-nums text-foreground">
                        {formatBytes(storage.profiles_size_bytes ?? 0)}
                      </div>
                      <div className="mt-0.5 text-[11px] text-muted-foreground tabular-nums">
                        {(storage.profiles_cache_bytes ?? 0) >= 1024 * 1024
                          ? `仅存本机 · 可释放 ${formatBytes(storage.profiles_cache_bytes ?? 0)}`
                          : "仅存本机"}
                      </div>
                    </div>
                    <div className="rounded-lg border border-border bg-surface-subtle/50 p-3">
                      <div className="text-[11px] text-muted-foreground">临时缓存</div>
                      <div className="mt-1 text-sm font-semibold tabular-nums text-foreground">
                        {formatBytes((storage.media_size_bytes ?? 0) + (storage.thumbs_size_bytes ?? 0))}
                      </div>
                      <div className="mt-0.5 text-[11px] text-muted-foreground tabular-nums">
                        {(storage.orphan_media_count ?? 0) > 0
                          ? `可清理 ${storage.orphan_media_count} 项`
                          : "7 天自动清理"}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center justify-end text-[11px] text-muted-foreground">
                    <button
                      type="button"
                      onClick={() => void handleOpenDir("home")}
                      className="inline-flex items-center gap-1 font-medium text-foreground/80 transition-colors hover:text-foreground"
                    >
                      <FolderOpen className="h-3.5 w-3.5" />
                      打开数据目录
                    </button>
                  </div>
                </>
              ) : (
                <div className="text-muted-foreground">正在读取存储信息...</div>
              )}
            </CardContent>
          </Card>

          {/* Card 3: Platform Health & Optional Sharing */}
          <Card className="overflow-hidden">
            <CardHeader className="flex-row items-center justify-between gap-3 space-y-0 border-b border-border/70 px-5 py-3.5">
              <div>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Activity className="h-4 w-4 text-muted-foreground" />
                  平台状态提醒
                </CardTitle>
              </div>
              <div className="flex items-center gap-1.5">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={telemetryBusy}
                  onClick={() => void handleRefreshPlatformStatus()}
                >
                  {telemetryBusy ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="h-3.5 w-3.5" />
                  )}
                  刷新
                </Button>
                <a
                  href={telemetryState?.status_page_url ?? DEFAULT_STATUS_PAGE_URL}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex h-8 items-center gap-1.5 rounded-md border border-border bg-background px-3 text-xs font-medium text-foreground transition-colors hover:bg-muted"
                >
                  状态页
                  <ExternalLink className="h-3 w-3" />
                </a>
              </div>
            </CardHeader>
            <CardContent className="p-0">
              <div className="flex items-center justify-between gap-4 px-5 py-3.5">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium">匿名共享发布成功率</span>
                  </div>
                  <div className="mt-0.5 text-xs text-muted-foreground">
                    默认关闭。只统计各平台发布成功或失败，不含账号和稿件内容
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-3">
                  {telemetryState?.settings.share_anonymous_telemetry && (
                    <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200/80 bg-emerald-50/70 px-2.5 py-0.5 text-[11px] font-medium tabular-nums text-emerald-700 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-300">
                      <Sparkles className="h-3 w-3 shrink-0" />
                      社区共建者 · 已守护 {totalContribCount} 次
                    </span>
                  )}
                  <Switch
                    aria-label="匿名共享发布成功率"
                    checked={telemetryState?.settings.share_anonymous_telemetry ?? false}
                    disabled={!telemetryState || telemetryBusy}
                    onCheckedChange={(checked) =>
                      void handleTelemetryToggle({ share_anonymous_telemetry: checked })
                    }
                  />
                </div>
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "platforms" && (
        <div className="space-y-4">
          <PlatformHealthOverview
            batches={batches}
            platformStatus={platformStatus}
            telemetryState={telemetryState}
            refreshing={telemetryBusy}
            onRefreshStatus={() => void handleRefreshPlatformStatus()}
            onOpenStatusSettings={() => setTab("general")}
          />
          <Card>
            <CardHeader className="flex-row flex-wrap items-end justify-between gap-3 space-y-0 px-5 py-4">
              <div>
                <CardTitle>支持平台（{PLATFORM_CATALOG.length} 个）</CardTitle>
                <CardDescription>状态来自真实发布结果，演练不算。</CardDescription>
              </div>
              <div className="flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-2 w-2 rounded-full bg-emerald-500" />
                  已接入
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-2 w-2 rounded-full bg-muted-foreground/35" />
                  还没接入
                </span>
              </div>
            </CardHeader>
          <CardContent className="space-y-3 px-5 pb-5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative min-w-[200px] flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                <Input
                  value={compatSearch}
                  onChange={(e) => setCompatSearch(e.target.value)}
                  placeholder="搜索平台名称（如 抖音 / 视频号 / B站）"
                  className="h-8 pl-8 text-xs"
                />
              </div>
              <Select
                aria-label="按地区筛选平台"
                size="sm"
                value={compatRegion}
                onChange={(v) => setCompatRegion(v as "all" | "domestic" | "overseas")}
                className="min-w-[104px]"
                options={[
                  { value: "all", label: "全部地区" },
                  { value: "domestic", label: "国内平台" },
                  { value: "overseas", label: "海外平台" },
                ]}
              />
              <Select
                aria-label="按状态筛选平台"
                size="sm"
                value={compatEngine}
                onChange={(v) => setCompatEngine(v as "all" | "live" | "protected")}
                className="min-w-[116px]"
                options={[
                  { value: "all", label: "全部状态" },
                  { value: "live", label: "可发布" },
                  { value: "protected", label: "暂不支持投稿" },
                ]}
              />
            </div>
            <div className="overflow-x-auto rounded-lg border border-border">
              <table className="w-full min-w-[740px] border-collapse text-left text-xs">
                <thead className="bg-surface-subtle/70 text-[11px] text-muted-foreground">
                  <tr>
                    <th className="px-3 py-2 font-medium">平台</th>
                    <th className="px-3 py-2 font-medium">在这台电脑上</th>
                    <th className="px-3 py-2 font-medium">大家的情况</th>
                    <th className="px-2.5 py-2 text-center font-medium">视频</th>
                    <th className="px-2.5 py-2 text-center font-medium">图文</th>
                    <th className="px-2.5 py-2 text-center font-medium">文章</th>
                    <th className="px-2.5 py-2 text-center font-medium">音频</th>
                    <th className="px-2.5 py-2 text-center font-medium">平台草稿</th>
                    <th className="px-3 py-2 font-medium">AI 声明</th>
                    <th className="px-3 py-2 font-medium">定时方式</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/70">
                  {filteredCompatPlatforms.length === 0 ? (
                    <tr>
                      <td colSpan={10} className="px-3 py-6 text-center text-muted-foreground">
                        没有匹配的平台
                      </td>
                    </tr>
                  ) : (
                    filteredCompatPlatforms.map((entry) => {
                      const pol = policies?.[entry.key];
                      const result = platformResults[entry.key] ?? UNTESTED_PLATFORM;
                      const selectable = isPlatformSelectable(entry.key, policies);
                      const engineOk = pol?.engine_supported ?? entry.engineSupported ?? true;
                      const types = pol?.supported_content_types ?? entry.supportedContentTypes;
                      const draftTypes = pol?.draft_content_types ?? [];
                      const aiTypes = pol?.ai_declaration_content_types ?? [];
                      const scheduleLabel = pol?.supports_platform_schedule ? "平台定时" : "本机定时";
                      return (
                        <tr key={entry.key} className="hover:bg-muted/25">
                          <td className="px-3 py-2 font-medium whitespace-nowrap">
                            <div className="flex items-center gap-2">
                              <PlatformIcon platform={entry.key} size="sm" />
                              <span>{entry.label}</span>
                            </div>
                          </td>
                          <td className="px-3 py-2 whitespace-nowrap">
                            {!selectable ? (
                              <Badge
                                variant="warning"
                                title={getPlatformDisabledReason(entry.key, policies)}
                              >
                                暂不支持投稿
                              </Badge>
                            ) : (
                              <div className="flex items-center gap-2">
                                <Badge
                                  variant={
                                    !engineOk
                                      ? "secondary"
                                      : result.state === "stable"
                                        ? "success"
                                        : result.state === "failing"
                                          ? "warning"
                                          : "outline"
                                  }
                                >
                                  {engineOk ? result.label : "暂未开放"}
                                </Badge>
                                {engineOk && (
                                  <span className="text-muted-foreground">{result.detail}</span>
                                )}
                              </div>
                            )}
                          </td>
                          <td className="px-3 py-2 whitespace-nowrap">
                            <PlatformStatusBadge
                              entry={platformStatus?.enabled ? platformStatus.platforms?.[entry.key] : null}
                            />
                          </td>
                          {(["video", "image_note", "article", "audio"] as const).map((ct) => (
                            <td key={ct} className="px-2.5 py-2 text-center whitespace-nowrap">
                              {selectable && types.includes(ct) ? (
                                <span
                                  className="inline-flex items-center justify-center"
                                  title={`已接入${CONTENT_TYPE_LABELS[ct]}发布`}
                                  aria-label={`支持${CONTENT_TYPE_LABELS[ct]}`}
                                >
                                  <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" />
                                </span>
                              ) : (
                                <span
                                  className="inline-flex items-center justify-center"
                                  title={
                                    !selectable
                                      ? "暂不支持投稿"
                                      : `暂未接入${CONTENT_TYPE_LABELS[ct]}发布`
                                  }
                                  aria-label="不支持"
                                >
                                  <span className="h-2 w-2 shrink-0 rounded-full bg-muted-foreground/35" />
                                </span>
                              )}
                            </td>
                          ))}
                          <td className="px-2.5 py-2 text-center whitespace-nowrap">
                            {selectable && draftTypes.length > 0 ? (
                              (() => {
                                const draftLabel = draftTypes
                                  .map((t) => CONTENT_TYPE_LABELS[t] ?? t)
                                  .join(" / ");
                                const allCovered =
                                  types.length > 0 && types.every((t) => draftTypes.includes(t));
                                return (
                                  <span
                                    className="inline-flex items-center gap-1.5"
                                    title={`支持平台草稿：${draftLabel}`}
                                    aria-label={`支持平台草稿：${draftLabel}`}
                                  >
                                    <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" />
                                    {!allCovered && (
                                      <span className="text-[11px] text-emerald-700 dark:text-emerald-300">
                                        {draftLabel}
                                      </span>
                                    )}
                                  </span>
                                );
                              })()
                            ) : (
                              <span
                                className="inline-flex items-center justify-center"
                                title={!selectable ? "暂不支持投稿" : "本软件还没接入平台草稿"}
                                aria-label="不支持"
                              >
                                <span className="h-2 w-2 shrink-0 rounded-full bg-muted-foreground/35" />
                              </span>
                            )}
                          </td>
                          <td className="px-3 py-2 whitespace-nowrap">
                            {selectable && aiTypes.length > 0 ? (
                              (() => {
                                const aiLabel = aiTypes
                                  .map((t) => CONTENT_TYPE_LABELS[t] ?? t)
                                  .join(" / ");
                                const allCovered =
                                  types.length > 0 && types.every((t) => aiTypes.includes(t));
                                return (
                                  <span
                                    className="inline-flex items-center gap-1.5"
                                    title={`支持自动勾选 AI 声明：${aiLabel}`}
                                    aria-label={`支持自动勾选 AI 声明：${aiLabel}`}
                                  >
                                    <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" />
                                    {!allCovered && aiLabel && (
                                      <span className="text-[11px] text-emerald-700 dark:text-emerald-300">
                                        {aiLabel}
                                      </span>
                                    )}
                                  </span>
                                );
                              })()
                            ) : (
                              <span
                                className="inline-flex items-center"
                                title={!selectable ? "暂不支持投稿" : "暂不支持自动勾选 AI 声明"}
                                aria-label="不支持"
                              >
                                <span className="h-2 w-2 shrink-0 rounded-full bg-muted-foreground/35" />
                              </span>
                            )}
                          </td>
                          <td className="px-3 py-2 whitespace-nowrap text-muted-foreground">
                            {scheduleLabel}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </CardContent>
        </Card>
        </div>
      )}

      {tab === "logs" && (
        <SystemLogsSection
          accounts={accounts}
          storage={storage}
          initialAccountId={initialLogAccountId}
          onClearInitialAccount={onClearInitialLogAccount}
          onNotice={showNotice}
        />
      )}

      {tab === "about" && (() => {
        const currentVersion =
          updateState?.build.version ?? manifest?.adapter_version ?? "0.1.0-alpha.4";
        const currentStage = getVersionStage(currentVersion);
        return (
        <div className="space-y-4">
          {/* Compact horizontal brand card */}
          <Card>
            <CardContent className="flex flex-wrap items-center gap-4 px-5 py-4">
              <BrandLogo size={48} />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-lg font-semibold tracking-tight">撒豆自动投稿</h2>
                  <span className="text-xs font-medium text-muted-foreground tabular-nums">
                    v{currentVersion}
                  </span>
                  {currentStage.isPrerelease ? (
                    <Badge variant="warning">{currentStage.fullLabel}</Badge>
                  ) : (
                    updateState?.settings.channel === "beta" && (
                      <Badge variant="warning">尝鲜版</Badge>
                    )
                  )}
                </div>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  本地多平台自动发片工具，账号与数据只留在你的电脑上。
                </p>
                {currentStage.isPrerelease && (
                  <p className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-amber-700 dark:text-amber-300">
                    <span>
                      当前处于 {currentStage.fullLabel} 阶段，仍在快速迭代中，欢迎试用并反馈建议。
                    </span>
                    <a
                      href="https://github.com/makergain-labs/social-auto-upload-desktop/issues"
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 font-medium underline underline-offset-2 hover:text-amber-800 dark:hover:text-amber-200"
                    >
                      提交建议与反馈
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  </p>
                )}
              </div>
            </CardContent>
          </Card>

          <Card className="overflow-hidden">
            <CardHeader className="border-b border-border/70 px-5 py-3.5">
              <CardTitle className="flex items-center gap-2 text-base">
                <RefreshCw className="h-4 w-4 text-muted-foreground" />
                软件更新
              </CardTitle>
            </CardHeader>
            <CardContent className="divide-y divide-border p-0">
              <div className="flex items-center justify-between gap-4 px-5 py-3">
                <div>
                  <div className="text-sm font-medium">自动检查更新</div>
                  <div className="mt-0.5 text-xs text-muted-foreground">有新版本时自动提醒</div>
                </div>
                <Switch
                  aria-label="自动检查更新"
                  checked={updateState?.settings.auto_check ?? true}
                  disabled={!updateState || updateBusy}
                  onCheckedChange={(checked) => void handleUpdateSetting({ auto_check: checked })}
                />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-4 px-5 py-3">
                <div>
                  <div className="text-sm font-medium">更新版本</div>
                  <div className="mt-0.5 text-xs text-muted-foreground">
                    {(updateState?.settings.channel ?? "stable") === "beta"
                      ? "接收 Alpha / Beta 预览版与正式版更新"
                      : "只接收稳定正式版本"}
                  </div>
                </div>
                <Select
                  aria-label="更新版本"
                  size="sm"
                  value={updateState?.settings.channel ?? "stable"}
                  disabled={!updateState || updateBusy}
                  onChange={(v) => void handleUpdateSetting({ channel: v as UpdateChannel })}
                  className="min-w-[132px] font-medium"
                  options={[
                    { value: "stable", label: "正式版" },
                    { value: "beta", label: "预览版 / 尝鲜版" },
                  ]}
                />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-4 px-5 py-3">
                <div>
                  <div className="text-sm font-medium tabular-nums">
                    当前版本 v{currentVersion}
                  </div>
                  <div className="mt-0.5 text-xs text-muted-foreground">
                    {updateState?.settings.last_checked_at
                      ? `上次检查：${formatBuildTime(updateState.settings.last_checked_at)}`
                      : "尚未检查"}
                  </div>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={!updateState || updateBusy || updateState.status === "checking"}
                  onClick={() => void handleCheckUpdates()}
                >
                  {updateState?.status === "checking" ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="h-3.5 w-3.5" />
                  )}
                  检查更新
                </Button>
              </div>
            </CardContent>

            {updateState && updateState.status !== "idle" && updateState.status !== "checking" && (
              <div className="border-t border-border px-5 py-3.5">
                {updateState.status === "up_to_date" && (
                  <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50/70 px-3 py-2 text-xs text-emerald-800 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-300">
                    <CheckCircle2 className="h-4 w-4 shrink-0" />
                    <span>当前已是最新版本（v{updateState.build.version}）。</span>
                  </div>
                )}

                {updateState.status === "available" && updateState.available_update && (
                  <div className="space-y-3 rounded-lg border border-sky-200 bg-sky-50/50 p-3.5 dark:border-sky-900/60 dark:bg-sky-950/30">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-semibold">
                          发现新版本 v{updateState.available_update.version}
                        </span>
                        <Badge
                          variant={
                            updateState.available_update.channel === "beta" ? "warning" : "info"
                          }
                        >
                          {updateState.available_update.channel === "beta" ? "尝鲜版" : "正式版"}
                        </Badge>
                      </div>
                      {updateState.available_update.published_at && (
                        <span className="text-[11px] text-muted-foreground">
                          {formatBuildTime(updateState.available_update.published_at)}
                        </span>
                      )}
                    </div>
                    {updateState.available_update.notes && (
                      <div className="max-h-44 overflow-y-auto rounded-md border border-border bg-background/80 p-3 text-xs">
                        <MarkdownPreview content={updateState.available_update.notes} />
                      </div>
                    )}
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        size="sm"
                        disabled={updateBusy}
                        onClick={() => void handleDownloadUpdate()}
                      >
                        <Download className="h-3.5 w-3.5" />
                        下载更新
                        {updateState.available_update.asset.size_bytes > 0
                          ? `（${formatBytes(updateState.available_update.asset.size_bytes)}）`
                          : ""}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={updateBusy}
                        onClick={() =>
                          void handleUpdateSetting({
                            skipped_version: updateState.available_update!.version,
                          })
                        }
                      >
                        跳过此版本
                      </Button>
                    </div>
                  </div>
                )}

                {updateState.status === "downloading" && (
                  <div className="space-y-2 rounded-lg border border-border bg-surface-subtle/60 p-3.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="flex items-center gap-2 font-medium">
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        正在下载更新 v{updateState.available_update?.version ?? ""}…
                      </span>
                      <span className="tabular-nums text-muted-foreground">
                        {updateState.download_progress.percent.toFixed(0)}%
                      </span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                      <div
                        className="h-full rounded-full bg-primary transition-all duration-200"
                        style={{ width: `${Math.min(100, updateState.download_progress.percent)}%` }}
                      />
                    </div>
                  </div>
                )}

                {updateState.status === "downloaded" && updateState.available_update && (
                  <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-emerald-200 bg-emerald-50/70 p-3.5 dark:border-emerald-900/60 dark:bg-emerald-950/40">
                    <div className="space-y-1">
                      <div className="flex items-center gap-2 text-sm font-medium text-emerald-900 dark:text-emerald-200">
                        <CheckCircle2 className="h-4 w-4 shrink-0" />
                        v{updateState.available_update.version} 已下载完成
                      </div>
                      {(updateState.download_progress.verified_sha256 ||
                        updateState.download_progress.verified_signature) && (
                        <Badge variant="success">安全校验已通过</Badge>
                      )}
                    </div>
                    <Button size="sm" disabled={updateBusy} onClick={() => void handleInstallUpdate()}>
                      <ShieldCheck className="h-3.5 w-3.5" />
                      立即安装并重启
                    </Button>
                  </div>
                )}

                {updateState.status === "waiting_idle" && (
                  <div className="flex items-center gap-2.5 rounded-lg border border-amber-200 bg-amber-50/70 p-3 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
                    <AlertTriangle className="h-4 w-4 shrink-0" />
                    <span>
                      当前有 {updateState.active_blocking_jobs.length} 个投稿进行中，完成后将自动安装。
                    </span>
                  </div>
                )}

                {updateState.status === "installing" && (
                  <div className="flex items-center gap-2 rounded-lg border border-sky-200 bg-sky-50/70 px-3 py-2 text-xs text-sky-900 dark:border-sky-900/60 dark:bg-sky-950/40 dark:text-sky-200">
                    <Loader2 className="h-4 w-4 shrink-0 animate-spin" />
                    <span>正在启动安装器，软件即将重启…</span>
                  </div>
                )}

                {updateState.status === "error" && (
                  <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50/70 px-3.5 py-2.5 text-xs text-rose-800 dark:border-rose-900/60 dark:bg-rose-950/40 dark:text-rose-200">
                    <div className="flex items-center gap-2">
                      <AlertTriangle className="h-4 w-4 shrink-0" />
                      <span>{friendlyUpdateError(updateState.last_error)}</span>
                    </div>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={updateBusy}
                      onClick={() => void handleCheckUpdates()}
                    >
                      重试
                    </Button>
                  </div>
                )}
              </div>
            )}
          </Card>

          <Card className="overflow-hidden">
            <CardHeader className="border-b border-border/70 px-5 py-3.5">
              <CardTitle className="flex items-center gap-2 text-base">
                <ShieldCheck className="h-4 w-4 text-muted-foreground" />
                隐私与免责声明
              </CardTitle>
            </CardHeader>
            <CardContent className="divide-y divide-border p-0 text-xs leading-relaxed">
              {DISCLAIMER_ITEMS.map((item) => (
                <div key={item.title} className="px-5 py-3">
                  <div className="text-sm font-medium text-foreground">{item.title}</div>
                  <p className="mt-0.5 text-muted-foreground">{item.body}</p>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card className="overflow-hidden">
            <CardHeader className="border-b border-border/70 px-5 py-3.5">
              <CardTitle className="text-base">相关链接</CardTitle>
            </CardHeader>
            <CardContent className="divide-y divide-border p-0">
              {[
                {
                  label: "平台状态页",
                  url: telemetryState?.status_page_url ?? DEFAULT_STATUS_PAGE_URL,
                },
                {
                  label: "项目主页",
                  url: `https://github.com/${updateState?.github_repo ?? "makergain-labs/social-auto-upload-desktop"}`,
                },
                {
                  label: "更新日志",
                  url: `https://github.com/${updateState?.github_repo ?? "makergain-labs/social-auto-upload-desktop"}/releases`,
                },
                {
                  label: "问题反馈",
                  url: `https://github.com/${updateState?.github_repo ?? "makergain-labs/social-auto-upload-desktop"}/issues`,
                },
              ].map((item) => (
                <a
                  key={item.url}
                  href={item.url}
                  target="_blank"
                  rel="noreferrer"
                  className="flex items-center justify-between px-5 py-3 text-sm transition-colors hover:bg-muted/50"
                >
                  <span>{item.label}</span>
                  <ExternalLink className="h-3.5 w-3.5 text-muted-foreground" />
                </a>
              ))}
            </CardContent>
          </Card>
        </div>
        );
      })()}

      {tab === "advanced" && (
        <div className="space-y-4">
          <AiProviderConfigCard
            providers={providers}
            onSaved={onRefresh}
            onNotice={showNotice}
          />
          <AiConnectSection storage={storage} manifest={manifest} onNotice={showNotice} />
        </div>
      )}
      </motion.div>
    </div>
  );
}
