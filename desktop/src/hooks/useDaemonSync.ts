import { useCallback, useEffect, useRef, useState } from "react";
import { setAccountsCheckProgress } from "@/lib/accountCheck";
import { formatLogMessage } from "@/lib/logFormat";
import {
  mergeLoginSession,
  sauApi,
  subscribeEvents,
  type Account,
  type AccountGroup,
  type AIProvider,
  type BlockedPost,
  type BrowserListResponse,
  type EngineManifest,
  type HealthInfo,
  type LocalDraft,
  type LoginSessionInfo,
  type OpenBrowserItem,
  type PlatformLiveStatusResponse,
  type PlatformPolicyItem,
  type PublishBatch,
  type PublishTemplate,
  type TelemetryStateResponse,
  type UpdateStateResponse,
} from "@/lib/api";
import { isStillStarting } from "@/lib/startup";

/**
 * Central daemon bootstrap, periodic refresh, and SSE event synchronization hook.
 * Keeps App.tsx focused on layout, navigation, and dialog orchestration.
 */
export function useDaemonSync() {
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [browsers, setBrowsers] = useState<BrowserListResponse | null>(null);
  const [manifest, setManifest] = useState<EngineManifest | null>(null);
  const [policies, setPolicies] = useState<Record<string, PlatformPolicyItem>>({});
  const [groups, setGroups] = useState<AccountGroup[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [loginSessions, setLoginSessions] = useState<Record<string, LoginSessionInfo>>({});
  const [openBrowsers, setOpenBrowsers] = useState<OpenBrowserItem[]>([]);
  const [blockedPosts, setBlockedPosts] = useState<BlockedPost[]>([]);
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
  const [bootError, setBootError] = useState<string | null>(null);
  // True until the first successful load.
  const [starting, setStarting] = useState(true);
  const mountedAtRef = useRef(Date.now());
  const loadedRef = useRef(false);
  const retryTimerRef = useRef<number | null>(null);

  const refreshTimerRef = useRef<number | null>(null);
  const activeEpochRef = useRef<string | null>(null);
  const retiredEpochsRef = useRef<Set<string>>(new Set());
  const listReqGenRef = useRef<number>(0);
  const statusReqGenRef = useRef<number>(0);
  const hydratedRef = useRef(false);
  const seenSuccessIdsRef = useRef<Set<string>>(new Set());
  const pendingRetryJobsRef = useRef<Map<string, string>>(new Map());
  const refreshAllRef = useRef<(() => Promise<void>) | null>(null);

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
      if (retiredEpochsRef.current.has(incomingEpoch)) return;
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

  const upsertLoginSessions = useCallback((list: LoginSessionInfo[], reqGen?: number) => {
    if (reqGen !== undefined && reqGen < listReqGenRef.current) return;
    const epoch = list.find((item) => Boolean(item.daemon_epoch))?.daemon_epoch;
    if (epoch) {
      if (retiredEpochsRef.current.has(epoch)) return;
      if (activeEpochRef.current && activeEpochRef.current !== epoch) {
        retiredEpochsRef.current.add(activeEpochRef.current);
      }
      activeEpochRef.current = epoch;
    }
    setLoginSessions((prev) => {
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

  const refreshPlatformStatus = useCallback(async () => {
    const reqGen = ++statusReqGenRef.current;
    try {
      const pstat = await sauApi.getPlatformStatus({ window: "24h" });
      if (reqGen === statusReqGenRef.current && pstat) {
        setPlatformStatus(pstat);
      }
    } catch {
      // Community status is best-effort and must never stall local daemon refreshes.
    }
  }, []);

  const refreshAll = useCallback(async () => {
    if (retryTimerRef.current !== null) {
      window.clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    const listGen = ++listReqGenRef.current;
    try {
      const [h, b, m, pol, g, a, bat, p, tpls, dfts, upd, tel, lss, obs, blk] = await Promise.all([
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
        sauApi.listBlockedPosts().catch(() => null),
      ]);
      if (listGen !== listReqGenRef.current) return;
      setHealth(h);
      setBrowsers(b);
      setManifest(m);
      setPolicies(pol);
      setGroups(g);
      setAccounts(a);
      if (lss !== null) upsertLoginSessions(lss, listGen);
      if (obs !== null) setOpenBrowsers(Array.isArray(obs) ? obs : []);
      if (Array.isArray(blk)) setBlockedPosts(blk);
      setBatches(bat);
      if (!hydratedRef.current) {
        const seeded = seenSuccessIdsRef.current;
        for (const batch of bat) {
          for (const j of batch.jobs) {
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
      loadedRef.current = true;
      setStarting(false);
      setBootError(null);
    } catch (err) {
      if (listGen === listReqGenRef.current) {
        const message = err instanceof Error ? err.message : String(err);
        // A slow first start is normal on Windows, so only report what looks broken.
        if (!isStillStarting(message, loadedRef.current, Date.now() - mountedAtRef.current)) {
          setBootError(message);
        }
        retryTimerRef.current = window.setTimeout(() => void refreshAllRef.current?.(), 2000);
      }
    }
  }, [upsertLoginSessions]);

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
        if (eventName === "accounts_check_progress") {
          setAccountsCheckProgress({ done: Number(data.done ?? 0), total: Number(data.total ?? 0) });
          return;
        }
        if (eventName === "blocked_posts_updated") {
          setBlockedPosts(Array.isArray(data.items) ? (data.items as BlockedPost[]) : []);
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
      (connected) => {
        setSseConnected(connected);
        if (connected) {
          // Catch up on whatever happened while there was no connection.
          scheduleRefreshAll();
          void refreshPlatformStatus();
        }
      },
      controller.signal,
    );
    return () => {
      controller.abort();
      if (refreshTimerRef.current !== null) {
        window.clearTimeout(refreshTimerRef.current);
        refreshTimerRef.current = null;
      }
      if (retryTimerRef.current !== null) {
        window.clearTimeout(retryTimerRef.current);
        retryTimerRef.current = null;
      }
      // Anything still in flight must not schedule another retry.
      listReqGenRef.current += 1;
    };
  }, [refreshAll, refreshPlatformStatus, scheduleRefreshAll, upsertLoginSession]);

  return {
    health,
    browsers,
    setBrowsers,
    manifest,
    policies,
    groups,
    accounts,
    loginSessions,
    openBrowsers,
    blockedPosts,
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
    refreshPlatformStatus,
    upsertLoginSession,
    upsertLoginSessions,
  };
}
