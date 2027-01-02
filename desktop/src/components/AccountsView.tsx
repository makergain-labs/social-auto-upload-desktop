import { useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { describeAutoCheck, setAccountsCheckProgress, summarizeAccountChecks, useAccountsCheckProgress } from "@/lib/accountCheck";
import { MOTION_SPRINGS, MOTION_TRANSITIONS } from "@/lib/motion";
import {
  AlertTriangle,
  Check,
  Edit3,
  ExternalLink,
  FileText,
  FolderKanban,
  KeyRound,
  Layers,
  LayoutGrid,
  List,
  Loader2,
  LogOut,
  MoreHorizontal,
  Plus,
  QrCode,
  Search,
  ShieldCheck,
  Tag,
  Trash2,
  UserPlus,
  Users,
  X,
} from "lucide-react";
import { AddAccountDialog } from "@/components/AddAccountDialog";
import {
  tryExtractGoogleClientSecret,
} from "@/components/OfficialApiGuide";
import { LoginImport } from "@/components/LoginImport";
import { OpenBackendButton } from "@/components/OpenBackendButton";
import { AccountAvatar, PlatformIcon, getGroupColor } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { TabsBar } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import {
  getAccountDisplayName,
  getLoginSessionCaution,
  getLoginSessionDetail,
  getLoginSessionGuidance,
  getLoginSessionHeadline,
  getPlatformDisabledReason,
  isActiveLoginStatus,
  isPlatformSelectable,
  matchesPlatformOrAccountSearch,
  mergeLoginSession,
  PLATFORM_CATALOG,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
  type LoginSessionInfo,
  type PlatformPolicyItem,
  type SystemLogEntry,
  type ThreadsCredentialsStatus,
  type XCredentialsStatus,
  type YouTubeCredentialsStatus,
} from "@/lib/api";

import {
  GROUP_BY_PLATFORM_STORAGE_KEY,
  LAYOUT_STORAGE_KEY,
  StatusPill,
  readInitialGroupByPlatform,
  readInitialLayoutMode,
  toggleId,
  type AccountLayoutMode,
  type WorkspaceTab,
} from "@/components/accounts/AccountHelpers";
import { AccountLogsDialog } from "@/components/accounts/AccountLogsDialog";
import {
  ThreadsCredentialsDialog,
  XOAuthCredentialsDialog,
  YouTubeCredentialsDialog,
} from "@/components/accounts/OAuthCredentialsDialogs";

const YOUTUBE_REAUTH_REASON = "授权失效了。常见原因：Google 后台还停在“测试”状态。";

const usesYouTubeApi = (acc: Account) =>
  acc.platform === "youtube" && (acc.auth_mode === "api" || acc.auth_mode === "both");

export function AccountsView({
  groups,
  accounts,
  policies,
  loginSessions,
  onLoginSessionUpdate,
  onLoginSessionsSync,
  onRefresh,
  onOpenSystemLogs,
}: {
  groups: AccountGroup[];
  accounts: Account[];
  policies?: Record<string, PlatformPolicyItem>;
  loginSessions?: Record<string, LoginSessionInfo>;
  onLoginSessionUpdate?: (session: LoginSessionInfo) => void;
  onLoginSessionsSync?: (sessions: LoginSessionInfo[]) => void;
  onRefresh: () => void;
  onOpenSystemLogs?: (accountId?: string) => void;
}) {
  const [tab, setTab] = useState<WorkspaceTab>("accounts");
  const [layoutMode, setLayoutMode] = useState<AccountLayoutMode>(readInitialLayoutMode);
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [feedbackTone, setFeedbackTone] = useState<"info" | "success" | "error">("info");
  const [feedbackAccount, setFeedbackAccount] = useState<Account | null>(null);
  const [busyAccountId, setBusyAccountId] = useState<string | null>(null);
  const [openingBrowserId, setOpeningBrowserId] = useState<string | null>(null);
  const [completingAccountId, setCompletingAccountId] = useState<string | null>(null);
  const [switchingFallbackAccountId, setSwitchingFallbackAccountId] = useState<string | null>(null);
  const [localSessions, setLocalSessions] = useState<Record<string, LoginSessionInfo>>({});
  const handledTerminalSessionsRef = useRef<Set<string>>(new Set());
  const [accountLogTarget, setAccountLogTarget] = useState<Account | null>(null);
  const [accountLogs, setAccountLogs] = useState<SystemLogEntry[]>([]);
  const [accountLogsLoading, setAccountLogsLoading] = useState(false);
  const [accountLogsCopied, setAccountLogsCopied] = useState(false);
  const [expandedAccountLogIds, setExpandedAccountLogIds] = useState<number[]>([]);
  const [accountSearch, setAccountSearch] = useState("");
  const [platformFilter, setPlatformFilter] = useState("all");
  const [groupFilter, setGroupFilter] = useState<string>("all");
  const [healthFilter, setHealthFilter] = useState<"all" | "ok" | "auth_required" | "unknown">("all");
  const [groupByPlatform, setGroupByPlatform] = useState<boolean>(readInitialGroupByPlatform);
  const [batchChecking, setBatchChecking] = useState(false);
  const checkProgress = useAccountsCheckProgress();

  const changeLayoutMode = (next: AccountLayoutMode) => {
    setLayoutMode(next);
    setOpenMenuId(null);
    try {
      localStorage.setItem(LAYOUT_STORAGE_KEY, next);
    } catch {
      // ignore storage failure
    }
  };

  const toggleGroupByPlatform = () => {
    setGroupByPlatform((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(GROUP_BY_PLATFORM_STORAGE_KEY, next ? "1" : "0");
      } catch {
        // ignore storage failure
      }
      return next;
    });
  };

  useEffect(() => {
    if (
      groupFilter !== "all" &&
      groupFilter !== "__ungrouped__" &&
      !groups.some((g) => g.id === groupFilter)
    ) {
      setGroupFilter("all");
    }
  }, [groupFilter, groups]);

  const handleOpenBrowser = async (acc: Account) => {
    setOpeningBrowserId(acc.id);
    try {
      const res = await sauApi.openAccountBrowser(acc.id);
      setFeedbackTone("info");
      setFeedbackAccount(null);
      setFeedback(res.message);
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(acc);
      setFeedback(
        `${acc.display_name} 进入创作后台失败：${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      setOpeningBrowserId((curr) => (curr === acc.id ? null : curr));
    }
  };

  const openAccountLogs = async (acc: Account) => {
    setAccountLogTarget(acc);
    setAccountLogsLoading(true);
    setAccountLogsCopied(false);
    setExpandedAccountLogIds([]);
    try {
      const entries = await sauApi.listSystemLogs({ account_id: acc.id, limit: 50 });
      setAccountLogs(entries);
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(acc);
      setFeedback(err instanceof Error ? err.message : String(err));
      setAccountLogs([]);
    } finally {
      setAccountLogsLoading(false);
    }
  };

  useEffect(() => {
    if (!loginSessions) return;
    setLocalSessions((prev) => {
      const next: Record<string, LoginSessionInfo> = {};
      for (const [aid, incoming] of Object.entries(loginSessions)) {
        next[aid] = mergeLoginSession(prev[aid], incoming);
      }
      return next;
    });
  }, [loginSessions]);

  const effectiveSessions: Record<string, LoginSessionInfo> = (() => {
    const merged: Record<string, LoginSessionInfo> = {};
    const parentKeys = loginSessions ? new Set(Object.keys(loginSessions)) : null;
    const parentEpoch = loginSessions
      ? Object.values(loginSessions).find((s) => Boolean(s.daemon_epoch))?.daemon_epoch
      : undefined;
    for (const [aid, local] of Object.entries(localSessions)) {
      if (parentEpoch && local.daemon_epoch && local.daemon_epoch !== parentEpoch) continue;
      if (parentKeys && !parentKeys.has(aid) && !isActiveLoginStatus(local.status)) continue;
      merged[aid] = local;
    }
    if (loginSessions) {
      for (const [aid, incoming] of Object.entries(loginSessions)) {
        merged[aid] = mergeLoginSession(merged[aid], incoming);
      }
    }
    return merged;
  })();

  const applySession = (session: LoginSessionInfo) => {
    onLoginSessionUpdate?.(session);
    setLocalSessions((prev) => ({
      ...prev,
      [session.account_id]: mergeLoginSession(prev[session.account_id], session),
    }));
  };

  useEffect(() => {
    const activeIds = Object.values(effectiveSessions)
      .filter((s) => isActiveLoginStatus(s.status))
      .map((s) => s.account_id);
    if (activeIds.length === 0) return;
    const timer = window.setInterval(async () => {
      try {
        const list = await sauApi.listLoginSessions();
        onLoginSessionsSync?.(list);
        setLocalSessions((prev) => {
          const next: Record<string, LoginSessionInfo> = {};
          for (const item of list) {
            next[item.account_id] = mergeLoginSession(prev[item.account_id], item);
          }
          return next;
        });
      } catch {
        // transient poll error
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [Object.values(effectiveSessions).filter((s) => isActiveLoginStatus(s.status)).map((s) => s.session_id).join(",")]);

  useEffect(() => {
    for (const sess of Object.values(effectiveSessions)) {
      if (isActiveLoginStatus(sess.status) || sess.status === "idle" || !sess.session_id) continue;
      const key = `${sess.session_id}:${sess.status}`;
      if (handledTerminalSessionsRef.current.has(key)) continue;
      handledTerminalSessionsRef.current.add(key);
      const matched = accounts.find((a) => a.id === sess.account_id);
      const label = matched?.display_name || sess.display_name || sess.account_id;
      if (sess.status === "succeeded") {
        setFeedbackTone("success");
        setFeedbackAccount(null);
        setFeedback(
          sess.message && sess.message !== "登录成功"
            ? `${label} 登录成功：${sess.message}`
            : `${label} 已登录成功`,
        );
        onRefresh();
      } else if (sess.status === "failed") {
        setFeedbackTone("error");
        setFeedbackAccount(matched ?? null);
        setFeedback(`${label} 扫码登录失败：${sess.message || "请查看失败详情"}`);
        onRefresh();
      }
    }
  }, [effectiveSessions, accounts, onRefresh]);

  useEffect(() => {
    if (!openMenuId) return;
    const handleOutside = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target?.closest("[data-account-menu]")) {
        setOpenMenuId(null);
      }
    };
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpenMenuId(null);
    };
    document.addEventListener("mousedown", handleOutside);
    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      document.removeEventListener("keydown", handleKey);
    };
  }, [openMenuId]);

  const accountById = useMemo(
    () => new Map(accounts.map((a) => [a.id, a])),
    [accounts],
  );

  // Add account modal
  const [showAddAccount, setShowAddAccount] = useState(false);

  // Edit single account details (name, notes, proxy)
  const [editingInfoAccount, setEditingInfoAccount] = useState<Account | null>(null);
  const [editDisplayName, setEditDisplayName] = useState("");
  const [editNotes, setEditNotes] = useState("");
  const [editProxyUrl, setEditProxyUrl] = useState("");
  const [editClearProxy, setEditClearProxy] = useState(false);

  // Confirm delete account modal
  const [deletingAccount, setDeletingAccount] = useState<Account | null>(null);
  const [deletingAccountBusy, setDeletingAccountBusy] = useState(false);

  // X OAuth 2.0 PKCE modal
  const [xCredAccount, setXCredAccount] = useState<Account | null>(null);
  const [xCredStatus, setXCredStatus] = useState<XCredentialsStatus | null>(null);
  const [xOAuth2ClientId, setXOAuth2ClientId] = useState("");
  const [xOAuth2ClientSecret, setXOAuth2ClientSecret] = useState("");
  const [xShowManualToken, setXShowManualToken] = useState(false);
  const [xOAuth2Token, setXOAuth2Token] = useState("");
  const [xOAuth2RefreshToken, setXOAuth2RefreshToken] = useState("");
  const [xCopiedCallback, setXCopiedCallback] = useState(false);
  const [xCredBusy, setXCredBusy] = useState(false);
  const [xCredMessage, setXCredMessage] = useState<string | null>(null);

  const openXCredModal = async (acc: Account) => {
    setXCredAccount(acc);
    setXCredStatus(null);
    setXCredMessage(null);
    setXOAuth2ClientId("");
    setXOAuth2ClientSecret("");
    setXShowManualToken(false);
    setXOAuth2Token("");
    setXOAuth2RefreshToken("");
    setXCopiedCallback(false);
    setOpenMenuId(null);
    try {
      const st = await sauApi.getXCredentials(acc.id);
      setXCredStatus(st);
    } catch (err) {
      setXCredMessage(`读取授权状态失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleAuthorizeXOAuth2 = async () => {
    if (!xCredAccount) return;
    setXCredBusy(true);
    setXCredMessage("正在打开浏览器，请在 X 页面完成 OAuth 2.0 授权...");
    try {
      const res = await sauApi.authorizeXOAuth2(xCredAccount.id, {
        oauth2_client_id: xOAuth2ClientId.trim() || null,
        oauth2_client_secret: xOAuth2ClientSecret.trim() || null,
      });
      setXCredStatus(res);
      setXCredMessage(res.verify_message || (res.verified ? "X OAuth 2.0 授权成功" : "授权失败"));
      setFeedbackTone(res.verified ? "success" : "error");
      setFeedbackAccount(res.verified ? null : xCredAccount);
      setFeedback(`${xCredAccount.display_name} X OAuth 2.0：${res.verify_message || "已更新"}`);
      onRefresh();
    } catch (err) {
      setXCredMessage(`授权失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setXCredBusy(false);
    }
  };

  const handleSaveXCreds = async () => {
    if (!xCredAccount) return;
    setXCredBusy(true);
    setXCredMessage(null);
    try {
      const res = await sauApi.saveXCredentials(xCredAccount.id, {
        oauth2_client_id: xOAuth2ClientId.trim() || null,
        oauth2_client_secret: xOAuth2ClientSecret.trim() || null,
        oauth2_access_token: xOAuth2Token.trim() || null,
        oauth2_refresh_token: xOAuth2RefreshToken.trim() || null,
        verify_now: true,
      });
      setXCredStatus(res);
      setXCredMessage(res.verify_message || (res.verified ? "X OAuth 2.0 验证通过" : "已保存，但验证未通过"));
      setFeedbackTone(res.verified ? "success" : "error");
      setFeedbackAccount(res.verified ? null : xCredAccount);
      setFeedback(`${xCredAccount.display_name} X OAuth 2.0：${res.verify_message || "已更新"}`);
      onRefresh();
    } catch (err) {
      setXCredMessage(`保存失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setXCredBusy(false);
    }
  };

  const handleDeleteXCreds = async () => {
    if (!xCredAccount) return;
    setXCredBusy(true);
    try {
      const res = await sauApi.deleteXCredentials(xCredAccount.id);
      setXCredStatus(res);
      setXCredMessage("已清除本机保存的 X OAuth 2.0 凭证");
      onRefresh();
    } catch (err) {
      setXCredMessage(`清除失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setXCredBusy(false);
    }
  };

  // YouTube Data API v3 modal
  const [ytCredAccount, setYtCredAccount] = useState<Account | null>(null);
  const [ytCredStatus, setYtCredStatus] = useState<YouTubeCredentialsStatus | null>(null);
  const [ytClientSecretJson, setYtClientSecretJson] = useState("");
  const [ytClientId, setYtClientId] = useState("");
  const [ytClientSecret, setYtClientSecret] = useState("");
  const [ytShowManualToken, setYtShowManualToken] = useState(false);
  const [ytShowJsonInput, setYtShowJsonInput] = useState(false);
  const [ytShowGuide, setYtShowGuide] = useState(false);
  const [ytAccessToken, setYtAccessToken] = useState("");
  const [ytRefreshToken, setYtRefreshToken] = useState("");
  const [ytCopiedCallback, setYtCopiedCallback] = useState(false);
  const [ytCredBusy, setYtCredBusy] = useState(false);
  const [ytCredMessage, setYtCredMessage] = useState<string | null>(null);

  const openYouTubeCredModal = async (acc: Account) => {
    setYtCredAccount(acc);
    setYtCredStatus(null);
    setYtCredMessage(null);
    setYtClientSecretJson("");
    setYtClientId("");
    setYtClientSecret("");
    setYtShowManualToken(false);
    setYtShowJsonInput(false);
    setYtShowGuide(false);
    setYtAccessToken("");
    setYtRefreshToken("");
    setYtCopiedCallback(false);
    setOpenMenuId(null);
    try {
      const st = await sauApi.getYouTubeCredentials(acc.id);
      setYtCredStatus(st);
    } catch (err) {
      setYtCredMessage(`读取授权状态失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleAuthorizeYouTube = async () => {
    if (!ytCredAccount) return;
    setYtCredBusy(true);
    setYtCredMessage("正在打开浏览器，请在 Google 页面完成 YouTube 授权...");
    try {
      const res = await sauApi.authorizeYouTubeOAuth2(ytCredAccount.id, {
        client_id: ytClientId.trim() || null,
        client_secret: ytClientSecret.trim() || null,
        client_secret_json: ytClientSecretJson.trim() || null,
      });
      setYtCredStatus(res);
      setYtCredMessage(res.verify_message || (res.verified ? "YouTube Data API v3 授权成功" : "授权失败"));
      setFeedbackTone(res.verified ? "success" : "error");
      setFeedbackAccount(res.verified ? null : ytCredAccount);
      setFeedback(`${ytCredAccount.display_name} YouTube API：${res.verify_message || "已更新"}`);
      onRefresh();
    } catch (err) {
      setYtCredMessage(`授权失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setYtCredBusy(false);
    }
  };

  const handleSaveYouTubeCreds = async () => {
    if (!ytCredAccount) return;
    setYtCredBusy(true);
    setYtCredMessage(null);
    try {
      const res = await sauApi.saveYouTubeCredentials(ytCredAccount.id, {
        client_id: ytClientId.trim() || null,
        client_secret: ytClientSecret.trim() || null,
        client_secret_json: ytClientSecretJson.trim() || null,
        access_token: ytAccessToken.trim() || null,
        refresh_token: ytRefreshToken.trim() || null,
        verify_now: true,
      });
      setYtCredStatus(res);
      setYtCredMessage(res.verify_message || (res.verified ? "YouTube API 验证通过" : "已保存，但验证未通过"));
      setFeedbackTone(res.verified ? "success" : "error");
      setFeedbackAccount(res.verified ? null : ytCredAccount);
      setFeedback(`${ytCredAccount.display_name} YouTube API：${res.verify_message || "已更新"}`);
      onRefresh();
    } catch (err) {
      setYtCredMessage(`保存失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setYtCredBusy(false);
    }
  };

  const handleDeleteYouTubeCreds = async () => {
    if (!ytCredAccount) return;
    setYtCredBusy(true);
    try {
      const res = await sauApi.deleteYouTubeCredentials(ytCredAccount.id);
      setYtCredStatus(res);
      setYtCredMessage(
        res.browser_configured
          ? "已清除 YouTube API 凭据（仍保留原有浏览器登录态）"
          : "已清除本机保存的 YouTube API 凭据",
      );
      onRefresh();
    } catch (err) {
      setYtCredMessage(`清除失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setYtCredBusy(false);
    }
  };

  // Threads official API modal
  const [thCredAccount, setThCredAccount] = useState<Account | null>(null);
  const [thCredStatus, setThCredStatus] = useState<ThreadsCredentialsStatus | null>(null);
  const [thAccessToken, setThAccessToken] = useState("");
  const [thMediaBaseUrl, setThMediaBaseUrl] = useState("");
  const [thShowOAuthExchange, setThShowOAuthExchange] = useState(false);
  const [thShowGuide, setThShowGuide] = useState(false);
  const [thAppId, setThAppId] = useState("");
  const [thAppSecret, setThAppSecret] = useState("");
  const [thRedirectUri, setThRedirectUri] = useState("");
  const [thCode, setThCode] = useState("");
  const [thCredBusy, setThCredBusy] = useState(false);
  const [thCredMessage, setThCredMessage] = useState<string | null>(null);

  const openThreadsCredModal = async (acc: Account) => {
    setThCredAccount(acc);
    setThCredStatus(null);
    setThCredMessage(null);
    setThAccessToken("");
    setThMediaBaseUrl("");
    setThShowOAuthExchange(false);
    setThShowGuide(false);
    setThAppId("");
    setThAppSecret("");
    setThRedirectUri("");
    setThCode("");
    setOpenMenuId(null);
    try {
      const st = await sauApi.getThreadsCredentials(acc.id);
      setThCredStatus(st);
      setThMediaBaseUrl(st.media_base_url || "");
    } catch (err) {
      setThCredMessage(`读取授权状态失败：${err instanceof Error ? err.message : String(err)}`);
    }
  };

  const handleSaveThreadsCreds = async () => {
    if (!thCredAccount) return;
    setThCredBusy(true);
    setThCredMessage(null);
    try {
      const trimmedBase = thMediaBaseUrl.trim();
      const res = await sauApi.saveThreadsCredentials(thCredAccount.id, {
        app_id: thAppId.trim() || null,
        app_secret: thAppSecret.trim() || null,
        access_token: thAccessToken.trim() || null,
        media_base_url: trimmedBase || null,
        clear_media_base_url: !trimmedBase && Boolean(thCredStatus?.media_base_url),
        verify_now: Boolean(thAccessToken.trim()),
      });
      setThCredStatus(res);
      setThCredMessage(
        res.verify_message ||
          (res.verified === true
            ? "Threads 官方 API 验证通过"
            : thAccessToken.trim()
              ? "已保存，但验证未通过"
              : "已保存 Threads API 配置"),
      );
      if (thAccessToken.trim()) {
        setFeedbackTone(res.verified ? "success" : "error");
        setFeedbackAccount(res.verified ? null : thCredAccount);
        setFeedback(`${thCredAccount.display_name} Threads API：${res.verify_message || "已更新"}`);
      }
      onRefresh();
    } catch (err) {
      setThCredMessage(`保存失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setThCredBusy(false);
    }
  };

  const handleExchangeThreadsOAuth = async () => {
    if (!thCredAccount) return;
    setThCredBusy(true);
    setThCredMessage("正在换取 60 天长期 Token...");
    try {
      const res = await sauApi.exchangeThreadsOAuth(thCredAccount.id, {
        app_id: thAppId.trim() || null,
        app_secret: thAppSecret.trim() || null,
        redirect_uri: thRedirectUri.trim(),
        code: thCode.trim(),
        media_base_url: thMediaBaseUrl.trim() || null,
      });
      setThCredStatus(res);
      setThCredMessage(res.verify_message || (res.verified ? "已换取并验证长期 Token" : "换取失败"));
      setFeedbackTone(res.verified ? "success" : "error");
      setFeedbackAccount(res.verified ? null : thCredAccount);
      setFeedback(`${thCredAccount.display_name} Threads API：${res.verify_message || "已更新"}`);
      onRefresh();
    } catch (err) {
      setThCredMessage(`换取失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setThCredBusy(false);
    }
  };

  const handleDeleteThreadsCreds = async () => {
    if (!thCredAccount) return;
    setThCredBusy(true);
    try {
      const res = await sauApi.deleteThreadsCredentials(thCredAccount.id);
      setThCredStatus(res);
      setThCredMessage(
        res.browser_configured
          ? "已清除 Threads API 凭据（仍保留原有浏览器登录态）"
          : "已清除本机保存的 Threads API 凭据",
      );
      onRefresh();
    } catch (err) {
      setThCredMessage(`清除失败：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setThCredBusy(false);
    }
  };

  // Edit single account's joined groups
  const [editingAccount, setEditingAccount] = useState<Account | null>(null);
  const [selectedGroupIds, setSelectedGroupIds] = useState<string[]>([]);

  // Add group modal
  const [showAddGroup, setShowAddGroup] = useState(false);
  const [groupName, setGroupName] = useState("");
  const [groupTags, setGroupTags] = useState("");
  const [newGroupAccountIds, setNewGroupAccountIds] = useState<string[]>([]);
  const [excludedPlatforms, setExcludedPlatforms] = useState<string[]>([]);

  const loggedInSelectablePlatforms = useMemo(() => {
    const set = new Set<string>();
    for (const acc of accounts) {
      if (acc.health_status === "ok" && isPlatformSelectable(acc.platform, policies)) {
        set.add(acc.platform);
      }
    }
    const ordered: string[] = [];
    for (const key of Object.keys(PLATFORM_LABELS)) {
      if (set.has(key)) {
        ordered.push(key);
        set.delete(key);
      }
    }
    for (const key of set) {
      ordered.push(key);
    }
    return ordered;
  }, [accounts, policies]);

  // Manage single group's accounts
  const [managingGroup, setManagingGroup] = useState<AccountGroup | null>(null);
  const [selectedMemberIds, setSelectedMemberIds] = useState<string[]>([]);
  const [manageAccountSearch, setManageAccountSearch] = useState("");
  const [manageAccountPlatformFilter, setManageAccountPlatformFilter] = useState<string>("all");
  const [manageOnlySelected, setManageOnlySelected] = useState(false);
  const [addAccountDefaultGroupIds, setAddAccountDefaultGroupIds] = useState<string[]>([]);
  const pendingManageGroupRef = useRef<{ group: AccountGroup; draftSelectedIds: string[] } | null>(null);

  // Confirm delete group modal
  const [deletingGroup, setDeletingGroup] = useState<AccountGroup | null>(null);

  const openEditAccountGroups = (acc: Account) => {
    setEditingAccount(acc);
    setSelectedGroupIds(Array.from(new Set(acc.group_ids ?? [])));
  };

  const openManageGroupMembers = (group: AccountGroup) => {
    setManagingGroup(group);
    setSelectedMemberIds(Array.from(new Set(group.account_ids ?? [])));
    setManageAccountSearch("");
    setManageAccountPlatformFilter("all");
    setManageOnlySelected(false);
  };

  const openAddAccountFromManageGroup = () => {
    if (!managingGroup) return;
    pendingManageGroupRef.current = {
      group: managingGroup,
      draftSelectedIds: Array.from(new Set(selectedMemberIds)),
    };
    setAddAccountDefaultGroupIds([managingGroup.id]);
    setManagingGroup(null);
    setShowAddAccount(true);
  };

  const openDeleteGroupFromManageGroup = () => {
    if (!managingGroup) return;
    pendingManageGroupRef.current = {
      group: managingGroup,
      draftSelectedIds: Array.from(new Set(selectedMemberIds)),
    };
    setManagingGroup(null);
    setDeletingGroup(managingGroup);
  };

  const closeDeleteGroupDialog = () => {
    setDeletingGroup(null);
    const pending = pendingManageGroupRef.current;
    if (pending) {
      pendingManageGroupRef.current = null;
      const latestGroup = groups.find((g) => g.id === pending.group.id) ?? pending.group;
      setManagingGroup(latestGroup);
      setSelectedMemberIds(Array.from(new Set(pending.draftSelectedIds)));
    }
  };

  const platformCatalogOrder = useMemo(() => {
    const map = new Map<string, number>();
    PLATFORM_CATALOG.forEach((p, idx) => map.set(p.key, idx));
    return map;
  }, []);

  const managePresentPlatforms = useMemo(() => {
    const present = Array.from(new Set(accounts.map((a) => a.platform)));
    return present.sort((a, b) => {
      const ia = platformCatalogOrder.get(a) ?? Number.MAX_SAFE_INTEGER;
      const ib = platformCatalogOrder.get(b) ?? Number.MAX_SAFE_INTEGER;
      if (ia !== ib) return ia - ib;
      return a.localeCompare(b);
    });
  }, [accounts, platformCatalogOrder]);

  const manageFilteredAccounts = useMemo(() => {
    const q = manageAccountSearch.trim();
    return accounts.filter((acc) => {
      if (manageOnlySelected && !selectedMemberIds.includes(acc.id)) {
        return false;
      }
      if (manageAccountPlatformFilter !== "all" && acc.platform !== manageAccountPlatformFilter) {
        return false;
      }
      if (q) {
        const matched = matchesPlatformOrAccountSearch(q, {
          platform: acc.platform,
          accountName: `${acc.display_name} ${acc.platform_nickname ?? ""}`.trim(),
          title: acc.notes ?? "",
          id: acc.id,
        });
        if (!matched) return false;
      }
      return true;
    });
  }, [accounts, manageAccountPlatformFilter, manageAccountSearch, manageOnlySelected, selectedMemberIds]);

  const manageGroupedByPlatform = useMemo(() => {
    const map: Record<string, Account[]> = {};
    for (const acc of manageFilteredAccounts) {
      (map[acc.platform] ||= []).push(acc);
    }
    return map;
  }, [manageFilteredAccounts]);

  const toggleManageVisibleSelection = (select: boolean) => {
    const eligible = manageFilteredAccounts.filter((acc) =>
      isPlatformSelectable(acc.platform, policies),
    );
    if (eligible.length === 0) return;
    setSelectedMemberIds((prev) => {
      const next = new Set(prev);
      eligible.forEach((acc) => {
        if (select) next.add(acc.id);
        else next.delete(acc.id);
      });
      return Array.from(next);
    });
  };

  const toggleManagePlatformSection = (platformKey: string) => {
    const eligible = (manageGroupedByPlatform[platformKey] ?? []).filter((acc) =>
      isPlatformSelectable(acc.platform, policies),
    );
    if (eligible.length === 0) return;
    setSelectedMemberIds((prev) => {
      const prevSet = new Set(prev);
      const allSelected = eligible.every((acc) => prevSet.has(acc.id));
      eligible.forEach((acc) => {
        if (allSelected) prevSet.delete(acc.id);
        else prevSet.add(acc.id);
      });
      return Array.from(prevSet);
    });
  };

  const openEditAccountInfo = (acc: Account) => {
    setEditingInfoAccount(acc);
    setEditDisplayName(acc.display_name);
    setEditNotes(acc.notes || "");
    setEditProxyUrl("");
    setEditClearProxy(false);
  };

  const handleSaveAccountInfo = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingInfoAccount || !editDisplayName.trim()) return;
    try {
      const payload: {
        display_name: string;
        notes: string;
        proxy_url?: string | null;
        clear_proxy?: boolean;
      } = {
        display_name: editDisplayName.trim(),
        notes: editNotes.trim(),
      };
      if (editClearProxy) {
        payload.clear_proxy = true;
      } else if (editProxyUrl.trim()) {
        payload.proxy_url = editProxyUrl.trim();
      }
      await sauApi.updateAccount(editingInfoAccount.id, payload);
      setFeedbackTone("success");
      setFeedbackAccount(null);
      setFeedback(`已更新「${editDisplayName.trim()}」的账号信息`);
      setEditingInfoAccount(null);
      onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(null);
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmDeleteAccount = async () => {
    if (!deletingAccount) return;
    setDeletingAccountBusy(true);
    try {
      await sauApi.deleteAccount(deletingAccount.id);
      setFeedbackTone("info");
      setFeedbackAccount(null);
      setFeedback(`已删除账号「${deletingAccount.display_name}」`);
      setDeletingAccount(null);
      onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(null);
      setFeedback(err instanceof Error ? err.message : String(err));
      setDeletingAccount(null);
    } finally {
      setDeletingAccountBusy(false);
    }
  };

  const healthCounts = useMemo(() => {
    let ok = 0;
    let authRequired = 0;
    let unknown = 0;
    for (const acc of accounts) {
      if (acc.health_status === "ok") ok += 1;
      else if (acc.health_status === "auth_required") authRequired += 1;
      else unknown += 1;
    }
    return {
      all: accounts.length,
      ok,
      auth_required: authRequired,
      unknown,
    };
  }, [accounts]);

  const availablePlatforms = useMemo(
    () => Array.from(new Set(accounts.map((a) => a.platform))),
    [accounts],
  );

  const filteredAccounts = useMemo(
    () =>
      accounts.filter((acc) => {
        if (platformFilter !== "all" && acc.platform !== platformFilter) return false;
        if (groupFilter === "__ungrouped__") {
          if ((acc.group_ids?.length ?? 0) > 0 || (acc.groups?.length ?? 0) > 0) return false;
        } else if (groupFilter !== "all") {
          const inGroup =
            (acc.group_ids ?? []).includes(groupFilter) ||
            (acc.groups ?? []).some((g) => g.id === groupFilter);
          if (!inGroup) return false;
        }
        if (healthFilter !== "all") {
          if (healthFilter === "ok" && acc.health_status !== "ok") return false;
          if (healthFilter === "auth_required" && acc.health_status !== "auth_required") return false;
          if (
            healthFilter === "unknown" &&
            (acc.health_status === "ok" || acc.health_status === "auth_required")
          ) {
            return false;
          }
        }
        if (accountSearch.trim()) {
          return matchesPlatformOrAccountSearch(accountSearch, {
            platform: acc.platform,
            accountName: acc.display_name,
            title: acc.notes,
            id: acc.id,
          });
        }
        return true;
      }),
    [accountSearch, accounts, groupFilter, healthFilter, platformFilter],
  );

  const groupedByPlatform = useMemo(() => {
    const map = new Map<string, Account[]>();
    for (const acc of filteredAccounts) {
      const list = map.get(acc.platform);
      if (list) list.push(acc);
      else map.set(acc.platform, [acc]);
    }
    const ordered: Array<{ platform: string; items: Account[] }> = [];
    for (const key of Object.keys(PLATFORM_LABELS)) {
      const items = map.get(key);
      if (items && items.length > 0) {
        ordered.push({ platform: key, items });
        map.delete(key);
      }
    }
    for (const [platform, items] of map.entries()) {
      if (items.length > 0) {
        ordered.push({ platform, items });
      }
    }
    return ordered;
  }, [filteredAccounts]);

  const startLogin = async (accountId: string, name: string, account: Account | null) => {
    setBusyAccountId(accountId);
    try {
      const sess = await sauApi.startAccountLogin(accountId);
      applySession(sess);
      if (sess.status === "failed") {
        setFeedbackTone("error");
        setFeedbackAccount(account);
        setFeedback(`${name} 扫码登录失败：${sess.message}`);
      } else {
        const caution = getLoginSessionCaution(sess);
        setFeedbackTone("info");
        setFeedbackAccount(null);
        setFeedback(
          caution
            ? `${name}：${getLoginSessionHeadline(sess)}（${caution}）`
            : `${name}：${getLoginSessionHeadline(sess)}`,
        );
      }
    } catch (err) {
      setFeedbackTone("error");
      setFeedback(`${name} 启动扫码登录失败：${err instanceof Error ? err.message : String(err)}`);
      setFeedbackAccount(account);
    } finally {
      setBusyAccountId((curr) => (curr === accountId ? null : curr));
    }
  };

  const autoCheckLine = describeAutoCheck(accounts);

  const handleBatchCheck = async () => {
    if (filteredAccounts.length === 0 || batchChecking) return;
    const ids = filteredAccounts.map((acc) => acc.id);
    setBatchChecking(true);
    setAccountsCheckProgress({ done: 0, total: ids.length });
    try {
      const { items } = await sauApi.checkAccounts(ids);
      const summary = summarizeAccountChecks(items);
      setFeedbackTone(summary.allOk ? "success" : "info");
      setFeedbackAccount(null);
      setFeedback(summary.text);
      onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(null);
      setFeedback(`批量检测没有完成：${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setBatchChecking(false);
      setAccountsCheckProgress(null);
    }
  };

  const handleSaveAccountGroups = async () => {
    if (!editingAccount) return;
    try {
      await sauApi.setAccountGroups(editingAccount.id, Array.from(new Set(selectedGroupIds)));
      setFeedbackTone("success");
      setFeedbackAccount(null);
      setFeedback(`已更新「${editingAccount.display_name}」的所属分组`);
      setEditingAccount(null);
      onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(null);
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCreateGroup = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!groupName.trim()) return;
    try {
      await sauApi.createGroup({
        name: groupName.trim(),
        default_tags: groupTags
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        default_ai_declaration: false,
        excluded_platforms: excludedPlatforms.filter((p) => loggedInSelectablePlatforms.includes(p)),
        account_ids: Array.from(new Set(newGroupAccountIds)),
      });
      setGroupName("");
      setGroupTags("");
      setNewGroupAccountIds([]);
      setExcludedPlatforms([]);
      setShowAddGroup(false);
      setFeedbackTone("success");
      setFeedbackAccount(null);
      setFeedback("已创建发布分组");
      onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(null);
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSaveGroupMembers = async () => {
    if (!managingGroup) return;
    try {
      await sauApi.setGroupMembers(managingGroup.id, Array.from(new Set(selectedMemberIds)));
      setFeedbackTone("success");
      setFeedbackAccount(null);
      setFeedback(`已更新分组「${managingGroup.name}」的账号`);
      setManagingGroup(null);
      onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(null);
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmDeleteGroup = async () => {
    if (!deletingGroup) return;
    try {
      await sauApi.deleteGroup(deletingGroup.id);
      pendingManageGroupRef.current = null;
      setFeedbackTone("info");
      setFeedbackAccount(null);
      setFeedback(`已删除分组「${deletingGroup.name}」，所有账号均已保留`);
      setDeletingGroup(null);
      onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(null);
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-3.5 pb-12">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-semibold tracking-tight">账号与分组</h1>
          <TabsBar
            layoutId="accounts-groups-tab"
            value={tab}
            onChange={(v) => {
              setTab(v as WorkspaceTab);
              setOpenMenuId(null);
            }}
            options={[
              { value: "accounts", label: "我的账号", count: accounts.length },
              { value: "groups", label: "发布分组", count: groups.length },
            ]}
          />
          <span className="hidden text-xs text-muted-foreground xl:inline">
            {tab === "accounts"
              ? "一个账号可加入多个发布分组"
              : "点击成员右侧按钮可打开创作后台，增删成员与删除分组均在「管理账号」内操作"}
          </span>
        </div>
        {tab === "accounts" ? (
          <div className="flex items-center gap-2">
            <LoginImport
              onRefresh={onRefresh}
              onLogin={(accountId, name) =>
                void startLogin(accountId, name, accounts.find((a) => a.id === accountId) ?? null)
              }
            />
            <Button size="sm" onClick={() => setShowAddAccount(true)}>
              <Plus className="h-3.5 w-3.5" />
              添加账号
            </Button>
          </div>
        ) : (
          <Button size="sm" onClick={() => setShowAddGroup(true)}>
            <Plus className="h-3.5 w-3.5" />
            新建分组
          </Button>
        )}
      </div>

      <AnimatePresence initial={false}>
        {feedback && (
          <motion.div
            key="accounts-feedback"
            initial={{ opacity: 0, y: -4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4, transition: MOTION_TRANSITIONS.exit }}
            transition={MOTION_TRANSITIONS.disclosure}
            role={feedbackTone === "error" ? "alert" : "status"}
            className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border px-4 py-2.5 text-xs ${
              feedbackTone === "error"
                ? "border-rose-300 bg-rose-50 text-rose-800 dark:border-rose-900 dark:bg-rose-950/50 dark:text-rose-200"
                : feedbackTone === "success"
                  ? "border-emerald-300/80 bg-emerald-50/70 text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-200"
                  : "border-border bg-card text-foreground"
            }`}
          >
            <div className="flex min-w-0 flex-1 items-start gap-2">
              {feedbackTone === "error" && (
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600 dark:text-rose-400" />
              )}
              <span className="min-w-0 break-words leading-relaxed">{feedback}</span>
            </div>
            <div className="flex items-center gap-2">
              {feedbackAccount && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-7 px-2.5 text-[11px]"
                  onClick={() => void openAccountLogs(feedbackAccount)}
                >
                  <FileText className="h-3 w-3" />
                  查看失败详情
                </Button>
              )}
              <button
                type="button"
                onClick={() => {
                  setFeedback(null);
                  setFeedbackAccount(null);
                  setFeedbackTone("info");
                }}
                className="rounded p-0.5 text-muted-foreground hover:text-foreground"
                title="关闭提示"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

        {tab === "accounts" ? (
          <motion.div
            key="tab-accounts"
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={MOTION_TRANSITIONS.page}
          >
            {accounts.length === 0 ? (
              <Card className="border-dashed py-14 text-center">
                <Users className="mx-auto mb-2.5 h-7 w-7 text-muted-foreground/70" />
                <p className="text-sm font-medium">还没有添加创作者账号</p>
                <p className="mt-1 text-xs text-muted-foreground">
                  每个账号都会获得独立的本地登录空间，安全隔离不串号。
                </p>
                <Button size="sm" className="mt-4" onClick={() => setShowAddAccount(true)}>
                  <Plus className="h-3.5 w-3.5" />
                  添加第一个账号
                </Button>
              </Card>
            ) : (
              (() => {
                const renderFilterBar = () => {
                  const statusTabs: Array<{
                    key: "all" | "ok" | "auth_required" | "unknown";
                    label: string;
                    count: number;
                    dotClass?: string;
                  }> = [
                    { key: "all", label: "全部", count: healthCounts.all },
                    { key: "ok", label: "已登录", count: healthCounts.ok, dotClass: "bg-emerald-500" },
                    {
                      key: "auth_required",
                      label: "需重登",
                      count: healthCounts.auth_required,
                      dotClass: "bg-amber-500",
                    },
                    { key: "unknown", label: "待登录", count: healthCounts.unknown, dotClass: "bg-zinc-400" },
                  ];
                  return (
                    <div className="mb-3 flex flex-wrap items-center gap-2 rounded-xl border border-border/80 bg-card/85 p-2 shadow-2xs">
                      <div className="relative min-w-[180px] flex-1">
                        <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                        <Input
                          value={accountSearch}
                          onChange={(e) => setAccountSearch(e.target.value)}
                          placeholder="搜索账号名、平台（如 视频号 / B站）、备注或编号"
                          className="h-8 pl-8 pr-7 text-xs"
                        />
                        {accountSearch && (
                          <button
                            type="button"
                            onClick={() => setAccountSearch("")}
                            aria-label="清空搜索"
                            className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-muted-foreground transition-colors hover:text-foreground"
                          >
                            <X className="h-3 w-3" />
                          </button>
                        )}
                      </div>

                      <div
                        className="inline-flex items-center gap-0.5 rounded-lg border border-border bg-muted/50 p-0.5"
                        role="group"
                        aria-label="按登录状态快速筛选"
                      >
                        {statusTabs
                          .filter(
                            (item) =>
                              item.key === "all" ||
                              item.key === "ok" ||
                              item.count > 0 ||
                              healthFilter === item.key,
                          )
                          .map((item) => {
                            const active = healthFilter === item.key;
                            const warnHighlight =
                              item.key === "auth_required" && item.count > 0 && !active;
                            return (
                              <button
                                key={item.key}
                                type="button"
                                aria-pressed={active}
                                onClick={() => setHealthFilter(item.key)}
                                className={cn(
                                  "relative inline-flex h-7 items-center gap-1 rounded-md px-2 text-[11px] font-medium transition-colors active:scale-[0.97]",
                                  active
                                    ? "text-foreground"
                                    : warnHighlight
                                      ? "text-amber-700 hover:text-amber-800 dark:text-amber-300 dark:hover:text-amber-200"
                                      : "text-muted-foreground hover:text-foreground",
                                )}
                              >
                                {active && (
                                  <motion.span
                                    layoutId="accounts-health-filter"
                                    transition={MOTION_SPRINGS.indicator}
                                    className="absolute inset-0 rounded-md border border-border/60 bg-background shadow-2xs"
                                  />
                                )}
                                <span className="relative z-10 inline-flex items-center gap-1">
                                  {item.dotClass && (
                                    <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", item.dotClass)} />
                                  )}
                                  <span>{item.label}</span>
                                  <span
                                    className={cn(
                                      "tabular-nums text-[10px]",
                                      active
                                        ? "text-muted-foreground"
                                        : warnHighlight
                                          ? "font-semibold text-amber-700 dark:text-amber-300"
                                          : "text-muted-foreground/80",
                                    )}
                                  >
                                    {item.count}
                                  </span>
                                </span>
                              </button>
                            );
                          })}
                      </div>

                      <Select
                        aria-label="按平台筛选"
                        size="sm"
                        value={platformFilter}
                        onChange={setPlatformFilter}
                        className="min-w-[104px]"
                        options={[
                          { value: "all", label: "全部平台" },
                          ...availablePlatforms.map((p) => ({
                            value: p,
                            label: PLATFORM_LABELS[p] ?? p,
                          })),
                        ]}
                      />

                      {groups.length > 0 && (
                        <Select
                          aria-label="按分组筛选"
                          size="sm"
                          value={groupFilter}
                          onChange={setGroupFilter}
                          className="min-w-[104px]"
                          options={[
                            { value: "all", label: "全部分组" },
                            { value: "__ungrouped__", label: "未分组" },
                            ...groups.map((g) => ({
                              value: g.id,
                              label: g.name,
                            })),
                          ]}
                        />
                      )}

                      <div className="ml-auto flex flex-wrap items-center gap-1.5">
                        <Button
                          variant="outline"
                          size="sm"
                          className="h-8 gap-1.5 px-2.5 text-xs"
                          disabled={batchChecking || filteredAccounts.length === 0}
                          onClick={() => void handleBatchCheck()}
                        >
                          {batchChecking ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <ShieldCheck className="h-3.5 w-3.5" />
                          )}
                          {batchChecking
                            ? `检测中 ${checkProgress?.done ?? 0}/${checkProgress?.total ?? filteredAccounts.length}`
                            : `批量检测 (${filteredAccounts.length})`}
                        </Button>

                        {availablePlatforms.length > 1 && (
                          <button
                            type="button"
                            onClick={toggleGroupByPlatform}
                            aria-pressed={groupByPlatform}
                            title="按平台分组显示"
                            className={cn(
                              "inline-flex h-8 items-center gap-1 rounded-md border px-2.5 text-xs font-medium transition-colors",
                              groupByPlatform
                                ? "border-foreground/25 bg-secondary text-foreground shadow-2xs"
                                : "border-border bg-background text-muted-foreground hover:bg-accent hover:text-foreground",
                            )}
                          >
                            <Layers className="h-3.5 w-3.5" />
                            <span>按平台</span>
                          </button>
                        )}

                        <div
                          className="inline-flex h-8 items-center gap-0.5 rounded-lg border border-border bg-muted/60 p-0.5"
                          role="group"
                          aria-label="账号视图切换"
                        >
                          <button
                            type="button"
                            onClick={() => changeLayoutMode("card")}
                            title="卡片视图"
                            aria-pressed={layoutMode === "card"}
                            className={cn(
                              "inline-flex h-full items-center gap-1 rounded-md px-2 text-[11px] font-medium transition-colors",
                              layoutMode === "card"
                                ? "border border-border/60 bg-background text-foreground shadow-2xs"
                                : "text-muted-foreground hover:text-foreground",
                            )}
                          >
                            <LayoutGrid className="h-3.5 w-3.5" />
                            <span>卡片</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => changeLayoutMode("list")}
                            title="列表视图"
                            aria-pressed={layoutMode === "list"}
                            className={cn(
                              "inline-flex h-full items-center gap-1 rounded-md px-2 text-[11px] font-medium transition-colors",
                              layoutMode === "list"
                                ? "border border-border/60 bg-background text-foreground shadow-2xs"
                                : "text-muted-foreground hover:text-foreground",
                            )}
                          >
                            <List className="h-3.5 w-3.5" />
                            <span>列表</span>
                          </button>
                        </div>
                      </div>
                      <div className="flex w-full items-center gap-1.5 px-1 pb-0.5 text-[11px] text-muted-foreground">
                        <ShieldCheck className="h-3 w-3 shrink-0 text-emerald-600" />
                        <span>{autoCheckLine}</span>
                      </div>
                    </div>
                  );
                };

                const renderActionMenu = (acc: Account) => {
                  const isOpen = openMenuId === acc.id;
                  const isChecking = busyAccountId === acc.id && acc.health_status === "ok";
                  return (
                    <div className="relative" data-account-menu>
                      <Button
                        variant="outline"
                        size="icon"
                        className="h-7 w-7"
                        title={isChecking ? "正在检查登录状态..." : "更多操作"}
                        aria-label={`更多操作 ${acc.display_name}`}
                        aria-expanded={isOpen}
                        onClick={() => setOpenMenuId(isOpen ? null : acc.id)}
                      >
                        {isChecking ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />
                        ) : (
                          <MoreHorizontal className="h-3.5 w-3.5 text-muted-foreground" />
                        )}
                      </Button>
                      <AnimatePresence>
                        {isOpen && (
                          <motion.div
                            initial={{ opacity: 0, y: 4, scale: 0.97 }}
                            animate={{ opacity: 1, y: 0, scale: 1 }}
                            exit={{ opacity: 0, y: 2, scale: 0.97 }}
                            transition={{ duration: 0.12 }}
                            className="absolute right-0 z-30 mt-1.5 w-40 rounded-xl border border-border bg-card p-1 shadow-lg"
                          >
                            {(acc.platform === "youtube" || acc.platform === "threads") && (
                              <button
                                type="button"
                                onClick={() => {
                                  if (acc.platform === "youtube") {
                                    void openYouTubeCredModal(acc);
                                  } else {
                                    void openThreadsCredModal(acc);
                                  }
                                }}
                                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-foreground transition-colors hover:bg-muted"
                              >
                                <KeyRound className="h-3.5 w-3.5 text-muted-foreground" />
                                <span>API 授权</span>
                              </button>
                            )}
                            <button
                              type="button"
                              disabled={openingBrowserId === acc.id || isActiveLoginStatus(effectiveSessions[acc.id]?.status)}
                              onClick={() => {
                                setOpenMenuId(null);
                                void handleOpenBrowser(acc);
                              }}
                              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-foreground transition-colors hover:bg-muted disabled:opacity-50"
                            >
                              <ExternalLink className="h-3.5 w-3.5 text-muted-foreground" />
                              <span>打开创作后台</span>
                            </button>
                            <button
                              type="button"
                              disabled={busyAccountId === acc.id}
                              onClick={async () => {
                                setOpenMenuId(null);
                                setBusyAccountId(acc.id);
                                try {
                                  const res = await sauApi.checkAccount(acc.id, true);
                                  setFeedbackTone(res.ok ? "success" : "error");
                                  setFeedback(`${acc.display_name} 登录状态：${res.message}`);
                                  setFeedbackAccount(res.ok ? null : acc);
                                  onRefresh();
                                } catch (err) {
                                  setFeedbackTone("error");
                                  setFeedback(
                                    `${acc.display_name} 登录状态检测失败：${err instanceof Error ? err.message : String(err)}`,
                                  );
                                  setFeedbackAccount(acc);
                                } finally {
                                  setBusyAccountId((curr) => (curr === acc.id ? null : curr));
                                }
                              }}
                              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-foreground transition-colors hover:bg-muted disabled:opacity-50"
                            >
                              <ShieldCheck className="h-3.5 w-3.5 text-muted-foreground" />
                              <span>检查登录状态</span>
                            </button>
                            <button
                              type="button"
                              onClick={() => {
                                setOpenMenuId(null);
                                openEditAccountInfo(acc);
                              }}
                              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-foreground transition-colors hover:bg-muted"
                            >
                              <Edit3 className="h-3.5 w-3.5 text-muted-foreground" />
                              <span>编辑信息</span>
                            </button>
                            <button
                              type="button"
                              onClick={async () => {
                                setOpenMenuId(null);
                                try {
                                  const res = await sauApi.clearAccountSession(acc.id);
                                  setFeedbackTone("info");
                                  setFeedbackAccount(null);
                                  setFeedback(res.message);
                                  onRefresh();
                                } catch (err) {
                                  setFeedbackTone("error");
                                  setFeedbackAccount(acc);
                                  setFeedback(err instanceof Error ? err.message : String(err));
                                }
                              }}
                              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-amber-700 transition-colors hover:bg-amber-50 dark:text-amber-300 dark:hover:bg-amber-950/40"
                            >
                              <LogOut className="h-3.5 w-3.5" />
                              <span>清除本机登录态</span>
                            </button>
                            <div className="my-1 border-t border-border/70" />
                            <button
                              type="button"
                              onClick={() => {
                                setOpenMenuId(null);
                                setDeletingAccount(acc);
                              }}
                              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs text-rose-600 transition-colors hover:bg-rose-50 dark:text-rose-400 dark:hover:bg-rose-950/40"
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                              <span>删除账号</span>
                            </button>
                          </motion.div>
                        )}
                      </AnimatePresence>
                    </div>
                  );
                };

                const renderOpenBrowserButton = (acc: Account) => (
                  <OpenBackendButton
                    loading={openingBrowserId === acc.id}
                    tooltip="打开创作后台"
                    ariaLabel={`打开 ${acc.display_name} 创作后台`}
                    onClick={() => void handleOpenBrowser(acc)}
                  />
                );

                const renderPrimaryButton = (acc: Account) => {
                  if (acc.platform === "x") {
                    return (
                      <Button
                        variant={acc.health_status === "ok" ? "outline" : "default"}
                        size="sm"
                        className="h-7 gap-1 px-2 text-[11px]"
                        title="OAuth 2.0 授权"
                        onClick={() => void openXCredModal(acc)}
                      >
                        <KeyRound className="h-3 w-3" />
                        OAuth 授权
                      </Button>
                    );
                  }
                  if (acc.health_status === "ok") {
                    return null;
                  }
                  const activeSess = effectiveSessions[acc.id];
                  if (activeSess && isActiveLoginStatus(activeSess.status)) {
                    const isCompleting = completingAccountId === acc.id;
                    return (
                      <div className="flex flex-wrap items-center gap-1">
                        {activeSess.login_mode === "clean_native" && activeSess.can_complete && (
                          <Button
                            size="sm"
                            className="h-7 gap-1 px-2 text-[11px]"
                            disabled={isCompleting}
                            onClick={async () => {
                              setCompletingAccountId(acc.id);
                              try {
                                const next = await sauApi.completeAccountLogin(
                                  acc.id,
                                  activeSess.session_id,
                                );
                                applySession(next);
                              } catch (err) {
                                setFeedbackTone("error");
                                setFeedbackAccount(acc);
                                setFeedback(err instanceof Error ? err.message : String(err));
                              } finally {
                                setCompletingAccountId((curr) => (curr === acc.id ? null : curr));
                              }
                            }}
                          >
                            {isCompleting ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : (
                              <Check className="h-3 w-3" />
                            )}
                            我已登录
                          </Button>
                        )}
                        {activeSess.can_focus && (
                          <Button
                            variant="outline"
                            size="sm"
                            className="h-7 gap-1 px-2 text-[11px]"
                            disabled={activeSess.status === "closing" || activeSess.status === "cancelling"}
                            onClick={async () => {
                              try {
                                const res = await sauApi.focusAccountLogin(acc.id);
                                if (!res.focused && res.message) {
                                  setFeedbackTone("info");
                                  setFeedbackAccount(null);
                                  setFeedback(res.message);
                                }
                              } catch (err) {
                                setFeedbackTone("error");
                                setFeedbackAccount(acc);
                                setFeedback(err instanceof Error ? err.message : String(err));
                              }
                            }}
                            title={getLoginSessionHeadline(activeSess)}
                          >
                            <Loader2 className="h-3 w-3 animate-spin text-emerald-600" />
                            <ExternalLink className="h-3 w-3" />
                            {activeSess.status === "closing"
                              ? "关闭中..."
                              : activeSess.status === "cancelling"
                                ? "取消中..."
                                : activeSess.status === "verifying"
                                  ? "保存中..."
                                  : "唤起窗口"}
                          </Button>
                        )}
                        {activeSess.platform === "bilibili" && activeSess.login_mode === "in_app_qr" && (
                          <Button
                            variant="outline"
                            size="sm"
                            className="h-7 gap-1 px-2 text-[11px]"
                            disabled={
                              switchingFallbackAccountId === acc.id ||
                              activeSess.status === "verifying" ||
                              activeSess.status === "cancelling"
                            }
                            onClick={async () => {
                              setSwitchingFallbackAccountId(acc.id);
                              try {
                                const cancelled = await sauApi.cancelAccountLogin(
                                  acc.id,
                                  activeSess.session_id,
                                );
                                applySession(cancelled);
                                if (isActiveLoginStatus(cancelled.status)) {
                                  setFeedbackTone("error");
                                  setFeedbackAccount(acc);
                                  setFeedback("当前扫码会话仍在退出中，请稍候再试");
                                  return;
                                }
                                const next = await sauApi.startAccountLogin(
                                  acc.id,
                                  undefined,
                                  "terminal_fallback",
                                );
                                applySession(next);
                                setFeedbackTone(next.status === "failed" ? "error" : "info");
                                setFeedbackAccount(next.status === "failed" ? acc : null);
                                setFeedback(
                                  next.status === "failed"
                                    ? `${acc.display_name} 启动备用终端登录失败：${next.message}`
                                    : `${acc.display_name}：已切换到备用终端登录`,
                                );
                              } catch (err) {
                                setFeedbackTone("error");
                                setFeedbackAccount(acc);
                                setFeedback(err instanceof Error ? err.message : String(err));
                              } finally {
                                setSwitchingFallbackAccountId((curr) => (curr === acc.id ? null : curr));
                              }
                            }}
                          >
                            {switchingFallbackAccountId === acc.id && (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            )}
                            {switchingFallbackAccountId === acc.id ? "切换中..." : "备用终端登录"}
                          </Button>
                        )}
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={activeSess.status === "cancelling"}
                          className="h-7 px-2 text-[11px] text-rose-600 hover:bg-rose-50 hover:text-rose-700 dark:text-rose-400 dark:hover:bg-rose-950/40"
                          onClick={async () => {
                            try {
                              const next = await sauApi.cancelAccountLogin(
                                acc.id,
                                activeSess.session_id,
                              );
                              applySession(next);
                              setFeedbackTone("info");
                              setFeedbackAccount(null);
                              setFeedback(
                                next.status === "cancelling"
                                  ? `正在取消「${acc.display_name}」的扫码登录...`
                                  : `已取消「${acc.display_name}」的扫码登录`,
                              );
                            } catch (err) {
                              setFeedbackTone("error");
                              setFeedbackAccount(acc);
                              setFeedback(err instanceof Error ? err.message : String(err));
                            }
                          }}
                        >
                          {activeSess.status === "cancelling" ? "取消中..." : "取消"}
                        </Button>
                      </div>
                    );
                  }
                  if (usesYouTubeApi(acc)) {
                    return (
                      <Button
                        size="sm"
                        className="h-7 gap-1 px-2 text-[11px]"
                        title={YOUTUBE_REAUTH_REASON}
                        onClick={() => void openYouTubeCredModal(acc)}
                      >
                        <KeyRound className="h-3 w-3" />
                        重新授权
                      </Button>
                    );
                  }
                  const isBusy = busyAccountId === acc.id;
                  return (
                    <Button
                      size="sm"
                      className="h-7 gap-1 px-2 text-[11px]"
                      disabled={isBusy}
                      onClick={() => void startLogin(acc.id, acc.display_name, acc)}
                    >
                      {isBusy ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <QrCode className="h-3 w-3" />
                      )}
                      {isBusy ? "启动中..." : "扫码登录"}
                    </Button>
                  );
                };

                const renderActiveLoginBanner = (sess: LoginSessionInfo, compact = false) => {
                  const detail = getLoginSessionDetail(sess);
                  const caution = getLoginSessionCaution(sess);
                  return (
                  <div
                    className={`flex items-start gap-3 rounded-lg border border-emerald-200/80 bg-emerald-50/60 p-2.5 text-xs text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/35 dark:text-emerald-100 ${compact ? "mt-2.5" : ""}`}
                  >
                    {sess.qr_data_url ? (
                      <img
                        src={sess.qr_data_url}
                        alt="登录二维码"
                        className={`${compact ? "h-20 w-20" : "h-28 w-28"} shrink-0 rounded-lg border border-border bg-white p-1.5 object-contain`}
                      />
                    ) : (
                      <Loader2 className="mt-0.5 h-4 w-4 shrink-0 animate-spin text-emerald-600" />
                    )}
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="space-y-0.5">
                        <div className="flex flex-wrap items-center gap-1.5 font-semibold">
                          <span>{getLoginSessionHeadline(sess)}</span>
                          {sess.login_mode === "clean_native" && (
                            <span className="rounded bg-emerald-200/70 px-1.5 py-0 text-[10px] font-medium text-emerald-900 dark:bg-emerald-900/70 dark:text-emerald-200">
                              防风控模式
                            </span>
                          )}
                        </div>
                        <p className="text-[11px] leading-relaxed text-emerald-900/85 dark:text-emerald-100/85">
                          {getLoginSessionGuidance(sess)}
                        </p>
                        {detail && (
                          <p className="text-[11px] font-medium leading-relaxed text-emerald-950 dark:text-emerald-50">
                            {detail}
                          </p>
                        )}
                      </div>
                      {caution && (
                        <div className="flex items-start gap-1.5 rounded-md border border-amber-300/90 bg-amber-50 px-2 py-1 text-[11px] font-semibold leading-snug text-amber-950 dark:border-amber-700/70 dark:bg-amber-950/50 dark:text-amber-200">
                          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
                          <span>{caution}</span>
                        </div>
                      )}
                      {sess.qr_data_url && (
                        <p className="text-[11px] leading-relaxed opacity-80">
                          {sess.login_mode === "in_app_qr"
                            ? "二维码过期会自动刷新；如遇风控或需短信/密码登录，可点「备用终端登录」。"
                            : "二维码失效或需验证码时，请点「唤起窗口」。"}
                        </p>
                      )}
                    </div>
                  </div>
                  );
                };

                if (filteredAccounts.length === 0) {
                  return (
                    <div>
                      {renderFilterBar()}
                      <Card className="border-dashed py-12 text-center text-xs text-muted-foreground">
                        没有符合筛选条件的账号。
                        <button
                          type="button"
                          onClick={() => {
                            setAccountSearch("");
                            setPlatformFilter("all");
                            setGroupFilter("all");
                            setHealthFilter("all");
                          }}
                          className="ml-2 font-medium text-foreground underline underline-offset-2"
                        >
                          重置筛选
                        </button>
                      </Card>
                    </div>
                  );
                }

                const renderPlatformHeader = (platform: string, count: number) => (
                  <div className="mb-2 flex items-center gap-2">
                    <PlatformIcon platform={platform} size="xs" />
                    <span className="text-xs font-semibold text-foreground">
                      {PLATFORM_LABELS[platform] ?? platform}
                    </span>
                    <span className="rounded-full bg-muted px-1.5 py-0 text-[10px] font-medium tabular-nums text-muted-foreground">
                      {count}
                    </span>
                    <div className="h-px flex-1 bg-border/60" />
                  </div>
                );

                const renderRiskBadge = (platform: string) => {
                  if (!isPlatformSelectable(platform, policies)) {
                    return (
                      <Badge
                        variant="warning"
                        className="shrink-0 px-1.5 py-0 text-[10px]"
                        title={getPlatformDisabledReason(platform, policies)}
                      >
                        暂不支持投稿
                      </Badge>
                    );
                  }
                  return null;
                };

                const renderAccountTable = (items: Account[]) => (
                  <div className="rounded-xl border border-border bg-card shadow-2xs">
                    <div className="hidden items-center gap-3 rounded-t-xl border-b border-border/80 bg-muted/35 px-3.5 py-2 text-[11px] font-medium text-muted-foreground md:grid md:grid-cols-[minmax(220px,2.4fr)_120px_minmax(150px,1.4fr)_minmax(196px,auto)]">
                      <span>账号</span>
                      <span>平台</span>
                      <span>所属分组</span>
                      <span className="text-right">操作</span>
                    </div>
                    <div className="divide-y divide-border/60">
                      {items.map((acc) => {
                        const joinedGroups = acc.groups ?? [];
                        const activeSess = effectiveSessions[acc.id];
                        const isLoggingIn = Boolean(activeSess && isActiveLoginStatus(activeSess.status));
                        const trimmedNick = acc.platform_nickname?.trim();
                        const secondaryText =
                          trimmedNick && trimmedNick !== acc.display_name.trim()
                            ? trimmedNick
                            : acc.notes?.trim() || "";
                        return (
                          <div
                            key={acc.id}
                            className={cn(
                              "group relative px-3.5 py-2 transition-colors hover:bg-muted/25",
                              openMenuId === acc.id && "z-30",
                            )}
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2.5 md:grid md:grid-cols-[minmax(220px,2.4fr)_120px_minmax(150px,1.4fr)_minmax(196px,auto)] md:gap-3">
                              <div className="flex min-w-0 flex-1 items-center gap-2.5">
                                <AccountAvatar
                                  account={acc}
                                  size="sm"
                                  showPlatformBadge={false}
                                  showStatusDot
                                />
                                <div className="min-w-0 flex-1">
                                  <div className="flex min-w-0 items-center gap-1.5">
                                    <span
                                      className="truncate text-[13px] font-semibold text-foreground"
                                      title={acc.display_name}
                                    >
                                      {acc.display_name}
                                    </span>
                                    {(acc.duplicate_uid_account_names?.length ?? 0) > 0 && (
                                      <Badge
                                        variant="warning"
                                        className="shrink-0 px-1.5 py-0 text-[10px]"
                                        title={`与 ${acc.duplicate_uid_account_names?.join("、")} 共享相同平台 UID`}
                                      >
                                        疑似重复登录
                                      </Badge>
                                    )}
                                    {secondaryText && (
                                      <span
                                        className="hidden truncate text-[11px] text-muted-foreground lg:inline"
                                        title={secondaryText}
                                      >
                                        {secondaryText}
                                      </span>
                                    )}
                                  </div>
                                  <div className="mt-0.5 flex items-center gap-1 text-[11px] text-muted-foreground md:hidden">
                                    <PlatformIcon platform={acc.platform} size="xs" />
                                    <span>{PLATFORM_LABELS[acc.platform] ?? acc.platform}</span>
                                    {renderRiskBadge(acc.platform)}
                                  </div>
                                </div>
                              </div>

                              <div className="hidden min-w-0 items-center gap-1.5 text-xs text-muted-foreground md:flex">
                                <PlatformIcon platform={acc.platform} size="xs" />
                                <span className="truncate">{PLATFORM_LABELS[acc.platform] ?? acc.platform}</span>
                                {renderRiskBadge(acc.platform)}
                              </div>

                              <div className="hidden min-w-0 items-center gap-1 md:flex">
                                {joinedGroups.slice(0, 2).map((g) => (
                                  <button
                                    key={g.id}
                                    type="button"
                                    onClick={() => openEditAccountGroups(acc)}
                                    title={`调整分组（${joinedGroups.map((x) => x.name).join("、")}）`}
                                    className="inline-flex max-w-[96px] items-center gap-1 rounded-full border border-border bg-secondary px-2 py-0.5 text-[11px] text-secondary-foreground transition-colors hover:border-foreground/25"
                                  >
                                    <span
                                      className="h-1.5 w-1.5 shrink-0 rounded-full"
                                      style={{ backgroundColor: getGroupColor(g.id) }}
                                    />
                                    <span className="truncate">{g.name}</span>
                                  </button>
                                ))}
                                {joinedGroups.length > 2 && (
                                  <button
                                    type="button"
                                    onClick={() => openEditAccountGroups(acc)}
                                    title={joinedGroups.map((x) => x.name).join("、")}
                                    className="shrink-0 rounded-full border border-border bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground hover:text-foreground"
                                  >
                                    +{joinedGroups.length - 2}
                                  </button>
                                )}
                                <button
                                  type="button"
                                  onClick={() => openEditAccountGroups(acc)}
                                  title="调整所属分组"
                                  className="shrink-0 rounded-md px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                                >
                                  {joinedGroups.length === 0 ? "+ 分组" : "编辑"}
                                </button>
                              </div>

                              <div className="flex shrink-0 items-center justify-end gap-1.5">
                                {acc.health_status !== "ok" && (
                                  <StatusPill status={acc.health_status} />
                                )}
                                {!isLoggingIn && renderOpenBrowserButton(acc)}
                                {renderPrimaryButton(acc)}
                                {renderActionMenu(acc)}
                              </div>
                            </div>
                            {isLoggingIn && activeSess ? renderActiveLoginBanner(activeSess, true) : null}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );

                const renderAccountGrid = (items: Account[]) => (
                  <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                    {items.map((acc) => {
                      const joinedGroups = acc.groups ?? [];
                      const activeSess = effectiveSessions[acc.id];
                      const isLoggingIn = Boolean(activeSess && isActiveLoginStatus(activeSess.status));
                      const trimmedNick = acc.platform_nickname?.trim();
                      const metaText =
                        trimmedNick && trimmedNick !== acc.display_name.trim()
                          ? trimmedNick
                          : acc.notes?.trim() || "";
                      const allGroupNames = joinedGroups.map((g) => g.name).join("、");
                      return (
                        <div
                          key={acc.id}
                          className={cn(
                            "relative",
                            openMenuId === acc.id && "z-30",
                            isLoggingIn && "sm:col-span-2",
                          )}
                        >
                          <Card className="group h-full overflow-visible transition-colors hover:border-foreground/25">
                            <CardContent className="flex h-full flex-col justify-between gap-2.5 p-3">
                              <div className="flex items-start justify-between gap-2">
                                <div className="flex min-w-0 flex-1 items-center gap-2.5">
                                  <AccountAvatar
                                    account={acc}
                                    size="md"
                                    showPlatformBadge={false}
                                    showStatusDot
                                  />
                                  <div className="min-w-0 flex-1">
                                    <div className="flex items-center gap-1">
                                      <span
                                        className="truncate text-[13.5px] font-semibold leading-tight text-foreground"
                                        title={acc.display_name}
                                      >
                                        {acc.display_name}
                                      </span>
                                      {(acc.duplicate_uid_account_names?.length ?? 0) > 0 && (
                                        <Badge
                                          variant="warning"
                                          className="shrink-0 px-1 py-0 text-[10px]"
                                          title={`与 ${acc.duplicate_uid_account_names?.join("、")} 共享相同平台 UID`}
                                        >
                                          疑似重复登录
                                        </Badge>
                                      )}
                                    </div>
                                    <div className="mt-0.5 flex min-w-0 items-center gap-1 text-[11px] text-muted-foreground">
                                      <PlatformIcon platform={acc.platform} size="xs" />
                                      <span className="shrink-0">
                                        {PLATFORM_LABELS[acc.platform] ?? acc.platform}
                                      </span>
                                      {renderRiskBadge(acc.platform)}
                                      {metaText && (
                                        <span className="truncate opacity-80" title={metaText}>
                                          · {metaText}
                                        </span>
                                      )}
                                    </div>
                                  </div>
                                </div>
                                {acc.health_status !== "ok" && (
                                  <StatusPill status={acc.health_status} />
                                )}
                              </div>

                              {isLoggingIn && activeSess ? renderActiveLoginBanner(activeSess, true) : null}

                              {acc.health_status !== "ok" && !isLoggingIn && usesYouTubeApi(acc) && (
                                <p className="text-[11px] text-muted-foreground">
                                  {YOUTUBE_REAUTH_REASON}
                                </p>
                              )}

                              <div className="flex items-center justify-between gap-1.5 border-t border-border/50 pt-2">
                                <div className="flex min-w-0 flex-1 items-center gap-1 overflow-hidden">
                                  {joinedGroups.length === 0 ? (
                                    <button
                                      type="button"
                                      onClick={() => openEditAccountGroups(acc)}
                                      className="truncate rounded-md px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                                    >
                                      + 分组
                                    </button>
                                  ) : (
                                    <>
                                      <button
                                        type="button"
                                        onClick={() => openEditAccountGroups(acc)}
                                        title={`调整分组（${allGroupNames}）`}
                                        className="inline-flex min-w-0 max-w-full items-center gap-1 rounded-full border border-border bg-secondary px-2 py-0.5 text-[11px] text-secondary-foreground transition-colors hover:border-foreground/25"
                                      >
                                        <span
                                          className="h-1.5 w-1.5 shrink-0 rounded-full"
                                          style={{ backgroundColor: getGroupColor(joinedGroups[0].id) }}
                                        />
                                        <span className="truncate">{joinedGroups[0].name}</span>
                                      </button>
                                      {joinedGroups.length > 1 ? (
                                        <button
                                          type="button"
                                          onClick={() => openEditAccountGroups(acc)}
                                          title={allGroupNames}
                                          className="shrink-0 rounded-full border border-border bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground transition-colors hover:text-foreground"
                                        >
                                          +{joinedGroups.length - 1}
                                        </button>
                                      ) : (
                                        <button
                                          type="button"
                                          onClick={() => openEditAccountGroups(acc)}
                                          title="调整所属分组"
                                          aria-label={`调整 ${acc.display_name} 所属分组`}
                                          className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-md text-[11px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                                        >
                                          +
                                        </button>
                                      )}
                                    </>
                                  )}
                                </div>

                                <div className="flex shrink-0 items-center gap-1">
                                  {!isLoggingIn && renderOpenBrowserButton(acc)}
                                  {renderPrimaryButton(acc)}
                                  {renderActionMenu(acc)}
                                </div>
                              </div>
                            </CardContent>
                          </Card>
                        </div>
                      );
                    })}
                  </div>
                );

                if (layoutMode === "list") {
                  return (
                    <div>
                      {renderFilterBar()}
                      <motion.div
                        key="layout-list"
                        initial={{ opacity: 0, y: 4 }}
                        animate={{ opacity: 1, y: 0 }}
                        transition={{ duration: 0.14 }}
                      >
                        {groupByPlatform ? (
                          <div className="space-y-4">
                            {groupedByPlatform.map(({ platform, items }) => (
                              <section key={platform}>
                                {renderPlatformHeader(platform, items.length)}
                                {renderAccountTable(items)}
                              </section>
                            ))}
                          </div>
                        ) : (
                          renderAccountTable(filteredAccounts)
                        )}
                      </motion.div>
                    </div>
                  );
                }

                return (
                  <div>
                    {renderFilterBar()}
                    <motion.div
                      key="layout-card"
                      initial={{ opacity: 0, y: 4 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{ duration: 0.14 }}
                    >
                      {groupByPlatform ? (
                        <div className="space-y-4">
                          {groupedByPlatform.map(({ platform, items }) => (
                            <section key={platform}>
                              {renderPlatformHeader(platform, items.length)}
                              {renderAccountGrid(items)}
                            </section>
                          ))}
                        </div>
                      ) : (
                        renderAccountGrid(filteredAccounts)
                      )}
                    </motion.div>
                  </div>
                );
              })()
            )}
          </motion.div>
        ) : (
          <motion.div
            key="tab-groups"
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={MOTION_TRANSITIONS.page}
          >
            {groups.length === 0 ? (
              <Card className="border-dashed py-14 text-center">
                <FolderKanban className="mx-auto mb-2.5 h-7 w-7 text-muted-foreground/70" />
                <p className="text-sm font-medium">还没有创建发布分组</p>
                <p className="mt-1 text-xs text-muted-foreground">
                  把常一起发稿的账号放进同一个分组，新建投稿时可一键勾选整组账号。
                </p>
                <Button size="sm" className="mt-4" onClick={() => setShowAddGroup(true)}>
                  <Plus className="h-3.5 w-3.5" />
                  新建第一个分组
                </Button>
              </Card>
            ) : (
              <div className="grid gap-4 xl:grid-cols-2">
                {groups.map((group) => {
                  const members = group.accounts ?? [];
                  const resolvedMembers = members.map((m) => {
                    const fullAcc = accountById.get(m.id);
                    return {
                      raw: m,
                      fullAcc,
                      resolved: {
                        id: m.id,
                        platform: m.platform,
                        display_name: fullAcc?.display_name || getAccountDisplayName(m),
                        health_status: fullAcc?.health_status ?? m.health_status,
                        platform_avatar_url: fullAcc?.platform_avatar_url ?? m.platform_avatar_url,
                      },
                    };
                  });
                  const okCount = resolvedMembers.filter(
                    (item) => item.resolved.health_status === "ok",
                  ).length;
                  const authRequiredCount = resolvedMembers.filter(
                    (item) => item.resolved.health_status === "auth_required",
                  ).length;
                  const visibleExcludedPlatforms = group.excluded_platforms.filter((p) =>
                    isPlatformSelectable(p, policies),
                  );
                  return (
                    <motion.div key={group.id} layout>
                      <Card className="h-full overflow-hidden hover:border-foreground/20">
                        <CardHeader className="flex-row flex-wrap items-start justify-between gap-3 space-y-0 border-b border-border/60 p-4 pb-3">
                          <div className="flex min-w-0 flex-1 items-start gap-3">
                            <div className="relative flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-border bg-surface-subtle text-foreground">
                              <FolderKanban className="h-4 w-4" />
                              <span
                                className="absolute -bottom-0.5 -right-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-card"
                                style={{ backgroundColor: getGroupColor(group.id) }}
                              />
                            </div>
                            <div className="min-w-0 flex-1">
                              <CardTitle className="flex flex-wrap items-center gap-2 text-[15px] font-semibold leading-tight">
                                <span className="truncate">{group.name}</span>
                                <Badge variant="secondary" className="shrink-0 font-medium tabular-nums">
                                  {members.length} 个账号
                                </Badge>
                                {members.length > 0 && (
                                  okCount === members.length ? (
                                    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700 ring-1 ring-emerald-200/80 dark:bg-emerald-950/40 dark:text-emerald-300 dark:ring-emerald-900/80">
                                      <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                                      全部已登录
                                    </span>
                                  ) : authRequiredCount > 0 ? (
                                    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800 ring-1 ring-amber-300/80 dark:bg-amber-950/50 dark:text-amber-300 dark:ring-amber-800/80">
                                      <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
                                      {authRequiredCount} 需重登
                                    </span>
                                  ) : (
                                    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-muted/70 px-2 py-0.5 text-[11px] font-medium tabular-nums text-muted-foreground">
                                      {okCount}/{members.length} 已登录
                                    </span>
                                  )
                                )}
                              </CardTitle>
                              {(group.default_tags.length > 0 || visibleExcludedPlatforms.length > 0) && (
                                <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                                  {group.default_tags.length > 0 && (
                                    <span className="inline-flex flex-wrap items-center gap-1">
                                      <Tag className="h-3 w-3 shrink-0" />
                                      {group.default_tags.map((tag) => (
                                        <span
                                          key={tag}
                                          className="rounded-md border border-border/80 bg-surface-subtle px-1.5 py-0.5 text-[10px] font-medium text-foreground/85"
                                        >
                                          #{tag}
                                        </span>
                                      ))}
                                    </span>
                                  )}
                                  {visibleExcludedPlatforms.length > 0 && (
                                    <span className="inline-flex items-center gap-1 rounded-md bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-800 ring-1 ring-amber-200/80 dark:bg-amber-950/45 dark:text-amber-300 dark:ring-amber-900/70">
                                      <AlertTriangle className="h-3 w-3 shrink-0" />
                                      按组发稿时跳过：
                                      {visibleExcludedPlatforms
                                        .map((p) => PLATFORM_LABELS[p] ?? p)
                                        .join("、")}
                                    </span>
                                  )}
                                </div>
                              )}
                            </div>
                          </div>

                          <div className="flex shrink-0 items-center">
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() => openManageGroupMembers(group)}
                            >
                              <UserPlus className="h-3.5 w-3.5" />
                              管理账号
                            </Button>
                          </div>
                        </CardHeader>

                        <CardContent className="p-4">
                          {resolvedMembers.length === 0 ? (
                            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-dashed border-border bg-surface-subtle/40 px-3.5 py-3 text-xs text-muted-foreground">
                              <span>这个分组还没有账号</span>
                              <Button
                                type="button"
                                variant="outline"
                                size="sm"
                                className="h-7 text-[11px]"
                                onClick={() => openManageGroupMembers(group)}
                              >
                                <UserPlus className="h-3 w-3" />
                                现在添加
                              </Button>
                            </div>
                          ) : (
                            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                              {resolvedMembers.map(({ raw: m, fullAcc, resolved: resolvedMember }) => {
                                const status = resolvedMember.health_status;
                                const isOpening = openingBrowserId === m.id;
                                return (
                                  <div
                                    key={m.id}
                                    className="group flex items-center justify-between gap-2 rounded-xl border border-border/80 bg-surface-subtle/45 px-2.5 py-2 transition-colors hover:border-foreground/20 hover:bg-surface-subtle/80"
                                  >
                                    <div className="flex min-w-0 flex-1 items-center gap-2.5">
                                      <AccountAvatar
                                        account={resolvedMember}
                                        size="md"
                                        showPlatformBadge={false}
                                        showStatusDot
                                      />
                                      <div className="min-w-0 flex-1">
                                        <div
                                          className="truncate text-[13px] font-semibold leading-tight text-foreground"
                                          title={resolvedMember.display_name}
                                        >
                                          {resolvedMember.display_name}
                                        </div>
                                        <div className="mt-1 flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground">
                                          <PlatformIcon platform={m.platform} size="xs" />
                                          <span
                                            className="truncate"
                                            title={PLATFORM_LABELS[m.platform] ?? m.platform}
                                          >
                                            {PLATFORM_LABELS[m.platform] ?? m.platform}
                                          </span>
                                          {status === "auth_required" ? (
                                            <>
                                              <span className="text-border">·</span>
                                              <span className="shrink-0 text-amber-700 dark:text-amber-300">
                                                需重登
                                              </span>
                                            </>
                                          ) : status !== "ok" ? (
                                            <>
                                              <span className="text-border">·</span>
                                              <span className="shrink-0 text-muted-foreground">
                                                待登录
                                              </span>
                                            </>
                                          ) : null}
                                        </div>
                                      </div>
                                    </div>
                                    <OpenBackendButton
                                      loading={isOpening}
                                      disabled={!fullAcc}
                                      tooltip="打开创作后台"
                                      ariaLabel={`打开 ${resolvedMember.display_name} 创作后台`}
                                      onClick={() => {
                                        if (fullAcc) void handleOpenBrowser(fullAcc);
                                      }}
                                    />
                                  </div>
                                );
                              })}
                            </div>
                          )}
                        </CardContent>
                      </Card>
                    </motion.div>
                  );
                })}
              </div>
            )}
          </motion.div>
        )}

      {/* Dialog: Add Account */}
      <AddAccountDialog
        open={showAddAccount}
        defaultGroupIds={addAccountDefaultGroupIds}
        onClose={() => {
          setShowAddAccount(false);
          setAddAccountDefaultGroupIds([]);
          const pending = pendingManageGroupRef.current;
          if (pending) {
            pendingManageGroupRef.current = null;
            const latestGroup = groups.find((g) => g.id === pending.group.id) ?? pending.group;
            setManagingGroup(latestGroup);
            setSelectedMemberIds(Array.from(new Set(pending.draftSelectedIds)));
          }
        }}
        groups={groups}
        policies={policies}
        onLoginSessionUpdate={applySession}
        onCreated={(created, loginMessage, loginOk) => {
          if (pendingManageGroupRef.current && isPlatformSelectable(created.platform, policies)) {
            const draft = pendingManageGroupRef.current.draftSelectedIds;
            if (!draft.includes(created.id)) {
              pendingManageGroupRef.current.draftSelectedIds = [...draft, created.id];
            }
          }
          if (loginOk === false) {
            setFeedbackTone("error");
            setFeedbackAccount(created);
            setFeedback(
              `已添加「${created.display_name}」，但登录失败：${loginMessage || "请点击查看失败详情"}`,
            );
          } else if (loginOk === true) {
            setFeedbackTone("success");
            setFeedbackAccount(null);
            setFeedback(`已添加「${created.display_name}」：${loginMessage || "登录成功"}`);
          } else {
            setFeedbackTone("info");
            setFeedbackAccount(null);
            setFeedback(
              loginMessage
                ? `已添加「${created.display_name}」：${loginMessage}`
                : `已添加「${created.display_name}」，可随时点击「扫码登录」。`,
            );
          }
          onRefresh();
        }}
      />

      {/* Dialog: Edit Account Info */}
      <Dialog
        open={editingInfoAccount !== null}
        onClose={() => setEditingInfoAccount(null)}
        title={editingInfoAccount ? `编辑「${editingInfoAccount.display_name}」` : "编辑账号"}
        description="修改账号名称、备注或更新独立代理地址。"
      >
        <form onSubmit={handleSaveAccountInfo} className="space-y-3.5">
          <div>
            <label htmlFor="edit-acc-name" className="mb-1 block text-xs font-medium">
              账号名称
            </label>
            <Input
              id="edit-acc-name"
              value={editDisplayName}
              onChange={(e) => setEditDisplayName(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="edit-acc-notes" className="mb-1 block text-xs font-medium">
              备注（可选）
            </label>
            <Input
              id="edit-acc-notes"
              value={editNotes}
              onChange={(e) => setEditNotes(e.target.value)}
              placeholder="账号定位或用途"
            />
          </div>
          <div>
            <label htmlFor="edit-acc-proxy" className="mb-1 block text-xs font-medium">
              更新独立代理（留空则保持不变）
            </label>
            <Input
              id="edit-acc-proxy"
              value={editProxyUrl}
              disabled={editClearProxy}
              onChange={(e) => setEditProxyUrl(e.target.value)}
              placeholder={editingInfoAccount?.proxy_url_masked ?? "http://127.0.0.1:7890"}
            />
            {editingInfoAccount?.has_proxy && (
              <label className="mt-2 flex cursor-pointer items-center gap-2 text-xs text-muted-foreground">
                <input
                  type="checkbox"
                  checked={editClearProxy}
                  onChange={(e) => {
                    setEditClearProxy(e.target.checked);
                    if (e.target.checked) setEditProxyUrl("");
                  }}
                />
                <span>清除已配置的独立代理（恢复直连）</span>
              </label>
            )}
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" onClick={() => setEditingInfoAccount(null)}>
              取消
            </Button>
            <Button type="submit">保存修改</Button>
          </div>
        </form>
      </Dialog>

      {/* Dialog: Edit Account's Groups */}
      <Dialog
        open={editingAccount !== null}
        onClose={() => setEditingAccount(null)}
        title={editingAccount ? `调整「${editingAccount.display_name}」所属分组` : "调整分组"}
        description="一个账号可同时属于多个发布分组，勾选即可加入，取消勾选即可移出。"
      >
        <div className="space-y-3">
          {groups.length === 0 ? (
            <p className="rounded-lg border border-dashed border-border px-3 py-5 text-center text-xs text-muted-foreground">
              还没有创建任何分组，请先切换到「发布分组」新建。
            </p>
          ) : (
            <div className="max-h-64 space-y-1.5 overflow-y-auto">
              {groups.map((g) => {
                const checked = selectedGroupIds.includes(g.id);
                return (
                  <button
                    key={g.id}
                    type="button"
                    onClick={() => setSelectedGroupIds((prev) => toggleId(prev, g.id))}
                    className={`flex w-full items-center justify-between rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                      checked
                        ? "border-primary bg-primary/5 text-foreground"
                        : "border-border hover:border-foreground/25"
                    }`}
                  >
                    <div>
                      <div className="font-medium">{g.name}</div>
                      <div className="text-[11px] text-muted-foreground">
                        当前 {(g.account_ids ?? []).length} 个账号
                      </div>
                    </div>
                    <span
                      className={`flex h-4 w-4 items-center justify-center rounded border ${
                        checked
                          ? "border-primary bg-primary text-primary-foreground"
                          : "border-border bg-background"
                      }`}
                    >
                      {checked && <Check className="h-3 w-3" />}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" onClick={() => setEditingAccount(null)}>
              取消
            </Button>
            <Button type="button" onClick={handleSaveAccountGroups}>
              保存分组
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Dialog: Create Group */}
      <Dialog open={showAddGroup} onClose={() => setShowAddGroup(false)} title="新建发布分组">
        <form onSubmit={handleCreateGroup} className="space-y-3.5">
          <div>
            <label className="mb-1 block text-xs font-medium">分组名称</label>
            <Input
              value={groupName}
              onChange={(e) => setGroupName(e.target.value)}
              placeholder="例如：主号矩阵 / 出海同步"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium">默认标签（逗号分隔）</label>
            <Input
              value={groupTags}
              onChange={(e) => setGroupTags(e.target.value)}
              placeholder="例如：AI, 开源, 独立开发"
            />
          </div>
          {accounts.length > 0 && (
            <div>
              <label className="mb-1.5 block text-xs font-medium">
                初始成员账号（可选，自动去重）
              </label>
              <div className="max-h-40 space-y-1.5 overflow-y-auto rounded-lg border border-border bg-surface-subtle/40 p-2">
                {accounts.map((acc) => {
                  const selectable = isPlatformSelectable(acc.platform, policies);
                  const checked = selectable && newGroupAccountIds.includes(acc.id);
                  const disabledReason = !selectable
                    ? getPlatformDisabledReason(acc.platform, policies)
                    : undefined;
                  return (
                    <button
                      key={acc.id}
                      type="button"
                      disabled={!selectable}
                      aria-disabled={!selectable}
                      title={disabledReason}
                      onClick={() => {
                        if (selectable) setNewGroupAccountIds((prev) => toggleId(prev, acc.id));
                      }}
                      className={`flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-xs transition-colors ${
                        !selectable
                          ? "cursor-not-allowed bg-muted/40 text-muted-foreground opacity-55"
                          : checked
                            ? "bg-primary/10 text-foreground"
                            : "text-muted-foreground hover:bg-muted hover:text-foreground"
                      }`}
                    >
                      <span className="flex min-w-0 items-center gap-2">
                        <AccountAvatar
                          account={acc}
                          size="sm"
                          showPlatformBadge={false}
                          showStatusDot
                        />
                        <span className="truncate font-medium text-foreground">{acc.display_name}</span>
                        <span className="inline-flex shrink-0 items-center gap-1 text-[11px] text-muted-foreground">
                          <PlatformIcon platform={acc.platform} size="xs" />
                          <span>{PLATFORM_LABELS[acc.platform] ?? acc.platform}</span>
                        </span>
                        {!selectable && (
                          <span className="shrink-0 rounded bg-amber-100 px-1 py-0 text-[10px] text-amber-800 dark:bg-amber-950/60 dark:text-amber-200">
                            不可选
                          </span>
                        )}
                      </span>
                      <span
                        className={`flex h-4 w-4 items-center justify-center rounded border ${
                          checked
                            ? "border-primary bg-primary text-primary-foreground"
                            : "border-border bg-background"
                        }`}
                      >
                        {checked && <Check className="h-3 w-3" />}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
          {loggedInSelectablePlatforms.length > 0 && (() => {
            const activeCount = excludedPlatforms.filter((p) =>
              loggedInSelectablePlatforms.includes(p),
            ).length;
            return (
              <div>
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <label className="text-xs font-medium">默认排除平台</label>
                  <span className="text-[11px] text-muted-foreground">
                    {activeCount > 0 ? `已跳过 ${activeCount} 个` : "可选，按组发稿时自动跳过"}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-2 rounded-lg border border-border bg-surface-subtle/40 p-2">
                  {loggedInSelectablePlatforms.map((key) => {
                    const label = PLATFORM_LABELS[key] ?? key;
                    const active = excludedPlatforms.includes(key);
                    return (
                      <button
                        key={key}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setExcludedPlatforms((prev) => toggleId(prev, key))}
                        className={`flex items-center justify-between gap-2 rounded-lg border px-2.5 py-2 text-left text-xs transition-colors ${
                          active
                            ? "border-amber-400/80 bg-amber-50/85 text-amber-900 dark:border-amber-700/80 dark:bg-amber-950/45 dark:text-amber-200"
                            : "border-border bg-card text-foreground hover:border-foreground/25 hover:bg-surface-subtle"
                        }`}
                      >
                        <span className="flex min-w-0 items-center gap-2">
                          <PlatformIcon platform={key} size="sm" />
                          <span className="truncate font-medium">{label}</span>
                        </span>
                        {active && (
                          <span className="shrink-0 rounded bg-amber-200/70 px-1.5 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-900/60 dark:text-amber-200">
                            跳过
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
              </div>
            );
          })()}
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" onClick={() => setShowAddGroup(false)}>
              取消
            </Button>
            <Button type="submit">创建分组</Button>
          </div>
        </form>
      </Dialog>

      {/* Dialog: Manage Group Accounts */}
      <Dialog
        open={managingGroup !== null}
        onClose={() => setManagingGroup(null)}
        title={managingGroup ? `管理「${managingGroup.name}」账号` : "管理账号"}
        description="勾选即可加入分组，取消勾选保存即可移出成员（不会删除账号本身）；也可在左下角删除此分组。"
        maxWidthClass="max-w-4xl"
      >
        <div className="space-y-3">
          {/* Toolbar */}
          <div className="space-y-2 border-b border-border/70 pb-3">
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative min-w-[200px] flex-1">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                <Input
                  value={manageAccountSearch}
                  onChange={(e) => setManageAccountSearch(e.target.value)}
                  placeholder="搜索账号名、平台或备注..."
                  className="h-8 pl-8 text-xs"
                />
              </div>
              {accounts.length > 0 && (
                <button
                  type="button"
                  aria-pressed={manageOnlySelected}
                  onClick={() => setManageOnlySelected((v) => !v)}
                  className={cn(
                    "inline-flex h-8 shrink-0 items-center gap-1 rounded-full border px-3 text-xs font-medium transition-colors",
                    manageOnlySelected
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-card text-foreground hover:border-foreground/30",
                  )}
                >
                  <span>仅看已选</span>
                  <span className={cn("tabular-nums", manageOnlySelected ? "opacity-85" : "text-muted-foreground")}>
                    ({selectedMemberIds.length})
                  </span>
                </button>
              )}
              {manageFilteredAccounts.length > 0 && (
                <>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="h-8 text-xs"
                    onClick={() => toggleManageVisibleSelection(true)}
                  >
                    全选当前
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-8 text-xs text-muted-foreground hover:text-foreground"
                    onClick={() => toggleManageVisibleSelection(false)}
                  >
                    取消当前
                  </Button>
                </>
              )}
              <Button
                type="button"
                size="sm"
                className="h-8 gap-1.5 text-xs"
                onClick={openAddAccountFromManageGroup}
              >
                <Plus className="h-3.5 w-3.5" />
                添加账号
              </Button>
            </div>

            {managePresentPlatforms.length > 1 && (
              <div className="flex items-center gap-1.5 overflow-x-auto pb-0.5">
                <button
                  type="button"
                  onClick={() => setManageAccountPlatformFilter("all")}
                  className={cn(
                    "shrink-0 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors",
                    manageAccountPlatformFilter === "all"
                      ? "border-primary bg-primary text-primary-foreground"
                      : "border-border bg-card text-foreground hover:border-foreground/30",
                  )}
                >
                  全部平台 ({accounts.length})
                </button>
                {managePresentPlatforms.map((pk) => {
                  const cnt = accounts.filter((a) => a.platform === pk).length;
                  const active = manageAccountPlatformFilter === pk;
                  return (
                    <button
                      key={pk}
                      type="button"
                      onClick={() => setManageAccountPlatformFilter(pk)}
                      className={cn(
                        "inline-flex shrink-0 items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium transition-colors",
                        active
                          ? "border-primary bg-primary text-primary-foreground"
                          : "border-border bg-card text-foreground hover:border-foreground/30",
                      )}
                    >
                      <PlatformIcon platform={pk} size="xs" />
                      <span>{PLATFORM_LABELS[pk] ?? pk}</span>
                      <span className={active ? "opacity-85" : "text-muted-foreground"}>{cnt}</span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {accounts.length === 0 ? (
            <div className="flex flex-col items-center justify-center gap-3 rounded-xl border border-dashed border-border px-4 py-10 text-center">
              <p className="text-xs text-muted-foreground">还没有创作者账号，先添加并登录第一个账号。</p>
              <Button
                type="button"
                size="sm"
                className="gap-1.5"
                onClick={openAddAccountFromManageGroup}
              >
                <Plus className="h-3.5 w-3.5" />
                添加账号
              </Button>
            </div>
          ) : manageFilteredAccounts.length === 0 ? (
            <div className="rounded-xl border border-dashed border-border px-4 py-10 text-center text-xs text-muted-foreground">
              没有符合条件的账号，试试清空搜索词或切换平台筛选。
            </div>
          ) : (
            <div className="max-h-[58vh] space-y-4 overflow-y-auto overscroll-contain pr-1">
              {managePresentPlatforms
                .filter((pk) => (manageGroupedByPlatform[pk]?.length ?? 0) > 0)
                .map((pk) => {
                  const list = manageGroupedByPlatform[pk];
                  const eligible = list.filter((acc) => isPlatformSelectable(acc.platform, policies));
                  const selCnt = eligible.filter((acc) => selectedMemberIds.includes(acc.id)).length;
                  const allSelected = eligible.length > 0 && selCnt === eligible.length;
                  return (
                    <section key={pk} className="space-y-2">
                      <div className="flex items-center justify-between gap-2 border-b border-border/60 pb-1.5">
                        <div className="flex items-center gap-2 text-xs font-semibold text-foreground">
                          <PlatformIcon platform={pk} size="xs" />
                          <span>{PLATFORM_LABELS[pk] ?? pk}</span>
                          <span className="font-normal tabular-nums text-muted-foreground">
                            {selCnt}/{list.length}
                          </span>
                        </div>
                        {eligible.length > 0 && (
                          <button
                            type="button"
                            onClick={() => toggleManagePlatformSection(pk)}
                            className="rounded-md border border-border bg-card px-2 py-0.5 text-[11px] font-medium text-foreground transition-colors hover:bg-accent"
                          >
                            {allSelected ? "取消本平台" : "全选本平台"}
                          </button>
                        )}
                      </div>

                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
                        {list.map((acc) => {
                          const selectable = isPlatformSelectable(acc.platform, policies);
                          const checked = selectable && selectedMemberIds.includes(acc.id);
                          const disabledReason = !selectable
                            ? getPlatformDisabledReason(acc.platform, policies)
                            : undefined;
                          const displayName = getAccountDisplayName(acc);
                          return (
                            <button
                              key={acc.id}
                              type="button"
                              disabled={!selectable}
                              aria-disabled={!selectable}
                              aria-pressed={checked}
                              title={disabledReason || displayName}
                              onClick={() => {
                                if (selectable) setSelectedMemberIds((prev) => toggleId(prev, acc.id));
                              }}
                              className={cn(
                                "flex w-full items-start gap-2.5 rounded-lg border px-2.5 py-2 text-left text-xs transition-colors",
                                !selectable
                                  ? "cursor-not-allowed border-dashed border-border/70 bg-muted/40 text-muted-foreground opacity-55"
                                  : checked
                                    ? "border-primary bg-primary/[0.06] text-foreground ring-1 ring-primary/25"
                                    : "border-border bg-card text-foreground hover:border-foreground/25 hover:bg-surface-subtle/60",
                              )}
                            >
                              <AccountAvatar
                                account={acc}
                                size="sm"
                                showPlatformBadge={false}
                                showStatusDot
                              />
                              <div className="min-w-0 flex-1 space-y-1">
                                <div className="flex items-center justify-between gap-1.5">
                                  <span className="truncate font-medium text-foreground">
                                    {displayName}
                                  </span>
                                  <span
                                    className={cn(
                                      "flex h-4 w-4 shrink-0 items-center justify-center rounded border",
                                      checked
                                        ? "border-primary bg-primary text-primary-foreground"
                                        : "border-border bg-background",
                                    )}
                                  >
                                    {checked && <Check className="h-3 w-3" />}
                                  </span>
                                </div>
                                <div className="flex flex-wrap items-center justify-between gap-1">
                                  <span className="inline-flex min-w-0 items-center gap-1 text-[11px] text-muted-foreground">
                                    <PlatformIcon platform={acc.platform} size="xs" />
                                    <span className="truncate">{PLATFORM_LABELS[acc.platform] ?? acc.platform}</span>
                                  </span>
                                  {!selectable ? (
                                    <Badge variant="warning" className="shrink-0 px-1.5 py-0 text-[10px]">
                                      不可选
                                    </Badge>
                                  ) : acc.health_status !== "ok" ? (
                                    <StatusPill status={acc.health_status} />
                                  ) : null}
                                </div>
                              </div>
                            </button>
                          );
                        })}
                      </div>
                    </section>
                  );
                })}
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/70 pt-3">
            <div className="flex flex-wrap items-center gap-2.5">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-8 gap-1.5 text-xs text-rose-600 hover:bg-rose-50 hover:text-rose-700 dark:text-rose-400 dark:hover:bg-rose-950/40"
                onClick={openDeleteGroupFromManageGroup}
              >
                <Trash2 className="h-3.5 w-3.5" />
                删除分组
              </Button>
              <span className="text-[11px] tabular-nums text-muted-foreground">
                已选 {selectedMemberIds.length} / 共 {accounts.length} 个账号
              </span>
            </div>
            <div className="flex gap-2">
              <Button type="button" variant="outline" onClick={() => setManagingGroup(null)}>
                取消
              </Button>
              <Button type="button" onClick={handleSaveGroupMembers}>
                保存账号
              </Button>
            </div>
          </div>
        </div>
      </Dialog>

      {/* Dialog: Confirm Delete Group */}
      <Dialog
        open={deletingGroup !== null}
        onClose={closeDeleteGroupDialog}
        title={deletingGroup ? `删除分组「${deletingGroup.name}」？` : "删除分组"}
        description="删除分组不会删除里面的任何账号，只是解除分组关系。"
      >
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="outline" onClick={closeDeleteGroupDialog}>
            取消
          </Button>
          <Button
            type="button"
            variant="destructive"
            onClick={handleConfirmDeleteGroup}
          >
            确认删除分组
          </Button>
        </div>
      </Dialog>

      <XOAuthCredentialsDialog
        account={xCredAccount}
        onClose={() => setXCredAccount(null)}
        status={xCredStatus}
        clientId={xOAuth2ClientId}
        onClientIdChange={setXOAuth2ClientId}
        clientSecret={xOAuth2ClientSecret}
        onClientSecretChange={setXOAuth2ClientSecret}
        accessToken={xOAuth2Token}
        onAccessTokenChange={setXOAuth2Token}
        refreshToken={xOAuth2RefreshToken}
        onRefreshTokenChange={setXOAuth2RefreshToken}
        showManualToken={xShowManualToken}
        onToggleManualToken={() => setXShowManualToken((v) => !v)}
        copiedCallback={xCopiedCallback}
        onCopiedCallback={setXCopiedCallback}
        message={xCredMessage}
        busy={xCredBusy}
        onDelete={() => void handleDeleteXCreds()}
        onSaveManual={() => void handleSaveXCreds()}
        onAuthorize={() => void handleAuthorizeXOAuth2()}
      />

      <YouTubeCredentialsDialog
        account={ytCredAccount}
        onClose={() => setYtCredAccount(null)}
        status={ytCredStatus}
        clientId={ytClientId}
        onClientIdChange={setYtClientId}
        clientSecret={ytClientSecret}
        onClientSecretChange={setYtClientSecret}
        clientSecretJson={ytClientSecretJson}
        onClientSecretJsonChange={setYtClientSecretJson}
        accessToken={ytAccessToken}
        onAccessTokenChange={setYtAccessToken}
        refreshToken={ytRefreshToken}
        onRefreshTokenChange={setYtRefreshToken}
        showJsonInput={ytShowJsonInput}
        onToggleJsonInput={() => setYtShowJsonInput((v) => !v)}
        showManualToken={ytShowManualToken}
        onToggleManualToken={() => setYtShowManualToken((v) => !v)}
        showGuide={ytShowGuide}
        onToggleGuide={() => setYtShowGuide((v) => !v)}
        copiedCallback={ytCopiedCallback}
        onCopiedCallback={setYtCopiedCallback}
        message={ytCredMessage}
        busy={ytCredBusy}
        extractGoogleSecret={tryExtractGoogleClientSecret}
        onDelete={() => void handleDeleteYouTubeCreds()}
        onSaveManual={() => void handleSaveYouTubeCreds()}
        onAuthorize={() => void handleAuthorizeYouTube()}
      />

      <ThreadsCredentialsDialog
        account={thCredAccount}
        onClose={() => setThCredAccount(null)}
        status={thCredStatus}
        accessToken={thAccessToken}
        onAccessTokenChange={setThAccessToken}
        mediaBaseUrl={thMediaBaseUrl}
        onMediaBaseUrlChange={setThMediaBaseUrl}
        appId={thAppId}
        onAppIdChange={setThAppId}
        appSecret={thAppSecret}
        onAppSecretChange={setThAppSecret}
        redirectUri={thRedirectUri}
        onRedirectUriChange={setThRedirectUri}
        code={thCode}
        onCodeChange={setThCode}
        showOAuthExchange={thShowOAuthExchange}
        onToggleOAuthExchange={() => setThShowOAuthExchange((v) => !v)}
        showGuide={thShowGuide}
        onToggleGuide={() => setThShowGuide((v) => !v)}
        message={thCredMessage}
        busy={thCredBusy}
        onDelete={() => void handleDeleteThreadsCreds()}
        onExchangeOAuth={() => void handleExchangeThreadsOAuth()}
        onSave={() => void handleSaveThreadsCreds()}
      />

      {/* Dialog: Confirm Delete Account */}
      <Dialog
        open={deletingAccount !== null}
        onClose={() => setDeletingAccount(null)}
        title={deletingAccount ? `删除账号「${deletingAccount.display_name}」？` : "删除账号"}
        description="仅可删除没有任何投稿记录的账号。若该账号已有发布历史，删除会被拒绝；如需退出登录或停止使用，请改用「清除本机登录态」或从分组中移出。"
      >
        <div className="flex justify-end gap-2 pt-2">
          <Button
            type="button"
            variant="outline"
            disabled={deletingAccountBusy}
            onClick={() => setDeletingAccount(null)}
          >
            取消
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={deletingAccountBusy}
            onClick={() => void handleConfirmDeleteAccount()}
          >
            {deletingAccountBusy ? "删除中..." : "确认删除账号"}
          </Button>
        </div>
      </Dialog>

      <AccountLogsDialog
        account={accountLogTarget}
        onClose={() => setAccountLogTarget(null)}
        logs={accountLogs}
        loading={accountLogsLoading}
        copied={accountLogsCopied}
        onCopyStateChange={setAccountLogsCopied}
        expandedIds={expandedAccountLogIds}
        onToggleExpand={(id) =>
          setExpandedAccountLogIds((prev) =>
            prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
          )
        }
        onOpenSystemLogs={onOpenSystemLogs}
      />
    </div>
  );
}
