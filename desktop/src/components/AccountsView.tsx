import { useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  Copy,
  Edit3,
  ExternalLink,
  FileText,
  FolderKanban,
  KeyRound,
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
import { AccountAvatar, PlatformIcon, getGroupColor } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { TabsBar } from "@/components/ui/tabs";
import { formatLogDetail, formatLogMessage } from "@/lib/logFormat";
import {
  getAccountDisplayName,
  getLoginSessionGuidance,
  getLoginSessionHeadline,
  getPlatformDisabledReason,
  isActiveLoginStatus,
  isPlatformSelectable,
  matchesPlatformOrAccountSearch,
  mergeLoginSession,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
  type LoginSessionInfo,
  type PlatformPolicyItem,
  type SystemLogEntry,
  type XCredentialsStatus,
} from "@/lib/api";

type WorkspaceTab = "accounts" | "groups";
type AccountLayoutMode = "card" | "list";

const LAYOUT_STORAGE_KEY = "sau_accounts_layout_mode";

function readInitialLayoutMode(): AccountLayoutMode {
  try {
    return localStorage.getItem(LAYOUT_STORAGE_KEY) === "list" ? "list" : "card";
  } catch {
    return "card";
  }
}

function healthLabel(status: string): string {
  if (status === "ok") return "已登录";
  if (status === "auth_required") return "需重登";
  return "待登录";
}

function StatusPill({ status }: { status: string }) {
  const dotClass =
    status === "ok"
      ? "bg-emerald-500"
      : status === "auth_required"
        ? "bg-amber-500"
        : "bg-zinc-400";
  const textClass =
    status === "ok" || status === "auth_required"
      ? "text-foreground"
      : "text-muted-foreground";
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border border-border bg-card px-2.5 py-0.5 text-xs ${textClass}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${dotClass}`} />
      <span>{healthLabel(status)}</span>
    </span>
  );
}

function toggleId(list: string[], id: string): string[] {
  return list.includes(id) ? list.filter((x) => x !== id) : [...list, id];
}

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
  const [localSessions, setLocalSessions] = useState<Record<string, LoginSessionInfo>>({});
  const handledTerminalSessionsRef = useRef<Set<string>>(new Set());
  const [accountLogTarget, setAccountLogTarget] = useState<Account | null>(null);
  const [accountLogs, setAccountLogs] = useState<SystemLogEntry[]>([]);
  const [accountLogsLoading, setAccountLogsLoading] = useState(false);
  const [accountLogsCopied, setAccountLogsCopied] = useState(false);
  const [expandedAccountLogIds, setExpandedAccountLogIds] = useState<number[]>([]);
  const [accountSearch, setAccountSearch] = useState("");
  const [platformFilter, setPlatformFilter] = useState("all");
  const [healthFilter, setHealthFilter] = useState<"all" | "ok" | "auth_required" | "unknown">("all");
  const [batchChecking, setBatchChecking] = useState(false);
  const [batchCheckProgress, setBatchCheckProgress] = useState<string | null>(null);

  const changeLayoutMode = (next: AccountLayoutMode) => {
    setLayoutMode(next);
    setOpenMenuId(null);
    try {
      localStorage.setItem(LAYOUT_STORAGE_KEY, next);
    } catch {
      // ignore storage failure
    }
  };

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
        setFeedback(`${label} 扫码登录：${sess.message || "登录成功"}`);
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

  // Manage single group's member accounts
  const [managingGroup, setManagingGroup] = useState<AccountGroup | null>(null);
  const [selectedMemberIds, setSelectedMemberIds] = useState<string[]>([]);

  // Confirm delete group modal
  const [deletingGroup, setDeletingGroup] = useState<AccountGroup | null>(null);

  const openEditAccountGroups = (acc: Account) => {
    setEditingAccount(acc);
    setSelectedGroupIds(Array.from(new Set(acc.group_ids ?? [])));
  };

  const openManageGroupMembers = (group: AccountGroup) => {
    setManagingGroup(group);
    setSelectedMemberIds(Array.from(new Set(group.account_ids ?? [])));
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

  const availablePlatforms = Array.from(new Set(accounts.map((a) => a.platform)));
  const filteredAccounts = accounts.filter((acc) => {
    if (platformFilter !== "all" && acc.platform !== platformFilter) return false;
    if (healthFilter !== "all") {
      if (healthFilter === "ok" && acc.health_status !== "ok") return false;
      if (healthFilter === "auth_required" && acc.health_status !== "auth_required") return false;
      if (healthFilter === "unknown" && (acc.health_status === "ok" || acc.health_status === "auth_required")) {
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
  });

  const handleBatchCheck = async () => {
    if (filteredAccounts.length === 0 || batchChecking) return;
    setBatchChecking(true);
    let okCount = 0;
    let warnCount = 0;
    try {
      for (let i = 0; i < filteredAccounts.length; i += 1) {
        const acc = filteredAccounts[i];
        setBatchCheckProgress(`检测中 ${i + 1}/${filteredAccounts.length}：${acc.display_name}`);
        try {
          const res = await sauApi.checkAccount(acc.id, true);
          if (res.health_status === "ok") okCount += 1;
          else warnCount += 1;
        } catch {
          warnCount += 1;
        }
      }
      setFeedbackTone(warnCount > 0 ? "info" : "success");
      setFeedbackAccount(null);
      setFeedback(`批量检测完成：共 ${filteredAccounts.length} 个账号，已登录 ${okCount} 个，需关注/待登录 ${warnCount} 个。`);
      onRefresh();
    } finally {
      setBatchChecking(false);
      setBatchCheckProgress(null);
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
      setFeedback(`已更新分组「${managingGroup.name}」的成员`);
      setManagingGroup(null);
      onRefresh();
    } catch (err) {
      setFeedbackTone("error");
      setFeedbackAccount(null);
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleRemoveMember = async (group: AccountGroup, accountId: string, accountName: string) => {
    try {
      await sauApi.removeGroupMember(group.id, accountId);
      setFeedbackTone("info");
      setFeedbackAccount(null);
      setFeedback(`已将「${accountName}」移出分组「${group.name}」（账号本身保留）`);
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
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">账号与分组</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {tab === "accounts"
              ? "「我的账号」只管理单个账号的登录与所属分组；一个账号可加入多个分组。"
              : "「发布分组」只管理一组要一起发稿的账号；每个账号在同组内唯一且不会重复。"}
          </p>
        </div>
        {tab === "accounts" ? (
          <Button size="sm" onClick={() => setShowAddAccount(true)}>
            <Plus className="h-3.5 w-3.5" />
            添加账号
          </Button>
        ) : (
          <Button size="sm" onClick={() => setShowAddGroup(true)}>
            <Plus className="h-3.5 w-3.5" />
            新建分组
          </Button>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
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
        {tab === "accounts" ? (
          <div className="flex items-center gap-3">
            <span className="hidden text-xs text-muted-foreground sm:inline">
              切换卡片或列表视图管理账号
            </span>
            <div
              className="inline-flex items-center gap-0.5 rounded-lg border border-border bg-muted/60 p-0.5"
              role="group"
              aria-label="账号视图切换"
            >
              <button
                type="button"
                onClick={() => changeLayoutMode("card")}
                title="卡片视图"
                aria-pressed={layoutMode === "card"}
                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                  layoutMode === "card"
                    ? "border border-border/60 bg-background text-foreground shadow-2xs"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                <LayoutGrid className="h-3.5 w-3.5" />
                <span>卡片</span>
              </button>
              <button
                type="button"
                onClick={() => changeLayoutMode("list")}
                title="列表视图"
                aria-pressed={layoutMode === "list"}
                className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                  layoutMode === "list"
                    ? "border border-border/60 bg-background text-foreground shadow-2xs"
                    : "text-muted-foreground hover:text-foreground"
                }`}
              >
                <List className="h-3.5 w-3.5" />
                <span>列表</span>
              </button>
            </div>
          </div>
        ) : (
          <span className="text-xs text-muted-foreground">
            移除成员或删除分组都不会删除你的账号
          </span>
        )}
      </div>

      {feedback && (
        <motion.div
          initial={{ opacity: 0, y: -4 }}
          animate={{ opacity: 1, y: 0 }}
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

      <AnimatePresence mode="wait">
        {tab === "accounts" ? (
          <motion.div
            key="tab-accounts"
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.16 }}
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
                const renderFilterBar = () => (
                  <div className="mb-4 flex flex-wrap items-center gap-2">
                    <div className="relative min-w-[200px] flex-1">
                      <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                      <Input
                        value={accountSearch}
                        onChange={(e) => setAccountSearch(e.target.value)}
                        placeholder="搜索账号名、平台（如 视频号 / B站）、备注或编号"
                        className="h-8 pl-8 text-xs"
                      />
                    </div>
                    <Select
                      aria-label="按平台筛选"
                      size="sm"
                      value={platformFilter}
                      onChange={setPlatformFilter}
                      className="min-w-[110px]"
                      options={[
                        { value: "all", label: "全部平台" },
                        ...availablePlatforms.map((p) => ({
                          value: p,
                          label: PLATFORM_LABELS[p] ?? p,
                        })),
                      ]}
                    />
                    <Select
                      aria-label="按登录状态筛选"
                      size="sm"
                      value={healthFilter}
                      onChange={(v) => setHealthFilter(v as "all" | "ok" | "auth_required" | "unknown")}
                      className="min-w-[110px]"
                      options={[
                        { value: "all", label: "全部状态" },
                        { value: "ok", label: "已登录" },
                        { value: "auth_required", label: "需重登" },
                        { value: "unknown", label: "待登录" },
                      ]}
                    />
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={batchChecking || filteredAccounts.length === 0}
                      onClick={() => void handleBatchCheck()}
                    >
                      {batchChecking ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <ShieldCheck className="h-3.5 w-3.5" />
                      )}
                      {batchChecking ? batchCheckProgress ?? "检测中..." : `批量检测登录态 (${filteredAccounts.length})`}
                    </Button>
                  </div>
                );

                const renderActionMenu = (acc: Account) => {
                  const isOpen = openMenuId === acc.id;
                  return (
                    <div className="relative" data-account-menu>
                      <Button
                        variant="outline"
                        size="icon"
                        className="h-8 w-8"
                        title="更多操作"
                        aria-label={`更多操作 ${acc.display_name}`}
                        aria-expanded={isOpen}
                        onClick={() => setOpenMenuId(isOpen ? null : acc.id)}
                      >
                        <MoreHorizontal className="h-4 w-4 text-muted-foreground" />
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
                              <span>进入创作后台</span>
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

                const renderPrimaryButton = (acc: Account) => {
                  if (acc.platform === "x") {
                    return (
                      <Button
                        variant={acc.health_status === "ok" ? "outline" : "default"}
                        size="sm"
                        onClick={() => void openXCredModal(acc)}
                      >
                        <KeyRound className="h-3.5 w-3.5" />
                        OAuth 2.0 授权
                      </Button>
                    );
                  }
                  if (acc.health_status === "ok") {
                    const isBusy = busyAccountId === acc.id;
                    return (
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={isBusy}
                        onClick={async () => {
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
                      >
                        {isBusy ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <ShieldCheck className="h-3.5 w-3.5" />
                        )}
                        {isBusy ? "检测中..." : "检测"}
                      </Button>
                    );
                  }
                  const activeSess = effectiveSessions[acc.id];
                  if (activeSess && isActiveLoginStatus(activeSess.status)) {
                    const isCompleting = completingAccountId === acc.id;
                    return (
                      <div className="flex flex-wrap items-center gap-1.5">
                        {activeSess.login_mode === "clean_native" && activeSess.can_complete && (
                          <Button
                            size="sm"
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
                              <Loader2 className="h-3.5 w-3.5 animate-spin" />
                            ) : (
                              <Check className="h-3.5 w-3.5" />
                            )}
                            我已登完，立即核验
                          </Button>
                        )}
                        <Button
                          variant="outline"
                          size="sm"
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
                          title={activeSess.message}
                        >
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-emerald-600" />
                          <ExternalLink className="h-3 w-3" />
                          {activeSess.status === "closing"
                            ? "关闭中..."
                            : activeSess.status === "cancelling"
                              ? "取消中..."
                              : activeSess.status === "verifying"
                                ? "核验中..."
                                : "唤起窗口"}
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={activeSess.status === "cancelling"}
                          className="h-8 px-2 text-xs text-rose-600 hover:bg-rose-50 hover:text-rose-700 dark:text-rose-400 dark:hover:bg-rose-950/40"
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
                  const isBusy = busyAccountId === acc.id;
                  return (
                    <Button
                      size="sm"
                      disabled={isBusy}
                      onClick={async () => {
                        setBusyAccountId(acc.id);
                        try {
                          const sess = await sauApi.startAccountLogin(acc.id);
                          applySession(sess);
                          if (sess.status === "failed") {
                            setFeedbackTone("error");
                            setFeedbackAccount(acc);
                            setFeedback(`${acc.display_name} 扫码登录失败：${sess.message}`);
                          } else {
                            setFeedbackTone("info");
                            setFeedbackAccount(null);
                            setFeedback(`${acc.display_name}：${getLoginSessionGuidance(sess)}`);
                          }
                        } catch (err) {
                          setFeedbackTone("error");
                          setFeedback(
                            `${acc.display_name} 启动扫码登录失败：${err instanceof Error ? err.message : String(err)}`,
                          );
                          setFeedbackAccount(acc);
                        } finally {
                          setBusyAccountId((curr) => (curr === acc.id ? null : curr));
                        }
                      }}
                    >
                      {isBusy ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <QrCode className="h-3.5 w-3.5" />
                      )}
                      {isBusy ? "启动中..." : "扫码登录"}
                    </Button>
                  );
                };

                const renderActiveLoginBanner = (sess: LoginSessionInfo, compact = false) => (
                  <div
                    className={`flex items-center gap-3 rounded-lg border border-emerald-200/80 bg-emerald-50/60 p-2.5 text-xs text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/35 dark:text-emerald-100 ${compact ? "mt-2.5" : ""}`}
                  >
                    {sess.qr_data_url ? (
                      <img
                        src={sess.qr_data_url}
                        alt="登录二维码"
                        className={`${compact ? "h-20 w-20" : "h-28 w-28"} shrink-0 rounded-lg border border-border bg-white p-1.5 object-contain`}
                      />
                    ) : (
                      <Loader2 className="h-4 w-4 shrink-0 animate-spin text-emerald-600" />
                    )}
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5 font-medium">
                        <span>{getLoginSessionHeadline(sess)}</span>
                      </div>
                      <p className="text-[11px] leading-relaxed text-emerald-950 dark:text-emerald-100">
                        {getLoginSessionGuidance(sess)}
                      </p>
                      {sess.qr_data_url && (
                        <p className="text-[11px] leading-relaxed opacity-80">
                          部分平台支持二维码自动刷新；如失效或遇滑块/短信二验请点「唤起窗口」。
                        </p>
                      )}
                    </div>
                  </div>
                );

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

                if (layoutMode === "list") {
                  return (
                    <div>
                      {renderFilterBar()}
                      <motion.div
                        key="layout-list"
                        initial={{ opacity: 0, y: 4 }}
                        animate={{ opacity: 1, y: 0 }}
                        transition={{ duration: 0.14 }}
                        className="divide-y divide-border/70 rounded-xl border border-border bg-card shadow-2xs"
                      >
                        {filteredAccounts.map((acc) => {
                        const joinedGroups = acc.groups ?? [];
                        return (
                          <div key={acc.id} className="px-4 py-3 transition-colors hover:bg-muted/25">
                            <div className="flex flex-wrap items-center justify-between gap-3 sm:flex-nowrap">
                              <div className="flex min-w-0 flex-1 items-center gap-3">
                                <AccountAvatar
                                  account={acc}
                                  size="md"
                                  showPlatformBadge={false}
                                  showStatusDot={false}
                                />
                                <div className="min-w-0">
                                  <div className="flex flex-wrap items-center gap-1.5">
                                    <span className="truncate text-sm font-semibold text-foreground">
                                      {acc.display_name}
                                    </span>
                                    {(acc.duplicate_uid_account_names?.length ?? 0) > 0 && (
                                      <Badge
                                        variant="warning"
                                        className="px-1.5 py-0 text-[10px]"
                                        title={`与 ${acc.duplicate_uid_account_names?.join("、")} 共享相同平台 UID`}
                                      >
                                        疑似重复登录
                                      </Badge>
                                    )}
                                  </div>
                                  {acc.platform_nickname?.trim() &&
                                    acc.platform_nickname.trim() !== acc.display_name.trim() && (
                                      <div className="truncate text-[11px] text-muted-foreground">
                                        {acc.platform_nickname.trim()}
                                      </div>
                                    )}
                                  <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                                    <PlatformIcon platform={acc.platform} size="xs" />
                                    <span>{PLATFORM_LABELS[acc.platform] ?? acc.platform}</span>
                                    {!isPlatformSelectable(acc.platform, policies) ? (
                                      <Badge
                                        variant="warning"
                                        className="px-1.5 py-0 text-[10px]"
                                        title={getPlatformDisabledReason(acc.platform, policies)}
                                      >
                                        高风控 · 不可选
                                      </Badge>
                                    ) : (
                                      acc.platform === "xiaohongshu" && (
                                        <Badge variant="warning" className="px-1.5 py-0 text-[10px]">
                                          高风控
                                        </Badge>
                                      )
                                    )}
                                    {acc.notes && (
                                      <span className="hidden truncate text-[11px] opacity-80 lg:inline">
                                        · {acc.notes}
                                      </span>
                                    )}
                                  </div>
                                </div>
                              </div>

                              <div className="hidden max-w-[260px] flex-wrap items-center justify-end gap-1.5 md:flex">
                                {joinedGroups.slice(0, 2).map((g) => (
                                  <Badge
                                    key={g.id}
                                    variant="secondary"
                                    className="gap-1.5 font-normal"
                                  >
                                    <span
                                      className="h-1.5 w-1.5 rounded-full"
                                      style={{ backgroundColor: getGroupColor(g.id) }}
                                    />
                                    {g.name}
                                  </Badge>
                                ))}
                                {joinedGroups.length > 2 && (
                                  <span className="text-[11px] text-muted-foreground">
                                    +{joinedGroups.length - 2}
                                  </span>
                                )}
                                <button
                                  type="button"
                                  onClick={() => openEditAccountGroups(acc)}
                                  className="rounded-md px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                                >
                                  {joinedGroups.length === 0 ? "+ 分组" : "编辑"}
                                </button>
                              </div>

                              <div className="flex shrink-0 items-center gap-2">
                                <StatusPill status={acc.health_status} />
                                {!isActiveLoginStatus(effectiveSessions[acc.id]?.status) && (
                                  <Button
                                    variant="outline"
                                    size="sm"
                                    disabled={openingBrowserId === acc.id}
                                    title="以当前账号登录态进入平台创作后台查看或操作"
                                    onClick={() => void handleOpenBrowser(acc)}
                                  >
                                    {openingBrowserId === acc.id ? (
                                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                    ) : (
                                      <ExternalLink className="h-3.5 w-3.5" />
                                    )}
                                    进后台
                                  </Button>
                                )}
                                {renderPrimaryButton(acc)}
                                {renderActionMenu(acc)}
                              </div>
                            </div>
                            {(() => {
                              const sess = effectiveSessions[acc.id];
                              return sess && isActiveLoginStatus(sess.status)
                                ? renderActiveLoginBanner(sess, true)
                                : null;
                            })()}
                          </div>
                        );
                        })}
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
                      className="grid gap-4 md:grid-cols-2"
                    >
                      {filteredAccounts.map((acc) => {
                      const joinedGroups = acc.groups ?? [];
                      return (
                        <motion.div key={acc.id} layout>
                          <Card className="h-full transition-colors hover:border-foreground/20">
                            <CardContent className="flex h-full flex-col justify-between gap-4 p-4">
                              <div className="flex items-start justify-between gap-3">
                                <div className="flex min-w-0 items-center gap-3">
                                  <AccountAvatar
                                    account={acc}
                                    size="lg"
                                    showPlatformBadge={false}
                                    showStatusDot={false}
                                  />
                                  <div className="min-w-0">
                                    <div className="flex flex-wrap items-center gap-1.5">
                                      <span className="truncate text-[15px] font-semibold tracking-tight text-foreground">
                                        {acc.display_name}
                                      </span>
                                      {(acc.duplicate_uid_account_names?.length ?? 0) > 0 && (
                                        <Badge
                                          variant="warning"
                                          className="px-1.5 py-0 text-[10px]"
                                          title={`与 ${acc.duplicate_uid_account_names?.join("、")} 共享相同平台 UID`}
                                        >
                                          疑似重复登录
                                        </Badge>
                                      )}
                                    </div>
                                    {acc.platform_nickname?.trim() &&
                                      acc.platform_nickname.trim() !== acc.display_name.trim() && (
                                        <div className="mt-0.5 truncate text-[11px] text-muted-foreground">
                                          {acc.platform_nickname.trim()}
                                        </div>
                                      )}
                                    <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                                      <PlatformIcon platform={acc.platform} size="xs" />
                                      <span>{PLATFORM_LABELS[acc.platform] ?? acc.platform}</span>
                                      {!isPlatformSelectable(acc.platform, policies) ? (
                                        <Badge
                                          variant="warning"
                                          className="px-1.5 py-0 text-[10px]"
                                          title={getPlatformDisabledReason(acc.platform, policies)}
                                        >
                                          高风控 · 不可选
                                        </Badge>
                                      ) : (
                                        acc.platform === "xiaohongshu" && (
                                          <Badge variant="warning" className="px-1.5 py-0 text-[10px]">
                                            高风控
                                          </Badge>
                                        )
                                      )}
                                    </div>
                                    {acc.notes && (
                                      <p className="mt-1 truncate text-[11px] text-muted-foreground">
                                        {acc.notes}
                                      </p>
                                    )}
                                  </div>
                                </div>
                                <StatusPill status={acc.health_status} />
                              </div>

                              {(() => {
                                const sess = effectiveSessions[acc.id];
                                return sess && isActiveLoginStatus(sess.status)
                                  ? renderActiveLoginBanner(sess, false)
                                  : null;
                              })()}

                              <div>
                                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-3">
                                  <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                                    {joinedGroups.map((g) => (
                                      <Badge
                                        key={g.id}
                                        variant="secondary"
                                        className="gap-1.5 font-normal"
                                      >
                                        <span
                                          className="h-1.5 w-1.5 rounded-full"
                                          style={{ backgroundColor: getGroupColor(g.id) }}
                                        />
                                        {g.name}
                                      </Badge>
                                    ))}
                                    <button
                                      type="button"
                                      onClick={() => openEditAccountGroups(acc)}
                                      className="rounded-md px-1.5 py-0.5 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                                    >
                                      + 分组
                                    </button>
                                  </div>

                                  <div className="flex shrink-0 items-center gap-1.5">
                                    {!isActiveLoginStatus(effectiveSessions[acc.id]?.status) && (
                                      <Button
                                        variant="outline"
                                        size="sm"
                                        disabled={openingBrowserId === acc.id}
                                        title="以当前账号登录态进入平台创作后台查看或操作"
                                        onClick={() => void handleOpenBrowser(acc)}
                                      >
                                        {openingBrowserId === acc.id ? (
                                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                        ) : (
                                          <ExternalLink className="h-3.5 w-3.5" />
                                        )}
                                        进后台
                                      </Button>
                                    )}
                                    {renderPrimaryButton(acc)}
                                    {renderActionMenu(acc)}
                                  </div>
                                </div>
                              </div>
                            </CardContent>
                          </Card>
                        </motion.div>
                      );
                      })}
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
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.16 }}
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
              <div className="space-y-4">
                {groups.map((group) => {
                  const members = group.accounts ?? [];
                  return (
                    <motion.div key={group.id} layout>
                      <Card className="hover:border-foreground/20">
                        <CardHeader className="flex-row flex-wrap items-start justify-between gap-3 space-y-0 pb-3">
                          <div className="flex items-start gap-3">
                            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-border bg-surface-subtle text-foreground">
                              <FolderKanban className="h-5 w-5" />
                            </div>
                            <div>
                              <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                                {group.name}
                                <Badge variant="secondary">{members.length} 个账号</Badge>
                              </CardTitle>
                              {(() => {
                                const visibleExcludedPlatforms = group.excluded_platforms.filter((p) =>
                                  isPlatformSelectable(p, policies),
                                );
                                if (group.default_tags.length === 0 && visibleExcludedPlatforms.length === 0) {
                                  return null;
                                }
                                return (
                                  <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                                    {group.default_tags.length > 0 && (
                                      <span className="inline-flex items-center gap-1">
                                        <Tag className="h-3 w-3" />
                                        默认标签：{group.default_tags.join("、")}
                                      </span>
                                    )}
                                    {visibleExcludedPlatforms.length > 0 && (
                                      <span className="inline-flex items-center gap-1 text-amber-700 dark:text-amber-300">
                                        <AlertTriangle className="h-3 w-3" />
                                        按组发稿时跳过：
                                        {visibleExcludedPlatforms
                                          .map((p) => PLATFORM_LABELS[p] ?? p)
                                          .join("、")}
                                      </span>
                                    )}
                                  </div>
                                );
                              })()}
                            </div>
                          </div>

                          <div className="flex items-center gap-2">
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() => openManageGroupMembers(group)}
                            >
                              <UserPlus className="h-3.5 w-3.5" />
                              管理成员
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="text-muted-foreground hover:text-rose-600"
                              onClick={() => setDeletingGroup(group)}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                              删除分组
                            </Button>
                          </div>
                        </CardHeader>

                        <CardContent>
                          {members.length === 0 ? (
                            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-dashed border-border bg-surface-subtle/40 px-4 py-3 text-xs text-muted-foreground">
                              <span>这个分组还没有成员账号。</span>
                              <button
                                type="button"
                                onClick={() => openManageGroupMembers(group)}
                                className="font-medium text-foreground underline-offset-2 hover:underline"
                              >
                                现在添加
                              </button>
                            </div>
                          ) : (
                            <div className="flex flex-wrap gap-2">
                              {members.map((m) => {
                                const fullAcc = accountById.get(m.id);
                                const resolvedMember = {
                                  id: m.id,
                                  platform: m.platform,
                                  display_name: fullAcc?.display_name || getAccountDisplayName(m),
                                  health_status: fullAcc?.health_status ?? m.health_status,
                                  platform_avatar_url: fullAcc?.platform_avatar_url ?? m.platform_avatar_url,
                                };
                                return (
                                  <div
                                    key={m.id}
                                    className="inline-flex items-center gap-2 rounded-lg border border-border bg-surface-subtle/70 py-1.5 pl-2 pr-1.5 text-xs"
                                  >
                                    <AccountAvatar
                                      account={resolvedMember}
                                      size="sm"
                                      showPlatformBadge={false}
                                      showStatusDot
                                    />
                                    <span className="max-w-[140px] truncate font-medium text-foreground">
                                      {resolvedMember.display_name}
                                    </span>
                                    <span className="inline-flex items-center gap-1 text-[11px] text-muted-foreground">
                                      <PlatformIcon platform={m.platform} size="xs" />
                                      <span>{PLATFORM_LABELS[m.platform] ?? m.platform}</span>
                                    </span>
                                    <button
                                      type="button"
                                      title={`从「${group.name}」移出（不删除账号）`}
                                      onClick={() => handleRemoveMember(group, m.id, resolvedMember.display_name)}
                                      className="ml-0.5 rounded p-0.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                                    >
                                      <X className="h-3.5 w-3.5" />
                                    </button>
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
      </AnimatePresence>

      {/* Dialog: Add Account */}
      <AddAccountDialog
        open={showAddAccount}
        onClose={() => setShowAddAccount(false)}
        groups={groups}
        policies={policies}
        onLoginSessionUpdate={applySession}
        onCreated={(created, loginMessage, loginOk) => {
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
                : `已添加账号「${created.display_name}」，可随时点击「扫码登录」完成授权。`,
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
              placeholder="AI, 开源, 独立开发"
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

      {/* Dialog: Manage Group Members */}
      <Dialog
        open={managingGroup !== null}
        onClose={() => setManagingGroup(null)}
        title={managingGroup ? `管理「${managingGroup.name}」成员` : "管理成员"}
        description="勾选要纳入此分组的账号；系统自动去重，同一账号不会重复出现。"
      >
        <div className="space-y-3">
          {accounts.length === 0 ? (
            <p className="rounded-lg border border-dashed border-border px-3 py-5 text-center text-xs text-muted-foreground">
              还没有创作者账号，请先切换到「我的账号」添加。
            </p>
          ) : (
            <div className="max-h-64 space-y-1.5 overflow-y-auto">
              {accounts.map((acc) => {
                const selectable = isPlatformSelectable(acc.platform, policies);
                const checked = selectable && selectedMemberIds.includes(acc.id);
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
                      if (selectable) setSelectedMemberIds((prev) => toggleId(prev, acc.id));
                    }}
                    className={`flex w-full items-center justify-between rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                      !selectable
                        ? "cursor-not-allowed border-dashed border-border/70 bg-muted/40 text-muted-foreground opacity-55"
                        : checked
                          ? "border-primary bg-primary/5 text-foreground"
                          : "border-border hover:border-foreground/25"
                    }`}
                  >
                    <div className="flex min-w-0 items-center gap-2">
                      <AccountAvatar
                        account={acc}
                        size="sm"
                        showPlatformBadge={false}
                        showStatusDot
                      />
                      <span className="truncate font-medium">{acc.display_name}</span>
                      <Badge variant="outline" className="shrink-0 gap-1">
                        <PlatformIcon platform={acc.platform} size="xs" />
                        <span>{PLATFORM_LABELS[acc.platform] ?? acc.platform}</span>
                      </Badge>
                      {!selectable && (
                        <Badge variant="warning" className="shrink-0 px-1.5 py-0 text-[10px]">
                          不可选
                        </Badge>
                      )}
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
          <div className="flex items-center justify-between pt-2">
            <span className="text-[11px] text-muted-foreground">
              已选 {selectedMemberIds.length} 个账号
            </span>
            <div className="flex gap-2">
              <Button type="button" variant="outline" onClick={() => setManagingGroup(null)}>
                取消
              </Button>
              <Button type="button" onClick={handleSaveGroupMembers}>
                保存成员
              </Button>
            </div>
          </div>
        </div>
      </Dialog>

      {/* Dialog: Confirm Delete Group */}
      <Dialog
        open={deletingGroup !== null}
        onClose={() => setDeletingGroup(null)}
        title={deletingGroup ? `删除分组「${deletingGroup.name}」？` : "删除分组"}
        description="删除分组不会删除里面的任何账号，只是解除分组关系。"
      >
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="outline" onClick={() => setDeletingGroup(null)}>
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

      {/* Dialog: X OAuth 2.0 PKCE */}
      <Dialog
        open={xCredAccount !== null}
        onClose={() => setXCredAccount(null)}
        title={xCredAccount ? `「${xCredAccount.display_name}」X OAuth 2.0 授权` : "X OAuth 2.0 授权"}
        description="使用 X API v2 + OAuth 2.0 (PKCE + offline.access) 授权并自动续期，凭证仅保存在本机 0600 文件。"
        maxWidthClass="max-w-lg"
      >
        <div className="space-y-4">
          {xCredStatus && (
            <div className="rounded-lg border border-border bg-surface-subtle/50 px-3 py-2 text-xs text-muted-foreground">
              当前状态：
              <span className="font-medium text-foreground">
                {xCredStatus.configured ? "已授权" : "未授权"}
              </span>
              {xCredStatus.username ? ` · @${xCredStatus.username}` : ""}
              {xCredStatus.oauth2_client_id_masked ? ` · Client ID: ${xCredStatus.oauth2_client_id_masked}` : ""}
              {xCredStatus.has_oauth2_refresh_token ? " · 已开启自动续期" : ""}
            </div>
          )}
          <div className="rounded-lg border border-border/70 bg-muted/30 px-3 py-2 text-[11px] leading-relaxed text-muted-foreground">
            请先在 X Developer Portal 配置 Callback URI：
            <button
              type="button"
              onClick={() => {
                void navigator.clipboard?.writeText(xCredStatus?.callback_uri || "http://127.0.0.1:8787/callback");
                setXCopiedCallback(true);
                window.setTimeout(() => setXCopiedCallback(false), 1500);
              }}
              className="ml-1 inline-flex items-center gap-1 rounded border border-border bg-card px-1.5 py-0.5 font-mono text-[10px] text-foreground hover:border-foreground/30"
            >
              {xCredStatus?.callback_uri || "http://127.0.0.1:8787/callback"}
              <span>{xCopiedCallback ? "已复制" : "复制"}</span>
            </button>
          </div>
          <div className="grid gap-2.5 sm:grid-cols-2">
            <Input
              value={xOAuth2ClientId}
              onChange={(e) => setXOAuth2ClientId(e.target.value)}
              placeholder="Client ID (留空沿用已保存值)"
            />
            <Input
              type="password"
              value={xOAuth2ClientSecret}
              onChange={(e) => setXOAuth2ClientSecret(e.target.value)}
              placeholder="Client Secret (机密应用选填)"
            />
          </div>
          <div className="border-t border-border/60 pt-2">
            <button
              type="button"
              onClick={() => setXShowManualToken((v) => !v)}
              className="text-xs text-muted-foreground hover:text-foreground"
            >
              {xShowManualToken ? "收起手动 Token 输入" : "高级：手动粘贴已有 OAuth 2.0 Token"}
            </button>
            {xShowManualToken && (
              <div className="mt-2 grid gap-2">
                <Input
                  type="password"
                  value={xOAuth2Token}
                  onChange={(e) => setXOAuth2Token(e.target.value)}
                  placeholder="OAuth 2.0 Access Token (留空保留原值)"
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
          {xCredMessage && (
            <div className="rounded-lg border border-border bg-card px-3 py-2 text-xs text-foreground">
              {xCredMessage}
            </div>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            {xCredStatus?.configured ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={xCredBusy}
                onClick={() => void handleDeleteXCreds()}
              >
                清除凭证
              </Button>
            ) : (
              <span />
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                variant="ghost"
                disabled={xCredBusy}
                onClick={() => setXCredAccount(null)}
              >
                关闭
              </Button>
              {xShowManualToken && (
                <Button
                  type="button"
                  variant="outline"
                  disabled={xCredBusy}
                  onClick={() => void handleSaveXCreds()}
                >
                  保存并验证 Token
                </Button>
              )}
              <Button
                type="button"
                disabled={xCredBusy}
                onClick={() => void handleAuthorizeXOAuth2()}
              >
                {xCredBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <KeyRound className="h-3.5 w-3.5" />}
                {xCredBusy ? "等待授权..." : "浏览器一键授权"}
              </Button>
            </div>
          </div>
        </div>
      </Dialog>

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

      {/* Dialog: Account Login / Check Logs */}
      <Dialog
        open={accountLogTarget !== null}
        onClose={() => setAccountLogTarget(null)}
        title={accountLogTarget ? `登录与检测日志 · ${accountLogTarget.display_name}` : "登录与检测日志"}
        description="显示该账号最近 7 天内的登录、检测及异常记录，过期自动清理。"
        maxWidthClass="max-w-2xl"
      >
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] text-muted-foreground">
              共 {accountLogs.length} 条记录
            </span>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={accountLogs.length === 0}
                onClick={async () => {
                  const text = accountLogs
                    .map((entry) => {
                      const ts = new Date(entry.ts).toLocaleString("zh-CN", {
                        timeZone: "Asia/Shanghai",
                        hour12: false,
                      });
                      const msg = formatLogMessage(entry.message);
                      const detail = formatLogDetail(entry.detail);
                      const head = `[${ts}] [${entry.level.toUpperCase()}] [${entry.category}]${entry.error_code ? ` [${entry.error_code}]` : ""} ${msg}`;
                      return detail ? `${head}\n${detail}` : head;
                    })
                    .join("\n---\n");
                  await navigator.clipboard.writeText(text);
                  setAccountLogsCopied(true);
                  setTimeout(() => setAccountLogsCopied(false), 1600);
                }}
              >
                {accountLogsCopied ? (
                  <Check className="h-3.5 w-3.5 text-emerald-600" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {accountLogsCopied ? "已复制" : "复制日志"}
              </Button>
              {onOpenSystemLogs && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    const targetId = accountLogTarget?.id;
                    setAccountLogTarget(null);
                    onOpenSystemLogs(targetId);
                  }}
                >
                  <FileText className="h-3.5 w-3.5" />
                  前往运行日志
                </Button>
              )}
            </div>
          </div>
          <div className="max-h-[420px] space-y-2 overflow-y-auto pr-1 text-xs">
            {accountLogsLoading ? (
              <div className="py-8 text-center text-muted-foreground">正在加载日志...</div>
            ) : accountLogs.length === 0 ? (
              <div className="py-8 text-center text-muted-foreground">暂无该账号的登录或检测日志</div>
            ) : (
              accountLogs.map((entry) => {
                const isExpanded = expandedAccountLogIds.includes(entry.id);
                const levelVariant =
                  entry.level === "error"
                    ? "danger"
                    : entry.level === "warning"
                      ? "warning"
                      : "info";
                return (
                  <div
                    key={entry.id}
                    className="rounded-lg border border-border bg-surface-subtle/50 px-3 py-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant={levelVariant}>{entry.level.toUpperCase()}</Badge>
                        <Badge variant="outline">{entry.category}</Badge>
                        {entry.error_code && (
                          <Badge variant="secondary" className="font-mono text-[10px]">
                            {entry.error_code}
                          </Badge>
                        )}
                      </div>
                      <span className="text-[11px] text-muted-foreground tabular-nums">
                        {new Date(entry.ts).toLocaleString("zh-CN", {
                          timeZone: "Asia/Shanghai",
                          hour12: false,
                        })}
                      </span>
                    </div>
                    <div className="mt-1.5 whitespace-pre-wrap break-words text-foreground">
                      {formatLogMessage(entry.message)}
                    </div>
                    {entry.detail && (
                      <div className="mt-1.5">
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedAccountLogIds((prev) =>
                              prev.includes(entry.id)
                                ? prev.filter((id) => id !== entry.id)
                                : [...prev, entry.id],
                            )
                          }
                          className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground"
                        >
                          <ChevronDown
                            className={`h-3 w-3 transition-transform ${isExpanded ? "rotate-180" : ""}`}
                          />
                          {isExpanded ? "收起详情" : "展开详情"}
                        </button>
                        {isExpanded && (
                          <pre className="mt-1 max-h-52 overflow-auto whitespace-pre-wrap break-words rounded border border-border bg-background p-2 font-mono text-[10px] text-muted-foreground">
                            {formatLogDetail(entry.detail)}
                          </pre>
                        )}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </div>
      </Dialog>
    </div>
  );
}
