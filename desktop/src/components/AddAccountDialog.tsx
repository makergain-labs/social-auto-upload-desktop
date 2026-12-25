import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { MOTION_TRANSITIONS } from "@/lib/motion";
import { AlertTriangle, Check, ChevronDown, ExternalLink, KeyRound, Loader2, QrCode, X } from "lucide-react";
import {
  OfficialApiGuideBody,
  OfficialApiGuideTrigger,
  tryExtractGoogleClientSecret,
} from "@/components/OfficialApiGuide";
import { PlatformIcon } from "@/components/PlatformIcon";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  CONTENT_TYPE_LABELS,
  getLoginSessionCaution,
  getLoginSessionDetail,
  getLoginSessionGuidance,
  getLoginSessionHeadline,
  getPlatformDisabledReason,
  isActiveLoginStatus,
  isPlatformSelectable,
  mergeLoginSession,
  PLATFORM_CATALOG,
  sauApi,
  type Account,
  type AccountGroup,
  type ContentType,
  type LoginSessionInfo,
  type PlatformPolicyItem,
} from "@/lib/api";

async function resolveLatestAccount(fallback: Account): Promise<Account> {
  try {
    const accounts = await sauApi.listAccounts();
    const matched = accounts.find((a) => a.id === fallback.id);
    if (matched) return { ...matched, health_status: matched.health_status || "ok" };
  } catch {
    // ignore refresh failure and fall back to local copy
  }
  return { ...fallback, health_status: "ok" };
}

function formatRemaining(expiresAt?: string | null, nowMs = Date.now()): string | null {
  if (!expiresAt) return null;
  const diffSec = Math.max(0, Math.floor((Date.parse(expiresAt) - nowMs) / 1000));
  if (!Number.isFinite(diffSec)) return null;
  const mm = String(Math.floor(diffSec / 60)).padStart(2, "0");
  const ss = String(diffSec % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

type ContentTypeFilter = "all" | ContentType;

function toggleId(list: string[], id: string): string[] {
  return list.includes(id) ? list.filter((x) => x !== id) : [...list, id];
}

export function AddAccountDialog({
  open,
  onClose,
  groups,
  policies,
  onCreated,
  onLoginSessionUpdate,
  defaultPlatform = "douyin",
  defaultGroupIds,
}: {
  open: boolean;
  onClose: () => void;
  groups: AccountGroup[];
  policies?: Record<string, PlatformPolicyItem>;
  onCreated: (account: Account, loginMessage?: string, loginOk?: boolean) => void;
  onLoginSessionUpdate?: (session: LoginSessionInfo) => void;
  defaultPlatform?: string;
  defaultGroupIds?: string[];
}) {
  const pickSelectablePlatform = (candidate: string): string => {
    if (isPlatformSelectable(candidate, policies)) return candidate;
    if (isPlatformSelectable("douyin", policies)) return "douyin";
    return PLATFORM_CATALOG.find((p) => isPlatformSelectable(p.key, policies))?.key ?? "douyin";
  };

  const [platform, setPlatform] = useState(() => pickSelectablePlatform(defaultPlatform));
  const [contentFilter, setContentFilter] = useState<ContentTypeFilter>("all");
  const [displayName, setDisplayName] = useState("");
  const [selectedGroupIds, setSelectedGroupIds] = useState<string[]>([]);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [proxyUrl, setProxyUrl] = useState("");
  const [notes, setNotes] = useState("");
  const [xOAuth2ClientId, setXOAuth2ClientId] = useState("");
  const [xOAuth2ClientSecret, setXOAuth2ClientSecret] = useState("");
  const [xShowManualToken, setXShowManualToken] = useState(false);
  const [xOAuth2Token, setXOAuth2Token] = useState("");
  const [xOAuth2RefreshToken, setXOAuth2RefreshToken] = useState("");
  const [xCopiedCallback, setXCopiedCallback] = useState(false);
  // Dual-mode selector for YouTube & Threads (default to recommended official API)
  const [ytAuthMode, setYtAuthMode] = useState<"api" | "browser">("api");
  const [ytClientSecretJson, setYtClientSecretJson] = useState("");
  const [ytClientId, setYtClientId] = useState("");
  const [ytClientSecret, setYtClientSecret] = useState("");
  const [ytShowManualToken, setYtShowManualToken] = useState(false);
  const [ytShowJsonInput, setYtShowJsonInput] = useState(false);
  const [ytShowGuide, setYtShowGuide] = useState(false);
  const [ytAccessToken, setYtAccessToken] = useState("");
  const [ytRefreshToken, setYtRefreshToken] = useState("");
  const [ytCopiedCallback, setYtCopiedCallback] = useState(false);
  const [thAuthMode, setThAuthMode] = useState<"api" | "browser">("api");
  const [thAccessToken, setThAccessToken] = useState("");
  const [thMediaBaseUrl, setThMediaBaseUrl] = useState("");
  const [thShowOAuthExchange, setThShowOAuthExchange] = useState(false);
  const [thShowGuide, setThShowGuide] = useState(false);
  const [thAppId, setThAppId] = useState("");
  const [thAppSecret, setThAppSecret] = useState("");
  const [thCode, setThCode] = useState("");
  const [thRedirectUri, setThRedirectUri] = useState("");
  const [busy, setBusy] = useState<"idle" | "creating" | "logging_in">("idle");
  const [error, setError] = useState<string | null>(null);
  const [statusText, setStatusText] = useState<string | null>(null);
  const [createdAccount, setCreatedAccount] = useState<Account | null>(null);
  const [activeSession, setActiveSession] = useState<LoginSessionInfo | null>(null);
  const [completingLogin, setCompletingLogin] = useState(false);
  const [switchingFallback, setSwitchingFallback] = useState(false);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const topAlertRef = useRef<HTMLDivElement | null>(null);
  const lastSavedProxyRef = useRef<string>("");
  const lastSavedNotesRef = useRef<string>("");
  const wasOpenRef = useRef<boolean>(false);

  const matchesContentFilter = (key: string, fallbackTypes: ContentType[]) => {
    if (contentFilter === "all") return true;
    const types = policies?.[key]?.supported_content_types ?? fallbackTypes;
    return types.includes(contentFilter);
  };

  const domestic = PLATFORM_CATALOG.filter(
    (p) => p.region === "domestic" && matchesContentFilter(p.key, p.supportedContentTypes),
  );
  const overseas = PLATFORM_CATALOG.filter(
    (p) => p.region === "overseas" && matchesContentFilter(p.key, p.supportedContentTypes),
  );
  const selectedEntry = PLATFORM_CATALOG.find((p) => p.key === platform);
  const selectedPolicy = policies?.[platform];
  const selectedSelectable = isPlatformSelectable(platform, policies);
  const selectedEngineSupported =
    selectedPolicy?.engine_supported ?? selectedEntry?.engineSupported ?? true;
  const selectedTypes =
    selectedPolicy?.supported_content_types ?? selectedEntry?.supportedContentTypes ?? [];

  const renderPlatformGrid = (items: typeof PLATFORM_CATALOG) => {
    const sorted = [...items].sort(
      (a, b) =>
        Number(!isPlatformSelectable(a.key, policies)) -
        Number(!isPlatformSelectable(b.key, policies)),
    );
    return (
      <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4 md:grid-cols-5">
        {sorted.map((p) => {
          const selectable = isPlatformSelectable(p.key, policies);
          const disabledReason = !selectable
            ? getPlatformDisabledReason(p.key, policies)
            : undefined;
          const active = selectable && platform === p.key;
          const engineSupported = policies?.[p.key]?.engine_supported ?? p.engineSupported ?? true;
          return (
            <button
              key={p.key}
              type="button"
              disabled={!selectable || createdAccount !== null}
              aria-disabled={!selectable || createdAccount !== null}
              aria-pressed={active}
              title={disabledReason || p.label}
              onClick={() => {
                if (selectable && !createdAccount) setPlatform(p.key);
              }}
              className={`flex items-center gap-1.5 rounded-lg border px-2 py-1.5 text-left transition-all ${
                !selectable
                  ? "cursor-not-allowed border-dashed border-border/70 bg-muted/35 text-muted-foreground opacity-60"
                  : active
                    ? "border-primary bg-primary/[0.07] text-foreground shadow-2xs ring-1 ring-primary/35"
                    : "border-border/80 bg-card text-foreground hover:border-foreground/25 hover:bg-surface-subtle"
              }`}
            >
              <PlatformIcon platform={p.key} size="sm" />
              <span className="min-w-0 flex-1 truncate text-[11px] font-medium leading-tight">
                {p.label}
              </span>
              {active ? (
                <span className="inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground">
                  <Check className="h-2.5 w-2.5" />
                </span>
              ) : !selectable ? (
                <span className="shrink-0 rounded bg-amber-100 px-1 py-0.5 text-[9px] font-medium leading-none text-amber-800 dark:bg-amber-950/70 dark:text-amber-200">
                  不可选
                </span>
              ) : !engineSupported ? (
                <span className="shrink-0 rounded bg-muted px-1 py-0.5 text-[9px] font-medium leading-none text-muted-foreground">
                  演练
                </span>
              ) : p.highRisk ? (
                <AlertTriangle className="h-3 w-3 shrink-0 text-amber-500" />
              ) : null}
            </button>
          );
        })}
      </div>
    );
  };

  useEffect(() => {
    const justOpened = open && !wasOpenRef.current;
    wasOpenRef.current = open;
    if (!open) return;
    setPlatform((curr) =>
      isPlatformSelectable(curr, policies) ? curr : pickSelectablePlatform(defaultPlatform),
    );
    if (justOpened) {
      const validIds = new Set(groups.map((g) => g.id));
      const initialGroups = Array.from(
        new Set((defaultGroupIds ?? []).filter((id) => validIds.has(id))),
      );
      setSelectedGroupIds(initialGroups);
    }
  }, [open, defaultPlatform, policies, defaultGroupIds, groups]);

  useEffect(() => {
    if (!error) return;
    topAlertRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [error]);

  useEffect(() => {
    if (!open || !createdAccount || !activeSession || !isActiveLoginStatus(activeSession.status)) {
      return;
    }
    let cancelled = false;
    const tickId = window.setInterval(() => setNowMs(Date.now()), 1000);
    const pollId = window.setInterval(async () => {
      try {
        const next = await sauApi.getAccountLoginStatus(createdAccount.id);
        if (cancelled) return;
        const epochChanged = Boolean(
          activeSession.daemon_epoch &&
            next.daemon_epoch &&
            activeSession.daemon_epoch !== next.daemon_epoch,
        );
        if (next.status === "idle") {
          if (epochChanged) {
            onLoginSessionUpdate?.(next);
            setActiveSession(null);
            setStatusText(null);
            setBusy("idle");
          }
          return;
        }
        onLoginSessionUpdate?.(next);
        setActiveSession((prev) => mergeLoginSession(prev ?? undefined, next));
        if (next.status === "succeeded") {
          const latest = await resolveLatestAccount(createdAccount);
          if (cancelled) return;
          onCreated({ ...latest, health_status: "ok" }, next.message, true);
          resetForm();
          onClose();
        } else if (next.status === "failed") {
          const failMsg = next.message || "请检查本机浏览器环境或查看日志";
          onCreated({ ...createdAccount, health_status: next.health_status }, failMsg, false);
          setStatusText(null);
          setError(`账号「${createdAccount.display_name}」已创建，但扫码登录失败：${failMsg}`);
          setBusy("idle");
        } else if (next.status === "cancelled") {
          setStatusText(null);
          setBusy("idle");
          setActiveSession(null);
        } else {
          setStatusText(next.message || "正在等待登录，完成后会自动保存...");
        }
      } catch {
        // transient polling error; retry on next tick
      }
    }, 1200);
    return () => {
      cancelled = true;
      window.clearInterval(tickId);
      window.clearInterval(pollId);
    };
  }, [open, createdAccount, activeSession?.session_id, activeSession?.status]);

  const resetForm = () => {
    setDisplayName("");
    setSelectedGroupIds([]);
    setShowAdvanced(false);
    setProxyUrl("");
    setNotes("");
    setXOAuth2ClientId("");
    setXOAuth2ClientSecret("");
    setXShowManualToken(false);
    setXOAuth2Token("");
    setXOAuth2RefreshToken("");
    setXCopiedCallback(false);
    setYtAuthMode("api");
    setYtClientSecretJson("");
    setYtClientId("");
    setYtClientSecret("");
    setYtShowManualToken(false);
    setYtShowJsonInput(false);
    setYtShowGuide(false);
    setYtAccessToken("");
    setYtRefreshToken("");
    setYtCopiedCallback(false);
    setThAuthMode("api");
    setThAccessToken("");
    setThMediaBaseUrl("");
    setThShowOAuthExchange(false);
    setThShowGuide(false);
    setThAppId("");
    setThAppSecret("");
    setThCode("");
    setThRedirectUri("");
    setError(null);
    setStatusText(null);
    setCreatedAccount(null);
    setActiveSession(null);
    setCompletingLogin(false);
    setSwitchingFallback(false);
    setBusy("idle");
    lastSavedProxyRef.current = "";
    lastSavedNotesRef.current = "";
  };

  const handleClose = () => {
    if (busy === "logging_in" && !activeSession) return;
    resetForm();
    onClose();
  };

  const submitCreate = async (
    launchLogin: boolean,
    bilibiliLoginMode?: "auto" | "terminal_fallback",
  ) => {
    setError(null);
    setStatusText(null);
    if (!selectedSelectable) {
      setError(getPlatformDisabledReason(platform, policies));
      return;
    }
    const effectiveName = displayName.trim() || `${selectedEntry?.label ?? platform}账号`;
    setBusy(createdAccount ? "logging_in" : "creating");
    try {
      let target: Account;
      if (createdAccount) {
        const nextProxy = proxyUrl.trim();
        const prevProxy = lastSavedProxyRef.current;
        const nextNotes = notes.trim();
        const prevNotes = lastSavedNotesRef.current;
        const proxyChanged =
          nextProxy !== prevProxy || (!nextProxy && createdAccount.has_proxy);
        const notesChanged = nextNotes !== prevNotes;
        if (proxyChanged || notesChanged) {
          target = await sauApi.updateAccount(createdAccount.id, {
            display_name: createdAccount.display_name,
            ...(notesChanged ? { notes: nextNotes } : {}),
            ...(proxyChanged
              ? nextProxy
                ? { proxy_url: nextProxy }
                : { clear_proxy: true }
              : {}),
          });
          setCreatedAccount(target);
          lastSavedProxyRef.current = nextProxy;
          lastSavedNotesRef.current = nextNotes;
        } else {
          target = createdAccount;
        }
      } else {
        target = await sauApi.createAccount({
          platform,
          display_name: effectiveName,
          group_ids: Array.from(new Set(selectedGroupIds)),
          proxy_url: proxyUrl.trim() || null,
          notes: notes.trim(),
        });
        lastSavedProxyRef.current = proxyUrl.trim();
        lastSavedNotesRef.current = notes.trim();
      }
      if (!launchLogin) {
        onCreated(target);
        resetForm();
        onClose();
        return;
      }
      if (platform === "youtube" && ytAuthMode === "api") {
        setBusy("logging_in");
        const hasManualToken = Boolean(ytAccessToken.trim() || ytRefreshToken.trim());
        setStatusText(
          hasManualToken
            ? `正在验证「${target.display_name}」的 YouTube Data API v3 凭据...`
            : `请在浏览器中完成「${target.display_name}」的 YouTube OAuth 2.0 授权...`,
        );
        try {
          const res = hasManualToken
            ? await sauApi.saveYouTubeCredentials(target.id, {
                client_id: ytClientId.trim() || null,
                client_secret: ytClientSecret.trim() || null,
                client_secret_json: ytClientSecretJson.trim() || null,
                access_token: ytAccessToken.trim() || null,
                refresh_token: ytRefreshToken.trim() || null,
                verify_now: true,
              })
            : await sauApi.authorizeYouTubeOAuth2(target.id, {
                client_id: ytClientId.trim() || null,
                client_secret: ytClientSecret.trim() || null,
                client_secret_json: ytClientSecretJson.trim() || null,
              });
          if (res.verified) {
            const latest = await resolveLatestAccount(target);
            onCreated(
              { ...latest, health_status: "ok" },
              res.verify_message || "YouTube Data API v3 授权成功",
              true,
            );
            resetForm();
            onClose();
            return;
          }
          const failMsg = res.verify_message || "YouTube API 授权失败";
          setCreatedAccount({ ...target, health_status: "unknown" });
          onCreated({ ...target, health_status: "unknown" }, failMsg, false);
          setStatusText(null);
          setError(`账号「${target.display_name}」已创建，但 YouTube API 授权失败：${failMsg}`);
          setBusy("idle");
        } catch (ytErr) {
          const failMsg = ytErr instanceof Error ? ytErr.message : String(ytErr);
          setCreatedAccount(target);
          onCreated(target, failMsg, false);
          setStatusText(null);
          setError(`账号「${target.display_name}」已创建，但 YouTube API 授权失败：${failMsg}`);
          setBusy("idle");
        }
        return;
      }
      if (platform === "threads" && thAuthMode === "api") {
        setBusy("logging_in");
        const hasCodeExchange = Boolean(thCode.trim() && thRedirectUri.trim());
        setStatusText(
          hasCodeExchange
            ? `正在换取「${target.display_name}」的 Threads 长期 Token...`
            : `正在验证「${target.display_name}」的 Threads 官方 API Token...`,
        );
        try {
          const res = hasCodeExchange
            ? await sauApi.exchangeThreadsOAuth(target.id, {
                app_id: thAppId.trim() || null,
                app_secret: thAppSecret.trim() || null,
                code: thCode.trim(),
                redirect_uri: thRedirectUri.trim(),
                media_base_url: thMediaBaseUrl.trim() || null,
              })
            : await sauApi.saveThreadsCredentials(target.id, {
                app_id: thAppId.trim() || null,
                app_secret: thAppSecret.trim() || null,
                access_token: thAccessToken.trim() || null,
                media_base_url: thMediaBaseUrl.trim() || null,
                verify_now: true,
              });
          if (res.verified) {
            const latest = await resolveLatestAccount(target);
            onCreated(
              { ...latest, health_status: "ok" },
              res.verify_message || "Threads 官方 API 验证通过",
              true,
            );
            resetForm();
            onClose();
            return;
          }
          const failMsg = res.verify_message || "Threads API 验证失败";
          setCreatedAccount({ ...target, health_status: "unknown" });
          onCreated({ ...target, health_status: "unknown" }, failMsg, false);
          setStatusText(null);
          setError(`账号「${target.display_name}」已创建，但 Threads API 验证失败：${failMsg}`);
          setBusy("idle");
        } catch (thErr) {
          const failMsg = thErr instanceof Error ? thErr.message : String(thErr);
          setCreatedAccount(target);
          onCreated(target, failMsg, false);
          setStatusText(null);
          setError(`账号「${target.display_name}」已创建，但 Threads API 验证失败：${failMsg}`);
          setBusy("idle");
        }
        return;
      }
      if (platform === "x") {
        setBusy("logging_in");
        const hasManualToken = Boolean(xOAuth2Token.trim());
        setStatusText(
          hasManualToken
            ? `正在验证「${target.display_name}」的 X OAuth 2.0 Token...`
            : `请在浏览器中完成「${target.display_name}」的 X OAuth 2.0 授权...`,
        );
        try {
          const res = hasManualToken
            ? await sauApi.saveXCredentials(target.id, {
                oauth2_client_id: xOAuth2ClientId.trim() || null,
                oauth2_client_secret: xOAuth2ClientSecret.trim() || null,
                oauth2_access_token: xOAuth2Token.trim() || null,
                oauth2_refresh_token: xOAuth2RefreshToken.trim() || null,
                verify_now: true,
              })
            : await sauApi.authorizeXOAuth2(target.id, {
                oauth2_client_id: xOAuth2ClientId.trim() || null,
                oauth2_client_secret: xOAuth2ClientSecret.trim() || null,
              });
          if (res.verified) {
            const latest = await resolveLatestAccount(target);
            onCreated(
              { ...latest, health_status: "ok" },
              res.verify_message || "X OAuth 2.0 授权成功",
              true,
            );
            resetForm();
            onClose();
            return;
          }
          const failMsg = res.verify_message || "X OAuth 2.0 授权失败";
          setCreatedAccount({ ...target, health_status: "auth_required" });
          onCreated({ ...target, health_status: "auth_required" }, failMsg, false);
          setStatusText(null);
          setError(`账号「${target.display_name}」已创建，但 X OAuth 2.0 授权失败：${failMsg}`);
          setBusy("idle");
        } catch (xErr) {
          const failMsg = xErr instanceof Error ? xErr.message : String(xErr);
          setCreatedAccount(target);
          onCreated(target, failMsg, false);
          setStatusText(null);
          setError(`账号「${target.display_name}」已创建，但 X OAuth 2.0 授权失败：${failMsg}`);
          setBusy("idle");
        }
        return;
      }
      setBusy("logging_in");
      setCreatedAccount(target);
      setStatusText(
        platform === "bilibili"
          ? bilibiliLoginMode === "terminal_fallback"
            ? "正在打开 B 站终端登录，请稍候..."
            : "正在获取 B 站登录二维码，请稍候..."
          : "正在打开登录窗口，请稍候...",
      );
      try {
        const session = await sauApi.startAccountLogin(
          target.id,
          undefined,
          platform === "bilibili" ? bilibiliLoginMode : undefined,
        );
        onLoginSessionUpdate?.(session);
        setActiveSession((prev) => mergeLoginSession(prev ?? undefined, session));
        setNowMs(Date.now());
        if (session.status === "succeeded") {
          const latest = await resolveLatestAccount(target);
          onCreated({ ...latest, health_status: "ok" }, session.message, true);
          resetForm();
          onClose();
          return;
        }
        if (session.status === "failed") {
          const failMsg = session.message || "请检查本机浏览器环境或查看日志";
          onCreated({ ...target, health_status: session.health_status }, failMsg, false);
          setStatusText(null);
          setError(`账号「${target.display_name}」已创建，但扫码登录失败：${failMsg}`);
          setBusy("idle");
          return;
        }
        setStatusText(session.message || "正在等待登录，完成后会自动保存...");
        onCreated(target, undefined, undefined);
      } catch (loginErr) {
        const failMsg = loginErr instanceof Error ? loginErr.message : String(loginErr);
        setCreatedAccount(target);
        setActiveSession(null);
        onCreated(target, failMsg, false);
        setStatusText(null);
        setError(`账号「${target.display_name}」已创建，但启动登录窗口失败：${failMsg}`);
        setBusy("idle");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy("idle");
    }
  };

  const activeSessionDetail = activeSession ? getLoginSessionDetail(activeSession) : null;
  const activeSessionCaution = activeSession ? getLoginSessionCaution(activeSession) : null;

  return (
    <Dialog
      open={open}
      onClose={handleClose}
      title="添加并登录账号"
      description="选择平台即可开始登录，各账号本地独立保存，安全不串号。"
      maxWidthClass="max-w-[52rem]"
    >
      <div className="space-y-3.5">
        {error && (
          <div
            ref={topAlertRef}
            role="alert"
            className="flex items-start gap-2.5 rounded-xl border border-rose-300 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-800 dark:border-rose-900 dark:bg-rose-950/50 dark:text-rose-200"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600 dark:text-rose-400" />
            <div className="min-w-0 flex-1 space-y-0.5">
              <div className="font-semibold">
                {createdAccount
                  ? platform === "x"
                    ? "X OAuth 2.0 授权失败"
                    : "扫码登录失败"
                  : "操作失败"}
              </div>
              <div className="whitespace-pre-wrap break-words leading-relaxed">{error}</div>
            </div>
            <button
              type="button"
              onClick={() => setError(null)}
              aria-label="关闭错误提示"
              className="rounded p-0.5 text-rose-600/80 hover:bg-rose-100 hover:text-rose-800 dark:text-rose-300 dark:hover:bg-rose-900/50"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {activeSession && isActiveLoginStatus(activeSession.status) && createdAccount && (
          <div className="space-y-2.5 rounded-xl border border-emerald-300/80 bg-emerald-50/70 px-3.5 py-3 text-xs text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-100">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-start gap-2">
                <Loader2 className="mt-0.5 h-4 w-4 shrink-0 animate-spin text-emerald-600 dark:text-emerald-400" />
                <div className="space-y-0.5">
                  <div className="flex flex-wrap items-center gap-1.5 font-semibold">
                    <span>{getLoginSessionHeadline(activeSession)}</span>
                    {activeSession.login_mode === "clean_native" && (
                      <span className="rounded bg-emerald-200/70 px-1.5 py-0 text-[10px] font-medium text-emerald-900 dark:bg-emerald-900/70 dark:text-emerald-200">
                        防风控模式
                      </span>
                    )}
                  </div>
                  <div className="text-[11px] leading-relaxed text-emerald-900/85 dark:text-emerald-100/85">
                    {getLoginSessionGuidance(activeSession)}
                  </div>
                  {activeSessionDetail && (
                    <div className="text-[11px] font-medium leading-relaxed text-emerald-950 dark:text-emerald-50">
                      {activeSessionDetail}
                    </div>
                  )}
                </div>
              </div>
              {formatRemaining(activeSession.expires_at, nowMs) && (
                <span className="shrink-0 rounded bg-emerald-100 px-1.5 py-0.5 font-mono text-[11px] tabular-nums text-emerald-800 dark:bg-emerald-900/60 dark:text-emerald-200">
                  剩余 {formatRemaining(activeSession.expires_at, nowMs)}
                </span>
              )}
            </div>
            {activeSessionCaution && (
              <div className="flex items-start gap-2 rounded-lg border border-amber-300/90 bg-amber-50 px-2.5 py-1.5 text-[11px] font-semibold leading-relaxed text-amber-950 dark:border-amber-700/70 dark:bg-amber-950/50 dark:text-amber-200">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
                <span>{activeSessionCaution}</span>
              </div>
            )}
            {activeSession.qr_data_url && (
              <div className="flex flex-col items-center gap-2 rounded-lg border border-emerald-200/80 bg-white/90 p-3 dark:border-emerald-900/60 dark:bg-background/80">
                <img
                  src={activeSession.qr_data_url}
                  alt="登录二维码"
                  className="h-44 w-44 rounded-lg border border-border bg-white p-2 object-contain"
                />
                <span className="text-center text-[11px] text-muted-foreground">
                  {activeSession.login_mode === "in_app_qr"
                    ? "直接用 B 站 App 扫码（过期自动刷新）；如遇风控或需短信/密码登录，可点「备用终端登录」"
                    : "直接用手机扫码；如失效或需验证码，请点「唤起登录窗口」"}
                </span>
              </div>
            )}
            <div className="flex flex-wrap items-center gap-2 pt-0.5">
              {activeSession.login_mode === "clean_native" && activeSession.can_complete && (
                <Button
                  type="button"
                  size="sm"
                  disabled={completingLogin}
                  className="h-7 px-2.5 text-[11px]"
                  onClick={async () => {
                    setCompletingLogin(true);
                    try {
                      const next = await sauApi.completeAccountLogin(
                        createdAccount.id,
                        activeSession.session_id,
                      );
                      onLoginSessionUpdate?.(next);
                      setActiveSession((prev) => mergeLoginSession(prev ?? undefined, next));
                      setStatusText(next.message || "正在保存登录信息...");
                    } catch (err) {
                      setError(err instanceof Error ? err.message : String(err));
                    } finally {
                      setCompletingLogin(false);
                    }
                  }}
                >
                  {completingLogin ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <Check className="h-3 w-3" />
                  )}
                  我已登录
                </Button>
              )}
              {activeSession.can_focus && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={activeSession.status === "closing" || activeSession.status === "cancelling"}
                  className="h-7 bg-background/80 px-2.5 text-[11px]"
                  onClick={async () => {
                    try {
                      const res = await sauApi.focusAccountLogin(createdAccount.id);
                      if (!res.focused && res.message) {
                        setStatusText(res.message);
                      }
                    } catch (err) {
                      setError(err instanceof Error ? err.message : String(err));
                    }
                  }}
                >
                  <ExternalLink className="h-3 w-3" />
                  唤起登录窗口
                </Button>
              )}
              {activeSession.platform === "bilibili" && activeSession.login_mode === "in_app_qr" && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={
                    switchingFallback ||
                    activeSession.status === "verifying" ||
                    activeSession.status === "cancelling"
                  }
                  className="h-7 bg-background/80 px-2.5 text-[11px]"
                  onClick={async () => {
                    setSwitchingFallback(true);
                    setError(null);
                    try {
                      const cancelled = await sauApi.cancelAccountLogin(
                        createdAccount.id,
                        activeSession.session_id,
                      );
                      onLoginSessionUpdate?.(cancelled);
                      if (isActiveLoginStatus(cancelled.status)) {
                        setActiveSession(cancelled);
                        setError("当前扫码会话仍在退出中，请稍候再试");
                        return;
                      }
                      const next = await sauApi.startAccountLogin(
                        createdAccount.id,
                        undefined,
                        "terminal_fallback",
                      );
                      onLoginSessionUpdate?.(next);
                      setActiveSession((prev) => mergeLoginSession(prev ?? undefined, next));
                      setNowMs(Date.now());
                      setStatusText(next.message || "正在打开 B 站终端登录...");
                      setBusy(isActiveLoginStatus(next.status) ? "logging_in" : "idle");
                    } catch (err) {
                      setError(err instanceof Error ? err.message : String(err));
                    } finally {
                      setSwitchingFallback(false);
                    }
                  }}
                >
                  {switchingFallback ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
                  {switchingFallback ? "切换中..." : "备用终端登录"}
                </Button>
              )}
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={activeSession.status === "cancelling"}
                className="h-7 px-2.5 text-[11px] text-rose-700 hover:bg-rose-100/70 dark:text-rose-300"
                onClick={async () => {
                  try {
                    const next = await sauApi.cancelAccountLogin(
                      createdAccount.id,
                      activeSession.session_id,
                    );
                    onLoginSessionUpdate?.(next);
                    if (isActiveLoginStatus(next.status)) {
                      setActiveSession(next);
                      setStatusText(next.message || "正在取消登录...");
                      setBusy("logging_in");
                    } else {
                      setActiveSession(null);
                      setStatusText(null);
                      setBusy("idle");
                    }
                  } catch (err) {
                    setError(err instanceof Error ? err.message : String(err));
                  }
                }}
              >
                {activeSession.status === "cancelling" ? "取消中..." : "取消登录"}
              </Button>
            </div>
          </div>
        )}

        {createdAccount && !(activeSession && isActiveLoginStatus(activeSession.status)) && (
          <div className="rounded-lg border border-amber-300/70 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
            账号「{createdAccount.display_name}」已添加，点下方按钮直接重新登录，不会重复创建。
          </div>
        )}

        {/* Visual platform picker */}
        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-medium">
              1. 选择平台
              <span className="ml-1 text-[11px] font-normal text-rose-500">（必选）</span>
            </div>
            <div className="inline-flex items-center gap-1" role="group" aria-label="按内容形态筛选平台">
              {(
                [
                  { value: "all", label: "全部" },
                  { value: "video", label: "视频" },
                  { value: "image_note", label: "图文" },
                  { value: "article", label: "文章" },
                  { value: "audio", label: "音频" },
                ] as const
              ).map((opt) => {
                const active = contentFilter === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    onClick={() => setContentFilter(opt.value)}
                    className={`rounded-md border px-2 py-0.5 text-[11px] transition-colors ${
                      active
                        ? "border-primary bg-primary/10 font-medium text-foreground"
                        : "border-border bg-card text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </div>
          <div className="space-y-2.5 pt-0.5">
            {domestic.length > 0 && (
              <div>
                <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground">
                  <span>国内平台</span>
                  <span className="tabular-nums text-muted-foreground/70">{domestic.length}</span>
                  <span className="ml-1 h-px flex-1 bg-border/60" />
                </div>
                {renderPlatformGrid(domestic)}
              </div>
            )}
            {overseas.length > 0 && (
              <div>
                <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground">
                  <span>海外平台</span>
                  <span className="tabular-nums text-muted-foreground/70">{overseas.length}</span>
                  <span className="ml-1 h-px flex-1 bg-border/60" />
                </div>
                {renderPlatformGrid(overseas)}
              </div>
            )}
            {domestic.length === 0 && overseas.length === 0 && (
              <div className="rounded-lg border border-dashed border-border/70 py-3 text-center text-xs text-muted-foreground">
                当前筛选下无可选平台
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-border/70 bg-muted/30 px-3 py-1.5 text-[11px] text-muted-foreground">
            <PlatformIcon platform={platform} size="xs" />
            <span className="font-medium text-foreground">{selectedEntry?.label ?? platform}：</span>
            <span>
              支持形态：
              {selectedTypes.length > 0
                ? selectedTypes.map((t) => CONTENT_TYPE_LABELS[t] ?? t).join(" / ")
                : "暂无"}
            </span>
            <span>·</span>
            <span>
              {selectedEngineSupported ? "已支持自动投稿" : "暂未开放自动投稿"}
            </span>
          </div>
          {selectedEntry?.highRisk && (
            <div className="flex items-center gap-1.5 rounded-lg bg-amber-50 px-3 py-1.5 text-xs text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
              <span>该平台风控较严，默认开启保护锁，正式发布需在投稿前手动确认。</span>
            </div>
          )}
        </div>

        {/* Display name */}
        <div>
          <label htmlFor="add-acc-display-name" className="mb-1 block text-xs font-medium">
            2. 给账号起个好认的名字
            <span className="ml-1.5 text-[11px] font-normal text-muted-foreground">
              （选填，留空将在登录后自动使用平台账号名）
            </span>
          </label>
          <Input
            id="add-acc-display-name"
            value={displayName}
            disabled={createdAccount !== null}
            onChange={(e) => setDisplayName(e.target.value)}
            placeholder={`例如：${selectedEntry?.label ?? ""}主号 / 科技号（可不填）`}
          />
        </div>

        {/* Dual-mode YouTube Data API v3 config */}
        {platform === "youtube" && (
          <div className="space-y-2 rounded-xl border border-border bg-surface-subtle/40 p-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="inline-flex rounded-lg border border-border bg-card p-0.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setYtAuthMode("api")}
                  className={`rounded-md px-2.5 py-0.5 font-medium transition-colors ${
                    ytAuthMode === "api"
                      ? "bg-primary text-primary-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  官方 API · 推荐
                </button>
                <button
                  type="button"
                  onClick={() => setYtAuthMode("browser")}
                  className={`rounded-md px-2.5 py-0.5 font-medium transition-colors ${
                    ytAuthMode === "browser"
                      ? "bg-primary text-primary-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  浏览器
                </button>
              </div>
              {ytAuthMode === "api" && (
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    title="复制 Web 应用回调地址：http://127.0.0.1:8788/callback"
                    onClick={() => {
                      void navigator.clipboard?.writeText("http://127.0.0.1:8788/callback");
                      setYtCopiedCallback(true);
                      window.setTimeout(() => setYtCopiedCallback(false), 1500);
                    }}
                    className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-1.5 py-0.5 text-[10px] text-muted-foreground hover:text-foreground"
                  >
                    {ytCopiedCallback ? "已复制回调" : "回调地址"}
                  </button>
                  <OfficialApiGuideTrigger
                    open={ytShowGuide}
                    onToggle={() => setYtShowGuide((v) => !v)}
                  />
                </div>
              )}
            </div>

            {ytAuthMode === "api" ? (
              <div className="space-y-2">
                {ytShowGuide && <OfficialApiGuideBody platform="youtube" />}
                <div className="grid gap-2 sm:grid-cols-2">
                  <Input
                    className="h-8 text-xs"
                    value={ytClientId}
                    onChange={(e) => {
                      const val = e.target.value;
                      const parsed = tryExtractGoogleClientSecret(val);
                      if (parsed) {
                        setYtClientId(parsed.clientId);
                        if (parsed.clientSecret) setYtClientSecret(parsed.clientSecret);
                        setYtClientSecretJson(val);
                        return;
                      }
                      setYtClientId(val);
                    }}
                    placeholder="Client ID（或直接粘贴 JSON）"
                  />
                  <Input
                    className="h-8 text-xs"
                    type="password"
                    value={ytClientSecret}
                    onChange={(e) => setYtClientSecret(e.target.value)}
                    placeholder="Client Secret"
                  />
                </div>
                {ytShowJsonInput && (
                  <textarea
                    value={ytClientSecretJson}
                    onChange={(e) => {
                      const val = e.target.value;
                      setYtClientSecretJson(val);
                      const parsed = tryExtractGoogleClientSecret(val);
                      if (parsed) {
                        setYtClientId(parsed.clientId);
                        if (parsed.clientSecret) setYtClientSecret(parsed.clientSecret);
                      }
                    }}
                    rows={2}
                    placeholder="粘贴 Google Cloud 下载的 client_secret_*.json"
                    className="w-full rounded-lg border border-border bg-card px-2.5 py-1.5 font-mono text-[11px] text-foreground placeholder:text-muted-foreground/70 focus:outline-none focus:ring-1 focus:ring-primary"
                  />
                )}
                {ytShowManualToken && (
                  <div className="grid gap-2 sm:grid-cols-2">
                    <Input
                      className="h-8 text-xs"
                      type="password"
                      value={ytAccessToken}
                      onChange={(e) => setYtAccessToken(e.target.value)}
                      placeholder="Access Token（选填）"
                    />
                    <Input
                      className="h-8 text-xs"
                      type="password"
                      value={ytRefreshToken}
                      onChange={(e) => setYtRefreshToken(e.target.value)}
                      placeholder="Refresh Token（自动续期）"
                    />
                  </div>
                )}
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
                  <span>免费 · 支持定时与断点续传</span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setYtShowJsonInput((v) => !v)}
                      className="hover:text-foreground"
                    >
                      {ytShowJsonInput ? "收起 JSON" : "粘贴 JSON"}
                    </button>
                    <span className="text-border">·</span>
                    <button
                      type="button"
                      onClick={() => setYtShowManualToken((v) => !v)}
                      className="hover:text-foreground"
                    >
                      {ytShowManualToken ? "收起 Token" : "手动 Token"}
                    </button>
                  </div>
                </div>
              </div>
            ) : (
              <p className="text-[11px] text-muted-foreground">
                使用传统浏览器登录，后续可随时补充官方 API。
              </p>
            )}
          </div>
        )}

        {/* Dual-mode Threads API config */}
        {platform === "threads" && (
          <div className="space-y-2 rounded-xl border border-border bg-surface-subtle/40 p-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="inline-flex rounded-lg border border-border bg-card p-0.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setThAuthMode("api")}
                  className={`rounded-md px-2.5 py-0.5 font-medium transition-colors ${
                    thAuthMode === "api"
                      ? "bg-primary text-primary-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  官方 API · 推荐
                </button>
                <button
                  type="button"
                  onClick={() => setThAuthMode("browser")}
                  className={`rounded-md px-2.5 py-0.5 font-medium transition-colors ${
                    thAuthMode === "browser"
                      ? "bg-primary text-primary-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  浏览器
                </button>
              </div>
              {thAuthMode === "api" && (
                <OfficialApiGuideTrigger
                  open={thShowGuide}
                  onToggle={() => setThShowGuide((v) => !v)}
                />
              )}
            </div>

            {thAuthMode === "api" ? (
              <div className="space-y-2">
                {thShowGuide && <OfficialApiGuideBody platform="threads" />}
                <div className="grid gap-2 sm:grid-cols-[1.3fr_1fr]">
                  <Input
                    className="h-8 text-xs"
                    type="password"
                    value={thAccessToken}
                    onChange={(e) => setThAccessToken(e.target.value)}
                    placeholder="User Access Token（必填）"
                  />
                  <Input
                    className="h-8 text-xs"
                    value={thMediaBaseUrl}
                    onChange={(e) => setThMediaBaseUrl(e.target.value)}
                    placeholder="公网媒体前缀（选填，HTTPS）"
                  />
                </div>
                {thShowOAuthExchange && (
                  <div className="grid gap-2 sm:grid-cols-2">
                    <Input
                      className="h-8 text-xs"
                      value={thAppId}
                      onChange={(e) => setThAppId(e.target.value)}
                      placeholder="Threads App ID"
                    />
                    <Input
                      className="h-8 text-xs"
                      type="password"
                      value={thAppSecret}
                      onChange={(e) => setThAppSecret(e.target.value)}
                      placeholder="Threads App Secret"
                    />
                    <Input
                      className="h-8 text-xs"
                      value={thRedirectUri}
                      onChange={(e) => setThRedirectUri(e.target.value)}
                      placeholder="HTTPS Redirect URI"
                    />
                    <Input
                      className="h-8 text-xs"
                      value={thCode}
                      onChange={(e) => setThCode(e.target.value)}
                      placeholder="回调 code 参数"
                    />
                  </div>
                )}
                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
                  <span>本地视频未配前缀时自动回退浏览器</span>
                  <button
                    type="button"
                    onClick={() => setThShowOAuthExchange((v) => !v)}
                    className="hover:text-foreground"
                  >
                    {thShowOAuthExchange ? "收起 OAuth 换取" : "OAuth 换取 Token ▾"}
                  </button>
                </div>
              </div>
            ) : (
              <p className="text-[11px] text-muted-foreground">
                使用传统浏览器登录，后续可随时补充官方 API。
              </p>
            )}
          </div>
        )}

        {/* Inline X OAuth 2.0 PKCE config */}
        {platform === "x" && (
          <div className="space-y-3 rounded-xl border border-border bg-surface-subtle/50 p-3">
            <div className="flex items-center gap-1.5 text-xs font-medium">
              <KeyRound className="h-3.5 w-3.5" />
              X OAuth 2.0 (PKCE) 一键授权
            </div>
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              仅使用 X API v2（已移除即将停用的 OAuth 1.0a）。请先在 X Developer Portal 配置 Callback URI：
              <button
                type="button"
                onClick={() => {
                  void navigator.clipboard?.writeText("http://127.0.0.1:8787/callback");
                  setXCopiedCallback(true);
                  window.setTimeout(() => setXCopiedCallback(false), 1500);
                }}
                className="ml-1 inline-flex items-center gap-1 rounded border border-border bg-card px-1.5 py-0.5 font-mono text-[10px] text-foreground hover:border-foreground/30"
              >
                http://127.0.0.1:8787/callback
                <span>{xCopiedCallback ? "已复制" : "复制"}</span>
              </button>
              <br />
              授权范围：<code>tweet.read tweet.write users.read media.write offline.access</code>，支持自动续期。
            </p>
            <div className="grid gap-2 sm:grid-cols-2">
              <Input
                value={xOAuth2ClientId}
                onChange={(e) => setXOAuth2ClientId(e.target.value)}
                placeholder="Client ID（必填）"
              />
              <Input
                type="password"
                value={xOAuth2ClientSecret}
                onChange={(e) => setXOAuth2ClientSecret(e.target.value)}
                placeholder="Client Secret（机密应用选填）"
              />
            </div>
            <div className="border-t border-border/60 pt-2">
              <button
                type="button"
                onClick={() => setXShowManualToken((v) => !v)}
                className="text-[11px] text-muted-foreground hover:text-foreground"
              >
                {xShowManualToken ? "收起手动 Token 输入" : "高级：手动粘贴已有 OAuth 2.0 Token"}
              </button>
              {xShowManualToken && (
                <div className="mt-2 grid gap-2">
                  <Input
                    type="password"
                    value={xOAuth2Token}
                    onChange={(e) => setXOAuth2Token(e.target.value)}
                    placeholder="OAuth 2.0 Access Token（填写后直接验证，不弹出浏览器）"
                  />
                  <Input
                    type="password"
                    value={xOAuth2RefreshToken}
                    onChange={(e) => setXOAuth2RefreshToken(e.target.value)}
                    placeholder="Refresh Token（可选，配合 Client ID 自动续期）"
                  />
                </div>
              )}
            </div>
          </div>
        )}

        {/* Optional group selector */}
        {groups.length > 0 && (
          <div>
            <div className="mb-1.5 text-xs font-medium">3. 加入分组（可选，可跳过）</div>
            <div className="flex flex-wrap gap-1.5">
              {groups.map((g) => {
                const checked = selectedGroupIds.includes(g.id);
                return (
                  <button
                    key={g.id}
                    type="button"
                    onClick={() => setSelectedGroupIds((prev) => toggleId(prev, g.id))}
                    className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs transition-colors ${
                      checked
                        ? "border-primary bg-primary/10 font-medium text-foreground"
                        : "border-border bg-card text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {checked && <Check className="h-3 w-3 text-primary" />}
                    <span>{g.name}</span>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {/* Collapsible advanced settings */}
        <div className="rounded-lg border border-border bg-surface-subtle/40 px-3 py-2">
          <button
            type="button"
            onClick={() => setShowAdvanced((v) => !v)}
            className="flex w-full items-center justify-between text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <span>高级设置（独立代理与备注）</span>
            <ChevronDown
              className={`h-3.5 w-3.5 transition-transform duration-150 ease-[var(--ease-apple)] ${showAdvanced ? "rotate-180" : ""}`}
            />
          </button>
          <AnimatePresence initial={false}>
            {showAdvanced && (
              <motion.div
                initial={{ height: 0, opacity: 0 }}
                animate={{ height: "auto", opacity: 1 }}
                exit={{ height: 0, opacity: 0, transition: MOTION_TRANSITIONS.exit }}
                transition={MOTION_TRANSITIONS.disclosure}
                className="overflow-hidden"
              >
                <div className="space-y-3 pb-1 pt-3">
                  <div>
                    <label htmlFor="add-acc-proxy" className="mb-1 block text-xs font-medium">
                      独立代理（可选，密码自动隐藏）
                    </label>
                    <Input
                      id="add-acc-proxy"
                      value={proxyUrl}
                      onChange={(e) => setProxyUrl(e.target.value)}
                      placeholder="http://127.0.0.1:7890 或 socks5://..."
                    />
                  </div>
                  <div>
                    <label htmlFor="add-acc-notes" className="mb-1 block text-xs font-medium">
                      备注（可选，后续可修改）
                    </label>
                    <Input
                      id="add-acc-notes"
                      value={notes}
                      onChange={(e) => setNotes(e.target.value)}
                      placeholder="账号定位或用途说明"
                    />
                  </div>
                </div>
              </motion.div>
            )}
          </AnimatePresence>
        </div>

        {statusText && !(activeSession && isActiveLoginStatus(activeSession.status)) && (
          <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50/70 px-3 py-2 text-xs text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-200">
            <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
            <span>{statusText}</span>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <Button
            type="button"
            variant="ghost"
            disabled={busy === "creating" || (busy === "logging_in" && !activeSession)}
            onClick={handleClose}
          >
            {activeSession && isActiveLoginStatus(activeSession.status)
              ? "后台等待（关闭）"
              : createdAccount
                ? "稍后登录（关闭）"
                : "取消"}
          </Button>
          {!createdAccount && (
            <Button
              type="button"
              variant="outline"
              disabled={busy !== "idle" || !selectedSelectable}
              onClick={() => void submitCreate(false)}
            >
              仅先添加
            </Button>
          )}
          {createdAccount &&
            platform === "bilibili" &&
            !(activeSession && isActiveLoginStatus(activeSession.status)) && (
              <Button
                type="button"
                variant="outline"
                disabled={busy !== "idle" || !selectedSelectable}
                onClick={() => void submitCreate(true, "terminal_fallback")}
              >
                备用终端登录
              </Button>
            )}
          <Button
            type="button"
            disabled={busy !== "idle" || !selectedSelectable}
            onClick={() => void submitCreate(true)}
          >
            {busy === "logging_in" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : platform === "x" || (platform === "youtube" && ytAuthMode === "api") || (platform === "threads" && thAuthMode === "api") ? (
              <KeyRound className="h-3.5 w-3.5" />
            ) : (
              <QrCode className="h-3.5 w-3.5" />
            )}
            {busy === "logging_in"
              ? platform === "x"
                ? xOAuth2Token.trim()
                  ? "验证 Token 中..."
                  : "等待浏览器授权..."
                : platform === "youtube" && ytAuthMode === "api"
                  ? "等待 YouTube 授权..."
                  : platform === "threads" && thAuthMode === "api"
                    ? "验证 Threads Token..."
                    : "等待扫码登录..."
              : createdAccount
                ? platform === "x"
                  ? xOAuth2Token.trim()
                    ? "重试验证 Token"
                    : "重试 X 授权"
                  : platform === "youtube" && ytAuthMode === "api"
                    ? "重试 YouTube API 授权"
                    : platform === "threads" && thAuthMode === "api"
                      ? "重试 Threads API 验证"
                      : "重试扫码登录"
                : platform === "x"
                  ? xOAuth2Token.trim()
                    ? "添加并验证 Token"
                    : "添加并一键授权 X"
                  : platform === "youtube" && ytAuthMode === "api"
                    ? ytAccessToken.trim() || ytRefreshToken.trim()
                      ? "添加并验证 YouTube Token"
                      : "添加并一键授权 YouTube"
                    : platform === "threads" && thAuthMode === "api"
                      ? thCode.trim()
                        ? "添加并换取长期 Token"
                        : "添加并验证 Threads Token"
                      : platform === "youtube" || platform === "threads"
                        ? "添加并浏览器登录"
                        : "添加并扫码登录"}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
