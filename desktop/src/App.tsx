import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertCircle, Download, Loader2, ShieldCheck } from "lucide-react";
import { AccountsView } from "@/components/AccountsView";
import { BatchPublishView } from "@/components/BatchPublishView";
import { BrowserBanner } from "@/components/BrowserBanner";
import { DashboardView } from "@/components/DashboardView";
import { OpenBrowsersBar } from "@/components/OpenBrowsersBar";
import { DISCLAIMER_STORAGE_KEY, DisclaimerDialog, LEGACY_DISCLAIMER_STORAGE_KEY } from "@/components/DisclaimerDialog";
import { DraftsView } from "@/components/DraftsView";
import { LogsView } from "@/components/LogsView";
import { isJobAttention, isJobDraftSaved, isJobDryRun } from "@/components/tasks/taskStatus";
import { MarkdownPreview } from "@/components/MarkdownPreview";
import { PublishComposer, type ComposerLaunch } from "@/components/PublishComposer";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";

type ComposerLaunchInput =
  | { kind: "resume_autosave" }
  | { kind: "new_blank" }
  | { kind: "quick_files"; files: File[] }
  | { kind: "quick_paths"; paths: string[] }
  | { kind: "open_draft"; draft: LocalDraft }
  | { kind: "reuse_dry_run"; batch: PublishBatch };
import type { BrandLogoMood } from "@/components/BrandLogo";
import { SettingsView } from "@/components/SettingsView";
import { DesktopPrompts } from "@/components/DesktopPrompts";
import { Sidebar, type NavKey } from "@/components/Sidebar";
import type { UiFontScalePreset } from "@/components/FontScalePopover";
import { useDaemonSync } from "@/hooks/useDaemonSync";
import { MOTION_TRANSITIONS } from "@/lib/motion";
import { hasUnreadHarvest, saveUnreadHarvest, watchHarvestView } from "@/lib/harvestNotice";
import { getDesktopHost } from "@/lib/runtime";
import { getVersionStage } from "@/lib/version";
import {
  sauApi,
  type LocalDraft,
  type MediaFileInfo,
  type PublishBatch,
} from "@/lib/api";

const UI_FONT_SCALE_STORAGE_KEY = "sau.uiFontScale";
const UI_FONT_SCALE_ORDER: UiFontScalePreset[] = ["auto", "md", "lg", "xl"];
const UI_FONT_SCALE_VALUES: Record<UiFontScalePreset, number> = {
  auto: 1,
  md: 1.08,
  lg: 1.16,
  xl: 1.24,
};

function readInitialFontScale(): UiFontScalePreset {
  try {
    const raw = localStorage.getItem(UI_FONT_SCALE_STORAGE_KEY);
    if (raw === "auto" || raw === "md" || raw === "lg" || raw === "xl") return raw;
  } catch {
    // ignore storage errors
  }
  return "auto";
}

export default function App() {
  const [nav, setNav] = useState<NavKey>("dashboard");
  const [dark, setDark] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [fontScalePreset, setFontScalePreset] = useState<UiFontScalePreset>(readInitialFontScale);
  const {
    health,
    browsers,
    setBrowsers,
    manifest,
    policies,
    groups,
    accounts,
    loginSessions,
    openBrowsers,
    batches,
    providers,
    templates,
    drafts,
    updateState,
    setUpdateState,
    telemetryState,
    setTelemetryState,
    platformStatus,
    setPlatformStatus,
    sseConnected,
    progressMap,
    latestJobLogMap,
    bootError,
    starting,
    hydratedRef,
    seenSuccessIdsRef,
    pendingRetryJobsRef,
    refreshAll,
    refreshTemplates,
    refreshDrafts,
    refreshOpenBrowsers,
    upsertLoginSession,
    upsertLoginSessions,
  } = useDaemonSync();
  const [disclaimerOpen, setDisclaimerOpen] = useState(false);
  const [disclaimerRequired, setDisclaimerRequired] = useState(false);
  const [updatePromptOpen, setUpdatePromptOpen] = useState(false);
  const [focusedLogBatchId, setFocusedLogBatchId] = useState<string | null>(null);
  const [focusedLogJobId, setFocusedLogJobId] = useState<string | null>(null);
  const [focusedLogOnlyAttention, setFocusedLogOnlyAttention] = useState(false);
  const [focusedLogViewMode, setFocusedLogViewMode] = useState<"list" | "calendar" | null>(null);
  const [composerLaunch, setComposerLaunch] = useState<ComposerLaunch | null>(null);
  const [pendingBatchVideos, setPendingBatchVideos] = useState<MediaFileInfo[] | null>(null);
  const launchSeqRef = useRef(0);
  const [publishBurstKey, setPublishBurstKey] = useState(0);
  const [unreadHarvest, setUnreadHarvest] = useState<{ restored: boolean } | null>(
    () => hasUnreadHarvest() ? { restored: true } : null,
  );
  const [settingsInitialTab, setSettingsInitialTab] = useState<string | undefined>(undefined);
  const [settingsInitialLogAccountId, setSettingsInitialLogAccountId] = useState<string | null>(null);
  const [updatePromptBusy, setUpdatePromptBusy] = useState(false);
  const promptedUpdateVersionRef = useRef<string | null>(null);

  const openComposer = useCallback((intent: ComposerLaunchInput) => {
    launchSeqRef.current += 1;
    setComposerLaunch({ ...intent, seq: launchSeqRef.current } as ComposerLaunch);
    setNav("publish");
  }, []);

  const appVersion =
    updateState?.build.version ?? health?.version ?? manifest?.adapter_version ?? "0.1.0-alpha.6";
  const versionStage = getVersionStage(appVersion);

  useEffect(() => {
    document.title = versionStage.shortLabel
      ? `撒豆自动投稿 · ${versionStage.shortLabel}`
      : "撒豆自动投稿";
  }, [versionStage.shortLabel]);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
  }, [dark]);

  useEffect(() => {
    document.documentElement.style.setProperty(
      "--ui-font-scale",
      String(UI_FONT_SCALE_VALUES[fontScalePreset]),
    );
    try {
      localStorage.setItem(UI_FONT_SCALE_STORAGE_KEY, fontScalePreset);
    } catch {
      // ignore storage errors
    }
  }, [fontScalePreset]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.altKey) return;
      if (event.key === "=" || event.key === "+") {
        event.preventDefault();
        setFontScalePreset((curr) => {
          const idx = UI_FONT_SCALE_ORDER.indexOf(curr);
          return UI_FONT_SCALE_ORDER[Math.min(UI_FONT_SCALE_ORDER.length - 1, idx + 1)];
        });
      } else if (event.key === "-" || event.key === "_") {
        event.preventDefault();
        setFontScalePreset((curr) => {
          const idx = UI_FONT_SCALE_ORDER.indexOf(curr);
          return UI_FONT_SCALE_ORDER[Math.max(0, idx - 1)];
        });
      } else if (event.key === "0") {
        event.preventDefault();
        setFontScalePreset("auto");
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onError = (event: ErrorEvent) => {
      sauApi.reportClientError({
        source: "window.error",
        message: event.message || "Uncaught frontend error",
        stack: event.error instanceof Error ? event.error.stack : undefined,
        context: {
          filename: event.filename,
          lineno: event.lineno,
          colno: event.colno,
        },
      });
    };
    const onRejection = (event: PromiseRejectionEvent) => {
      const reason = event.reason;
      sauApi.reportClientError({
        source: "unhandledrejection",
        message: reason instanceof Error ? reason.message : String(reason ?? "Unhandled rejection"),
        stack: reason instanceof Error ? reason.stack : undefined,
      });
    };
    window.addEventListener("error", onError);
    window.addEventListener("unhandledrejection", onRejection);
    return () => {
      window.removeEventListener("error", onError);
      window.removeEventListener("unhandledrejection", onRejection);
    };
  }, []);

  useEffect(() => {
    if (getDesktopHost().runtime !== "tauri") return;
    const onDocumentClick = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0) return;
      const target = event.target as Element | null;
      const anchor = target?.closest("a[href]") as HTMLAnchorElement | null;
      if (!anchor || anchor.hasAttribute("download")) return;
      const rawHref = (anchor.getAttribute("href") ?? "").trim();
      if (!/^https?:\/\//i.test(rawHref)) return;
      event.preventDefault();
      void sauApi.openExternalUrl(rawHref);
    };
    document.addEventListener("click", onDocumentClick);
    return () => document.removeEventListener("click", onDocumentClick);
  }, []);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const syncCollapse = () => {
      if (window.innerWidth <= 1024) {
        setSidebarCollapsed(true);
      } else if (window.innerWidth > 1180) {
        setSidebarCollapsed(false);
      }
    };
    syncCollapse();
    window.addEventListener("resize", syncCollapse);
    return () => window.removeEventListener("resize", syncCollapse);
  }, []);

  useEffect(() => {
    let localAck = false;
    try {
      localAck = Boolean(
        localStorage.getItem(DISCLAIMER_STORAGE_KEY) ||
          localStorage.getItem(LEGACY_DISCLAIMER_STORAGE_KEY),
      );
      if (!localAck) {
        setDisclaimerRequired(true);
        setDisclaimerOpen(true);
      }
    } catch {
      // ignore storage errors
    }
    if (!localAck) {
      let cancelled = false;
      void sauApi
        .getKv<{ acknowledged?: boolean }>("ui.disclaimer_ack")
        .then((item) => {
          if (cancelled || !item?.value?.acknowledged) return;
          try {
            localStorage.setItem(DISCLAIMER_STORAGE_KEY, "1");
          } catch {
            // ignore
          }
          setDisclaimerRequired(false);
          setDisclaimerOpen(false);
        })
        .catch(() => {});
      return () => {
        cancelled = true;
      };
    }
  }, []);

  const acceptDisclaimer = () => {
    try {
      localStorage.setItem(DISCLAIMER_STORAGE_KEY, "1");
    } catch {
      // ignore
    }
    void sauApi.setKv("ui.disclaimer_ack", { acknowledged: true }, 1).catch(() => {});
    setDisclaimerRequired(false);
    setDisclaimerOpen(false);
  };

  const handleReloginAndRetry = useCallback(
    async (accountId: string, jobId?: string) => {
      if (jobId) {
        pendingRetryJobsRef.current.set(accountId, jobId);
      }
      setNav("accounts");
      try {
        const sess = await sauApi.startAccountLogin(accountId);
        upsertLoginSession(sess);
        if (sess.status === "failed" && jobId) {
          pendingRetryJobsRef.current.delete(accountId);
        }
      } catch {
        if (jobId) {
          pendingRetryJobsRef.current.delete(accountId);
        }
      }
    },
    [pendingRetryJobsRef, upsertLoginSession],
  );

  const waitingDraftCount = useMemo(
    () => batches.reduce((n, b) => n + b.jobs.filter(isJobDraftSaved).length, 0),
    [batches],
  );
  const attentionCount = useMemo(() => {
    let cnt = 0;
    for (const b of batches) {
      for (const j of b.jobs) {
        if (isJobAttention(j)) cnt += 1;
      }
    }
    return cnt;
  }, [batches]);

  const publishingCount = useMemo(() => {
    let cnt = 0;
    for (const b of batches) {
      for (const j of b.jobs) {
        if (!j.paused && (j.status === "validating" || j.status === "running")) cnt += 1;
      }
    }
    return cnt;
  }, [batches]);

  useEffect(() => {
    if (!hydratedRef.current) return;
    let newSuccess = false;
    const seen = seenSuccessIdsRef.current;
    for (const b of batches) {
      for (const j of b.jobs) {
        if (j.status === "success" && !isJobDryRun(j) && !seen.has(j.id)) {
          // Saved to the platform's drafts: the user still has to publish it.
          if (isJobDraftSaved(j)) continue;
          seen.add(j.id);
          newSuccess = true;
        }
      }
    }
    if (newSuccess) {
      saveUnreadHarvest(true);
      setUnreadHarvest({ restored: false });
    }
  }, [batches, hydratedRef, seenSuccessIdsRef]);

  const logoMood: BrandLogoMood =
    publishingCount > 0 ? "publishing" : unreadHarvest ? "harvest" : "idle";

  useEffect(() => {
    if (!unreadHarvest || logoMood !== "harvest") return;
    return watchHarvestView(unreadHarvest.restored, () => {
      saveUnreadHarvest(false);
      setUnreadHarvest(null);
    });
  }, [unreadHarvest, logoMood]);

  // Local click previews stay in the sidebar. Only real state changes reach the OS.
  useEffect(() => {
    getDesktopHost().setBrandMood(logoMood).catch((error) => {
      console.warn("无法切换系统投稿图标", error);
    });
  }, [logoMood]);

  const hasUpdateAvailable = Boolean(
    updateState && ["available", "downloaded", "waiting_idle"].includes(updateState.status),
  );

  // Prompt once per session per new version when user opens the app.
  useEffect(() => {
    if (disclaimerOpen) return;
    if (!updateState || !updateState.available_update) return;
    if (updateState.status !== "available" && updateState.status !== "downloaded") return;
    const ver = updateState.available_update.version;
    if (!ver || promptedUpdateVersionRef.current === ver) return;
    promptedUpdateVersionRef.current = ver;
    setUpdatePromptOpen(true);
  }, [disclaimerOpen, updateState]);

  const expiredAccountCount = useMemo(
    () => accounts.filter((a) => a.health_status === "auth_required").length,
    [accounts],
  );

  const openLogs = (
    batchId?: string,
    jobId?: string,
    onlyAttention = false,
    viewMode?: "list" | "calendar",
  ) => {
    setFocusedLogBatchId(batchId ?? null);
    setFocusedLogJobId(jobId ?? null);
    setFocusedLogOnlyAttention(onlyAttention);
    setFocusedLogViewMode(viewMode ?? null);
    setNav("logs");
  };

  const handleSelectNav = useCallback(
    (next: NavKey) => {
      if (next === "publish") {
        openComposer({ kind: "new_blank" });
        return;
      }
      if (next === "drafts") {
        void refreshDrafts();
      }
      setNav(next);
    },
    [openComposer, refreshDrafts],
  );

  return (
    <div className="flex h-screen overflow-hidden bg-background text-foreground">
      <Sidebar
        active={nav}
        onSelect={handleSelectNav}
        onOpenAttentionLogs={() => openLogs(undefined, undefined, true, "list")}
        health={health}
        sseConnected={sseConnected}
        dark={dark}
        onToggleTheme={() => setDark((d) => !d)}
        onOpenDisclaimer={() => {
          setDisclaimerRequired(false);
          setDisclaimerOpen(true);
        }}
        collapsed={sidebarCollapsed}
        onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
        draftCount={drafts.length}
        waitingDraftCount={waitingDraftCount}
        attentionCount={attentionCount}
        expiredAccountCount={expiredAccountCount}
        hasUpdateAvailable={hasUpdateAvailable}
        publishingCount={publishingCount}
        publishBurstKey={publishBurstKey}
        logoMood={logoMood}
        telemetryState={telemetryState}
        fontScalePreset={fontScalePreset}
        onSelectFontScale={setFontScalePreset}
        appVersion={appVersion}
        onOpenAbout={() => {
          setSettingsInitialTab("about");
          setNav("settings");
        }}
      />

      <div className="flex h-screen min-w-0 flex-1 flex-col overflow-hidden">
        <OpenBrowsersBar
          openBrowsers={openBrowsers}
          accounts={accounts}
          onSyncList={refreshOpenBrowsers}
          onNavigateAccounts={() => handleSelectNav("accounts")}
        />
        <main className="bg-studio-canvas relative flex-1 overflow-y-auto px-5 py-5 sm:px-7">
          <div className={nav === "logs" || nav === "accounts" ? "mx-auto max-w-[1440px]" : "mx-auto max-w-6xl"}>
          <AnimatePresence initial={false}>
            {starting && !bootError && (
              <motion.div
                key="starting"
                role="status"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1, transition: { delay: 1 } }}
                exit={{ opacity: 0, transition: MOTION_TRANSITIONS.exit }}
                className="mb-5 flex items-center gap-2 rounded-xl border border-border bg-card px-4 py-3 text-xs text-muted-foreground"
              >
                <Loader2 className="h-4 w-4 shrink-0 animate-spin" />
                <span>正在启动，第一次打开可能要半分钟，请稍等。</span>
              </motion.div>
            )}
            {bootError && (
              <motion.div
                key="boot-error"
                initial={{ opacity: 0, y: -6 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -4, transition: MOTION_TRANSITIONS.exit }}
                transition={MOTION_TRANSITIONS.disclosure}
                className="mb-5 flex items-center gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-700 dark:border-rose-900 dark:bg-rose-950/50 dark:text-rose-300"
              >
                <AlertCircle className="h-4 w-4 shrink-0" />
                <span>连接本机服务失败：{bootError}</span>
              </motion.div>
            )}
          </AnimatePresence>

          <BrowserBanner
            info={browsers}
            onConfigureBrowser={() => {
              setSettingsInitialTab("general");
              setNav("settings");
            }}
            onRecheck={refreshAll}
          />

          <motion.div
            key={nav}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={MOTION_TRANSITIONS.page}
          >
              {nav === "dashboard" && (
                <DashboardView
                  batches={batches}
                  groups={groups}
                  accounts={accounts}
                  drafts={drafts}
                  progressMap={progressMap}
                  onRefresh={refreshAll}
                  onOpenLogsCenter={(batchId, jobId, onlyAttention) =>
                    openLogs(batchId, jobId, onlyAttention, "list")
                  }
                  onNavigateCalendar={() => openLogs(undefined, undefined, false, "calendar")}
                  onOpenDraft={(draft) => openComposer({ kind: "open_draft", draft })}
                  onNavigateDrafts={() => {
                    void refreshDrafts();
                    setNav("drafts");
                  }}
                  onOpenAiSettings={() => {
                    setSettingsInitialTab("advanced");
                    setNav("settings");
                  }}
                />
              )}
              {nav === "publish" && (
                <PublishComposer
                  groups={groups}
                  accounts={accounts}
                  policies={policies}
                  templates={templates}
                  providers={providers}
                  onRefreshProviders={() => void refreshAll()}
                  platformStatus={platformStatus}
                  telemetryState={telemetryState}
                  launch={composerLaunch}
                  onConsumedInit={() => setComposerLaunch(null)}
                  onSubmitted={(created) => {
                    setPublishBurstKey((k) => k + 1);
                    void refreshAll();
                    openLogs(created.id);
                  }}
                  onRefreshAccounts={() => void refreshAll()}
                  onRefreshTemplates={() => void refreshTemplates()}
                  onRefreshDrafts={refreshDrafts}
                  onSendToBatch={(videos) => {
                    setPendingBatchVideos(videos);
                    setNav("batch");
                  }}
                />
              )}
              {nav === "batch" && (
                <BatchPublishView
                  groups={groups}
                  accounts={accounts}
                  policies={policies}
                  templates={templates}
                  platformStatus={platformStatus}
                  telemetryState={telemetryState}
                  initialVideos={pendingBatchVideos}
                  onConsumedInitial={() => setPendingBatchVideos(null)}
                  onSubmitted={() => {
                    setPublishBurstKey((k) => k + 1);
                    void refreshAll();
                    openLogs(undefined, undefined, false, "list");
                  }}
                  onRefreshTemplates={() => void refreshTemplates()}
                  onRefreshDrafts={refreshDrafts}
                />
              )}
              {nav === "drafts" && (
                <DraftsView
                  drafts={drafts}
                  batches={batches}
                  accounts={accounts}
                  policies={policies}
                  manifest={manifest}
                  onRefresh={() => void refreshAll()}
                  onOpenDraft={(draft) => openComposer({ kind: "open_draft", draft })}
                  onOpenLogs={(batchId, jobId) => openLogs(batchId, jobId, false, "list")}
                  onNewPublish={() => openComposer({ kind: "new_blank" })}
                />
              )}
              {nav === "accounts" && (
                <AccountsView
                  groups={groups}
                  accounts={accounts}
                  policies={policies}
                  loginSessions={loginSessions}
                  onLoginSessionUpdate={upsertLoginSession}
                  onLoginSessionsSync={upsertLoginSessions}
                  onRefresh={() => void refreshAll()}
                  onOpenSystemLogs={(accountId) => {
                    setSettingsInitialTab("logs");
                    setSettingsInitialLogAccountId(accountId ?? null);
                    setNav("settings");
                  }}
                />
              )}
              {nav === "logs" && (
                <LogsView
                  batches={batches}
                  groups={groups}
                  accounts={accounts}
                  policies={policies}
                  manifest={manifest}
                  telemetryState={telemetryState}
                  onTelemetryStateChange={setTelemetryState}
                  initialBatchId={focusedLogBatchId}
                  initialJobId={focusedLogJobId}
                  initialOnlyAttention={focusedLogOnlyAttention}
                  initialViewMode={focusedLogViewMode}
                  onRefresh={() => void refreshAll()}
                  onClearFocus={() => {
                    setFocusedLogBatchId(null);
                    setFocusedLogJobId(null);
                    setFocusedLogOnlyAttention(false);
                    setFocusedLogViewMode(null);
                  }}
                  onReuseDryRun={(batch) => openComposer({ kind: "reuse_dry_run", batch })}
                  onReloginAndRetry={(accountId, jobId) => void handleReloginAndRetry(accountId, jobId)}
                  progressMap={progressMap}
                  latestJobLogMap={latestJobLogMap}
                />
              )}
              {nav === "settings" && (
                <SettingsView
                  manifest={manifest}
                  policies={policies}
                  accounts={accounts}
                  batches={batches}
                  providers={providers}
                  browsers={browsers}
                  onBrowsersChange={setBrowsers}
                  onRefresh={() => void refreshAll()}
                  updateState={updateState}
                  onUpdateStateChange={setUpdateState}
                  telemetryState={telemetryState}
                  onTelemetryStateChange={setTelemetryState}
                  platformStatus={platformStatus}
                  onPlatformStatusChange={setPlatformStatus}
                  initialTab={settingsInitialTab}
                  onConsumedInitialTab={() => setSettingsInitialTab(undefined)}
                  initialLogAccountId={settingsInitialLogAccountId}
                  onClearInitialLogAccount={() => setSettingsInitialLogAccountId(null)}
                />
              )}
            </motion.div>
        </div>
        </main>
      </div>

      <DesktopPrompts batches={batches} policies={policies} />

      <DisclaimerDialog
        open={disclaimerOpen}
        requireAck={disclaimerRequired}
        appVersion={appVersion}
        onAccept={acceptDisclaimer}
        onClose={() => setDisclaimerOpen(false)}
      />

      <Dialog
        open={updatePromptOpen && Boolean(updateState?.available_update)}
        onClose={() => {
          if (!updatePromptBusy) setUpdatePromptOpen(false);
        }}
        title={
          updateState?.available_update
            ? `发现新版本 v${updateState.available_update.version}`
            : "发现新版本"
        }
        description={`当前版本 v${appVersion}，是否现在更新？`}
      >
        <div className="space-y-3 text-xs">
          {updateState?.available_update?.notes && (
            <div className="max-h-40 overflow-y-auto rounded-lg border border-border bg-surface-subtle/60 p-3">
              <MarkdownPreview content={updateState.available_update.notes} />
            </div>
          )}
          <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
            <Button
              variant="ghost"
              size="sm"
              disabled={updatePromptBusy}
              onClick={async () => {
                const ver = updateState?.available_update?.version;
                if (!ver) return;
                setUpdatePromptBusy(true);
                try {
                  const next = await sauApi.saveUpdateSettings({ skipped_version: ver });
                  setUpdateState(next);
                  setUpdatePromptOpen(false);
                } finally {
                  setUpdatePromptBusy(false);
                }
              }}
            >
              跳过此版本
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={updatePromptBusy}
              onClick={() => setUpdatePromptOpen(false)}
            >
              稍后再说
            </Button>
            <Button
              size="sm"
              disabled={updatePromptBusy}
              onClick={async () => {
                setUpdatePromptBusy(true);
                try {
                  if (updateState?.status === "downloaded") {
                    const res = await sauApi.installUpdate(false);
                    setUpdateState(res.state);
                    setUpdatePromptOpen(false);
                    if (res.launched && res.should_quit_app) {
                      setTimeout(() => {
                        void sauApi.quitApp();
                      }, 400);
                    }
                  } else {
                    setUpdatePromptOpen(false);
                    setSettingsInitialTab("about");
                    setNav("settings");
                    const next = await sauApi.downloadUpdate();
                    setUpdateState(next);
                  }
                } finally {
                  setUpdatePromptBusy(false);
                }
              }}
            >
              {updateState?.status === "downloaded" ? (
                <>
                  <ShieldCheck className="h-3.5 w-3.5" />
                  立即安装并重启
                </>
              ) : (
                <>
                  <Download className="h-3.5 w-3.5" />
                  下载并更新
                </>
              )}
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
