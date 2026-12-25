import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertCircle, Download, ShieldCheck } from "lucide-react";
import { AccountsView } from "@/components/AccountsView";
import { BatchPublishView } from "@/components/BatchPublishView";
import { BrowserBanner } from "@/components/BrowserBanner";
import { DashboardView } from "@/components/DashboardView";
import { OpenBrowsersBar } from "@/components/OpenBrowsersBar";
import { DISCLAIMER_STORAGE_KEY, DisclaimerDialog, LEGACY_DISCLAIMER_STORAGE_KEY } from "@/components/DisclaimerDialog";
import { DraftsView } from "@/components/DraftsView";
import { LogsView } from "@/components/LogsView";
import { isJobAttention } from "@/components/tasks/taskStatus";
import { MarkdownPreview } from "@/components/MarkdownPreview";
import { PublishComposer, type ComposerLaunch } from "@/components/PublishComposer";
import { readDevDryRunEnabled } from "@/components/composer/draftStorage";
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
import { Sidebar, type NavKey } from "@/components/Sidebar";
import type { UiFontScalePreset } from "@/components/FontScalePopover";
import { formatLogMessage } from "@/lib/logFormat";
import { getVersionStage } from "@/lib/version";
import { getDesktopBridge, isElectronRuntime, type EmbeddedBrowserTab } from "@/lib/desktopBridge";
import {
  mergeLoginSession,
  sauApi,
  subscribeEvents,
  type Account,
  type AccountGroup,
  type AIProvider,
  type BrowserListResponse,
  type EngineManifest,
  type HealthInfo,
  type LocalDraft,
  type LoginSessionInfo,
  type MediaFileInfo,
  type OpenBrowserItem,
  type PlatformLiveStatusResponse,
  type PlatformPolicyItem,
  type PublishBatch,
  type PublishTemplate,
  type TelemetryStateResponse,
  type UpdateStateResponse,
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
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [browsers, setBrowsers] = useState<BrowserListResponse | null>(null);
  const [manifest, setManifest] = useState<EngineManifest | null>(null);
  const [policies, setPolicies] = useState<Record<string, PlatformPolicyItem>>({});
  const [groups, setGroups] = useState<AccountGroup[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [loginSessions, setLoginSessions] = useState<Record<string, LoginSessionInfo>>({});
  const [openBrowsers, setOpenBrowsers] = useState<OpenBrowserItem[]>([]);
  const [embeddedTabs, setEmbeddedTabs] = useState<EmbeddedBrowserTab[]>([]);
  const [activeEmbeddedTabId, setActiveEmbeddedTabId] = useState<string | null>(null);
  const [pickerOverlayOpen, setPickerOverlayOpen] = useState(false);
  const browserHostRef = useRef<HTMLDivElement | null>(null);
  const electronMode = useMemo(() => isElectronRuntime(), []);
  const [batches, setBatches] = useState<PublishBatch[]>([]);
  const [providers, setProviders] = useState<AIProvider[]>([]);
  const [templates, setTemplates] = useState<PublishTemplate[]>([]);
  const [drafts, setDrafts] = useState<LocalDraft[]>([]);
  const [updateState, setUpdateState] = useState<UpdateStateResponse | null>(null);
  const [telemetryState, setTelemetryState] = useState<TelemetryStateResponse | null>(null);
  const [platformStatus, setPlatformStatus] = useState<PlatformLiveStatusResponse | null>(null);
  const [sseConnected, setSseConnected] = useState(false);
  const [progressMap, setProgressMap] = useState<
    Record<string, { percent: number; phase: string; message?: string }>
  >({});
  const [latestJobLogMap, setLatestJobLogMap] = useState<Record<string, string>>({});
  const [focusedLogBatchId, setFocusedLogBatchId] = useState<string | null>(null);
  const [focusedLogJobId, setFocusedLogJobId] = useState<string | null>(null);
  const [focusedLogOnlyAttention, setFocusedLogOnlyAttention] = useState(false);
  const [focusedLogViewMode, setFocusedLogViewMode] = useState<"list" | "calendar" | null>(null);
  const [composerLaunch, setComposerLaunch] = useState<ComposerLaunch | null>(null);
  const [pendingBatchVideos, setPendingBatchVideos] = useState<MediaFileInfo[] | null>(null);
  const launchSeqRef = useRef(0);
  const refreshTimerRef = useRef<number | null>(null);
  const activeEpochRef = useRef<string | null>(null);
  const retiredEpochsRef = useRef<Set<string>>(new Set());
  const listReqGenRef = useRef<number>(0);
  const hydratedRef = useRef(false);
  const seenSuccessIdsRef = useRef<Set<string>>(new Set());
  const harvestTimerRef = useRef<number | null>(null);
  const [publishBurstKey, setPublishBurstKey] = useState(0);
  const [harvestActive, setHarvestActive] = useState(false);
  const [bootError, setBootError] = useState<string | null>(null);
  const [disclaimerOpen, setDisclaimerOpen] = useState(false);
  const [disclaimerRequired, setDisclaimerRequired] = useState(false);
  const [settingsInitialTab, setSettingsInitialTab] = useState<string | undefined>(undefined);
  const [settingsInitialLogAccountId, setSettingsInitialLogAccountId] = useState<string | null>(null);
  const devDryRunEnabled = useMemo(() => readDevDryRunEnabled(), []);
  const [updatePromptOpen, setUpdatePromptOpen] = useState(false);
  const [updatePromptBusy, setUpdatePromptBusy] = useState(false);
  const promptedUpdateVersionRef = useRef<string | null>(null);
  const pendingRetryJobsRef = useRef<Map<string, string>>(new Map());

  const openComposer = useCallback((intent: ComposerLaunchInput) => {
    launchSeqRef.current += 1;
    setComposerLaunch({ ...intent, seq: launchSeqRef.current } as ComposerLaunch);
    setNav("publish");
  }, []);

  const appVersion =
    updateState?.build.version ?? health?.version ?? manifest?.adapter_version ?? "0.1.0-alpha.2";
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
    if (typeof window === "undefined" || !("__TAURI_INTERNALS__" in window)) return;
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

  const refreshTemplates = useCallback(async () => {
    try {
      setTemplates(await sauApi.listTemplates());
    } catch {
      // ignore
    }
  }, []);

  const refreshDrafts = useCallback(async () => {
    try {
      setDrafts(await sauApi.listDrafts());
    } catch {
      // ignore
    }
  }, []);

  const refreshOpenBrowsers = useCallback(async () => {
    const items = await sauApi.listOpenBrowsers();
    setOpenBrowsers(Array.isArray(items) ? items : []);
  }, []);

  const upsertLoginSession = useCallback((session: LoginSessionInfo) => {
    const incomingEpoch = session.daemon_epoch;
    let epochReplaced = false;
    if (incomingEpoch) {
      if (retiredEpochsRef.current.has(incomingEpoch)) {
        return;
      }
      if (activeEpochRef.current && activeEpochRef.current !== incomingEpoch) {
        retiredEpochsRef.current.add(activeEpochRef.current);
        epochReplaced = true;
      }
      activeEpochRef.current = incomingEpoch;
    }
    setLoginSessions((prev) => {
      const base = epochReplaced ? {} : prev;
      return {
        ...base,
        [session.account_id]: mergeLoginSession(base[session.account_id], session),
      };
    });
    const pendingJobId = pendingRetryJobsRef.current.get(session.account_id);
    if (pendingJobId) {
      if (session.status === "succeeded") {
        pendingRetryJobsRef.current.delete(session.account_id);
        void sauApi
          .retryJob(pendingJobId)
          .catch(() => {})
          .finally(() => {
            void refreshAllRef.current?.();
          });
      } else if (session.status === "failed" || session.status === "cancelled") {
        pendingRetryJobsRef.current.delete(session.account_id);
      }
    }
  }, []);

  const refreshAllRef = useRef<(() => Promise<void>) | null>(null);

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
    [upsertLoginSession],
  );

  const upsertLoginSessions = useCallback((list: LoginSessionInfo[], reqGen?: number) => {
    if (reqGen !== undefined && reqGen < listReqGenRef.current) {
      return;
    }
    const epoch = list.find((item) => Boolean(item.daemon_epoch))?.daemon_epoch;
    if (epoch) {
      if (retiredEpochsRef.current.has(epoch)) {
        return;
      }
      if (activeEpochRef.current && activeEpochRef.current !== epoch) {
        retiredEpochsRef.current.add(activeEpochRef.current);
      }
      activeEpochRef.current = epoch;
    }
    setLoginSessions((prev) => {
      // Ignore delayed epoch-less empty lists when we already track an active daemon epoch.
      if (list.length === 0 && reqGen !== undefined && reqGen < listReqGenRef.current) {
        return prev;
      }
      const next: Record<string, LoginSessionInfo> = {};
      for (const item of list) {
        if (item.daemon_epoch && retiredEpochsRef.current.has(item.daemon_epoch)) continue;
        next[item.account_id] = mergeLoginSession(prev[item.account_id], item);
      }
      return next;
    });
  }, []);

  const statusReqGenRef = useRef(0);
  const refreshPlatformStatus = useCallback(async () => {
    const reqGen = ++statusReqGenRef.current;
    try {
      const pstat = await sauApi.getPlatformStatus({ window: "24h" });
      if (reqGen === statusReqGenRef.current && pstat) {
        setPlatformStatus(pstat);
      }
    } catch {
      // Community status is strictly best-effort and must never stall local daemon refreshes.
    }
  }, []);

  const refreshAll = useCallback(async () => {
    const listGen = ++listReqGenRef.current;
    try {
      const [h, b, m, pol, g, a, bat, p, tpls, dfts, upd, tel, lss, obs] = await Promise.all([
        sauApi.health(),
        sauApi.browsers(),
        sauApi.manifest(),
        sauApi.getPolicies(),
        sauApi.listGroups(),
        sauApi.listAccounts(),
        sauApi.listBatches(),
        sauApi.listAIProviders(),
        sauApi.listTemplates().catch(() => [] as PublishTemplate[]),
        sauApi.listDrafts().catch(() => [] as LocalDraft[]),
        sauApi.getUpdateState().catch(() => null),
        sauApi.getTelemetryState().catch(() => null),
        sauApi.listLoginSessions().catch(() => null),
        sauApi.listOpenBrowsers().catch(() => null),
      ]);
      if (listGen !== listReqGenRef.current) {
        return;
      }
      setHealth(h);
      setBrowsers(b);
      setManifest(m);
      setPolicies(pol);
      setGroups(g);
      setAccounts(a);
      if (lss !== null) {
        upsertLoginSessions(lss, listGen);
      }
      if (obs !== null) {
        setOpenBrowsers(Array.isArray(obs) ? obs : []);
      }
      setBatches(bat);
      if (!hydratedRef.current) {
        const seeded = seenSuccessIdsRef.current;
        for (const b of bat) {
          for (const j of b.jobs) {
            const isDry = Boolean(j.payload?.dry_run) || Boolean(j.work_id?.startsWith("dryrun_"));
            if (!isDry && j.status === "success") seeded.add(j.id);
          }
        }
        hydratedRef.current = true;
      }
      setProviders(p);
      setTemplates(tpls);
      setDrafts(dfts);
      if (upd) setUpdateState(upd);
      if (tel) setTelemetryState(tel);
      setBootError(null);
    } catch (err) {
      if (listGen === listReqGenRef.current) {
        setBootError(err instanceof Error ? err.message : String(err));
      }
    }
  }, []);

  useEffect(() => {
    refreshAllRef.current = refreshAll;
  }, [refreshAll]);

  const scheduleRefreshAll = useCallback(() => {
    if (refreshTimerRef.current !== null) return;
    refreshTimerRef.current = window.setTimeout(() => {
      refreshTimerRef.current = null;
      void refreshAll();
    }, 400);
  }, [refreshAll]);

  useEffect(() => {
    void refreshAll();
    void refreshPlatformStatus();
    const controller = new AbortController();
    void subscribeEvents(
      (eventName, data) => {
        if (eventName === "update_status") {
          setUpdateState(data as unknown as UpdateStateResponse);
          return;
        }
        if (eventName === "telemetry_settings_updated") {
          setTelemetryState(data as unknown as TelemetryStateResponse);
          return;
        }
        if (eventName === "platform_status_updated") {
          setPlatformStatus(data as unknown as PlatformLiveStatusResponse);
          return;
        }
        if (eventName === "account_deleted" && typeof data.id === "string") {
          const deletedId = data.id;
          setLoginSessions((prev) => {
            if (!(deletedId in prev)) return prev;
            const next = { ...prev };
            delete next[deletedId];
            return next;
          });
          scheduleRefreshAll();
          return;
        }
        if (eventName === "open_browsers_updated") {
          setOpenBrowsers(Array.isArray(data.items) ? (data.items as OpenBrowserItem[]) : []);
          return;
        }
        if (eventName === "login_session_updated" && typeof data.account_id === "string") {
          const session = data as unknown as LoginSessionInfo;
          upsertLoginSession(session);
          if (session.status === "succeeded" || session.status === "failed") {
            scheduleRefreshAll();
          }
          return;
        }
        if (eventName === "job_progress" && typeof data.job_id === "string") {
          setProgressMap((prev) => ({
            ...prev,
            [data.job_id as string]: {
              percent: Number(data.percent ?? 0),
              phase: String(data.phase ?? "running"),
              message: data.message ? String(data.message) : undefined,
            },
          }));
          return;
        }
        if (eventName === "job_log" && typeof data.job_id === "string") {
          const cleanMsg = formatLogMessage(String(data.message ?? ""));
          if (cleanMsg && !cleanMsg.startsWith("调用执行引擎：")) {
            setLatestJobLogMap((prev) => ({
              ...prev,
              [data.job_id as string]: cleanMsg,
            }));
          }
          return;
        }
        if (eventName === "job_updated" && typeof data.id === "string" && typeof data.batch_id === "string") {
          const updatedJob = data as unknown as PublishBatch["jobs"][number];
          if (["success", "failed", "cancelled", "unknown"].includes(updatedJob.status)) {
            setProgressMap((prev) => {
              if (!(updatedJob.id in prev)) return prev;
              const next = { ...prev };
              delete next[updatedJob.id];
              return next;
            });
          }
          setBatches((prev) =>
            prev.map((b) =>
              b.id === updatedJob.batch_id
                ? { ...b, jobs: b.jobs.map((j) => (j.id === updatedJob.id ? { ...j, ...updatedJob } : j)) }
                : b,
            ),
          );
          scheduleRefreshAll();
          return;
        }
        scheduleRefreshAll();
      },
      setSseConnected,
      controller.signal,
    );
    return () => {
      controller.abort();
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
        refreshTimerRef.current = null;
      }
    };
  }, [refreshAll, refreshPlatformStatus, scheduleRefreshAll]);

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
    let newSuccessCount = 0;
    const seen = seenSuccessIdsRef.current;
    for (const b of batches) {
      for (const j of b.jobs) {
        const isDry = Boolean(j.payload?.dry_run) || Boolean(j.work_id?.startsWith("dryrun_"));
        if (!isDry && j.status === "success" && !seen.has(j.id)) {
          seen.add(j.id);
          newSuccessCount += 1;
        }
      }
    }
    if (publishingCount > 0) {
      if (harvestTimerRef.current !== null) {
        window.clearTimeout(harvestTimerRef.current);
        harvestTimerRef.current = null;
      }
      setHarvestActive(false);
    } else if (newSuccessCount > 0) {
      setHarvestActive(true);
      if (harvestTimerRef.current !== null) {
        window.clearTimeout(harvestTimerRef.current);
      }
      harvestTimerRef.current = window.setTimeout(() => {
        harvestTimerRef.current = null;
        setHarvestActive(false);
      }, 12000);
    }
  }, [batches, publishingCount]);

  useEffect(() => {
    return () => {
      if (harvestTimerRef.current !== null) {
        window.clearTimeout(harvestTimerRef.current);
        harvestTimerRef.current = null;
      }
    };
  }, []);

  const logoMood: BrandLogoMood =
    publishingCount > 0 ? "publishing" : harvestActive ? "harvest" : "idle";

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
      if (electronMode) {
        void getDesktopBridge()?.browserTabs.hideAll();
      }
      if (next === "publish") {
        openComposer({ kind: "new_blank" });
        return;
      }
      if (next === "drafts") {
        void refreshDrafts();
      }
      setNav(next);
    },
    [electronMode, openComposer, refreshDrafts],
  );

  // Sync Electron embedded WebContentsView tab list & active tab
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge) return;
    let disposed = false;
    void bridge.browserTabs
      .list()
      .then((state) => {
        if (disposed || !state) return;
        setEmbeddedTabs(Array.isArray(state.tabs) ? state.tabs : []);
        setActiveEmbeddedTabId(state.activeAccountId ?? null);
      })
      .catch(() => {});
    const unsubscribe = bridge.browserTabs.onUpdate((state) => {
      if (disposed || !state) return;
      setEmbeddedTabs(Array.isArray(state.tabs) ? state.tabs : []);
      setActiveEmbeddedTabId(state.activeAccountId ?? null);
    });
    return () => {
      disposed = true;
      unsubscribe();
    };
  }, []);

  // Measure host container and sync exact bounds to native WebContentsView
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge || !activeEmbeddedTabId) return;
    const hostEl = browserHostRef.current;
    if (!hostEl) return;
    const syncBounds = () => {
      const rect = hostEl.getBoundingClientRect();
      void bridge.browserTabs.setBounds({
        x: Math.round(rect.left),
        y: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height),
      });
    };
    syncBounds();
    const ro = new ResizeObserver(syncBounds);
    ro.observe(hostEl);
    window.addEventListener("resize", syncBounds);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", syncBounds);
    };
  }, [activeEmbeddedTabId, sidebarCollapsed]);

  // Hide native WebContentsView whenever any React popover/dialog overlay is open
  useEffect(() => {
    const bridge = getDesktopBridge();
    if (!bridge) return;
    const hidden = pickerOverlayOpen || disclaimerOpen || updatePromptOpen;
    void bridge.browserTabs.setOverlayHidden(hidden);
  }, [disclaimerOpen, pickerOverlayOpen, updatePromptOpen]);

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
          embeddedMode={electronMode}
          embeddedTabs={embeddedTabs}
          activeEmbeddedTabId={activeEmbeddedTabId}
          onSelectWorkspace={() => void getDesktopBridge()?.browserTabs.hideAll()}
          onOverlayChange={setPickerOverlayOpen}
        />
        {electronMode && activeEmbeddedTabId ? (
          <div ref={browserHostRef} className="relative flex-1 bg-background" />
        ) : null}
        <main
          className={
            electronMode && activeEmbeddedTabId
              ? "hidden"
              : "bg-studio-canvas relative flex-1 overflow-y-auto px-5 py-5 sm:px-7"
          }
        >
          <div className={nav === "logs" || nav === "accounts" ? "mx-auto max-w-[1440px]" : "mx-auto max-w-6xl"}>
          {bootError && (
            <div className="mb-5 flex items-center gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-700 dark:border-rose-900 dark:bg-rose-950/50 dark:text-rose-300">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>连接本机服务失败：{bootError}</span>
            </div>
          )}

          <BrowserBanner info={browsers} />

          <AnimatePresence mode="wait">
            <motion.div
              key={nav}
              initial={{ opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -6 }}
              transition={{ duration: 0.16, ease: "easeOut" }}
            >
              {nav === "dashboard" && (
                <DashboardView
                  batches={batches}
                  groups={groups}
                  accounts={accounts}
                  drafts={drafts}
                  progressMap={progressMap}
                  telemetryState={telemetryState}
                  onTelemetryStateChange={setTelemetryState}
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
                  onOpenSettings={() => setNav("settings")}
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
                  onTelemetryStateChange={setTelemetryState}
                  devDryRunEnabled={devDryRunEnabled}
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
                  devDryRunEnabled={devDryRunEnabled}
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
                  devDryRunEnabled={devDryRunEnabled}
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
          </AnimatePresence>
        </div>
        </main>
      </div>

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
