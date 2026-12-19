import { useCallback, useEffect, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertCircle } from "lucide-react";
import { AccountsView } from "@/components/AccountsView";
import { BrowserBanner } from "@/components/BrowserBanner";
import { DashboardView } from "@/components/DashboardView";
import { DISCLAIMER_STORAGE_KEY, DisclaimerDialog } from "@/components/DisclaimerDialog";
import { LogsView } from "@/components/LogsView";
import { PublishComposer } from "@/components/PublishComposer";
import { SettingsView } from "@/components/SettingsView";
import { Sidebar, type NavKey } from "@/components/Sidebar";
import {
  sauApi,
  subscribeEvents,
  type Account,
  type AccountGroup,
  type AIProvider,
  type BrowserListResponse,
  type EngineManifest,
  type HealthInfo,
  type PlatformPolicyItem,
  type PublishBatch,
} from "@/lib/api";

export default function App() {
  const [nav, setNav] = useState<NavKey>("dashboard");
  const [dark, setDark] = useState(false);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [browsers, setBrowsers] = useState<BrowserListResponse | null>(null);
  const [manifest, setManifest] = useState<EngineManifest | null>(null);
  const [policies, setPolicies] = useState<Record<string, PlatformPolicyItem>>({});
  const [groups, setGroups] = useState<AccountGroup[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [batches, setBatches] = useState<PublishBatch[]>([]);
  const [providers, setProviders] = useState<AIProvider[]>([]);
  const [sseConnected, setSseConnected] = useState(false);
  const [progressMap, setProgressMap] = useState<Record<string, { percent: number; phase: string }>>({});
  const [focusedLogBatchId, setFocusedLogBatchId] = useState<string | null>(null);
  const [focusedLogJobId, setFocusedLogJobId] = useState<string | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);
  const [disclaimerOpen, setDisclaimerOpen] = useState(false);
  const [disclaimerRequired, setDisclaimerRequired] = useState(false);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
  }, [dark]);

  useEffect(() => {
    try {
      if (!localStorage.getItem(DISCLAIMER_STORAGE_KEY)) {
        setDisclaimerRequired(true);
        setDisclaimerOpen(true);
      }
    } catch {
      // ignore storage errors
    }
  }, []);

  const acceptDisclaimer = () => {
    try {
      localStorage.setItem(DISCLAIMER_STORAGE_KEY, "1");
    } catch {
      // ignore
    }
    setDisclaimerRequired(false);
    setDisclaimerOpen(false);
  };

  const refreshAll = useCallback(async () => {
    try {
      const [h, b, m, pol, g, a, bat, p] = await Promise.all([
        sauApi.health(),
        sauApi.browsers(),
        sauApi.manifest(),
        sauApi.getPolicies(),
        sauApi.listGroups(),
        sauApi.listAccounts(),
        sauApi.listBatches(),
        sauApi.listAIProviders(),
      ]);
      setHealth(h);
      setBrowsers(b);
      setManifest(m);
      setPolicies(pol);
      setGroups(g);
      setAccounts(a);
      setBatches(bat);
      setProviders(p);
      setBootError(null);
    } catch (err) {
      setBootError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    void refreshAll();
    const controller = new AbortController();
    void subscribeEvents(
      (eventName, data) => {
        if (eventName === "job_progress" && typeof data.job_id === "string") {
          setProgressMap((prev) => ({
            ...prev,
            [data.job_id as string]: {
              percent: Number(data.percent ?? 0),
              phase: String(data.phase ?? "running"),
            },
          }));
          return;
        }
        void refreshAll();
      },
      setSseConnected,
      controller.signal,
    );
    return () => controller.abort();
  }, [refreshAll]);

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      <Sidebar
        active={nav}
        onSelect={setNav}
        health={health}
        sseConnected={sseConnected}
        dark={dark}
        onToggleTheme={() => setDark((d) => !d)}
        onOpenDisclaimer={() => {
          setDisclaimerRequired(false);
          setDisclaimerOpen(true);
        }}
      />

      <main className="bg-studio-canvas relative flex-1 overflow-y-auto px-7 py-6">
        <div className="mx-auto max-w-6xl">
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
              transition={{ duration: 0.18, ease: "easeOut" }}
            >
              {nav === "dashboard" && (
                <DashboardView
                  batches={batches}
                  groups={groups}
                  accounts={accounts}
                  progressMap={progressMap}
                  onRefresh={() => void refreshAll()}
                  onOpenLogsCenter={(batchId, jobId) => {
                    setFocusedLogBatchId(batchId ?? null);
                    setFocusedLogJobId(jobId ?? null);
                    setNav("logs");
                  }}
                  onNavigatePublish={() => setNav("publish")}
                />
              )}
              {nav === "publish" && (
                <PublishComposer
                  groups={groups}
                  accounts={accounts}
                  policies={policies}
                  onSubmitted={() => {
                    void refreshAll();
                    setNav("dashboard");
                  }}
                />
              )}
              {nav === "accounts" && (
                <AccountsView
                  groups={groups}
                  accounts={accounts}
                  onRefresh={() => void refreshAll()}
                />
              )}
              {nav === "logs" && (
                <LogsView
                  batches={batches}
                  accounts={accounts}
                  initialBatchId={focusedLogBatchId}
                  initialJobId={focusedLogJobId}
                  onRefresh={() => void refreshAll()}
                  onClearFocus={() => {
                    setFocusedLogBatchId(null);
                    setFocusedLogJobId(null);
                  }}
                />
              )}
              {nav === "settings" && (
                <SettingsView
                  manifest={manifest}
                  providers={providers}
                  onRefresh={() => void refreshAll()}
                  onOpenLogsCenter={() => setNav("logs")}
                />
              )}
            </motion.div>
          </AnimatePresence>
        </div>
      </main>

      <DisclaimerDialog
        open={disclaimerOpen}
        requireAck={disclaimerRequired}
        onAccept={acceptDisclaimer}
        onClose={() => setDisclaimerOpen(false)}
      />
    </div>
  );
}
