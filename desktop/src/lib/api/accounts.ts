/** Domain API client module: accounts. */

import { apiRequest } from "./http";
import {
  getAccountDisplayName,
  type Account,
  type AccountGroup,
  type AccountMoveExportResult,
  type AccountMoveImportResult,
  type BrowserListResponse,
  type LoginImportApplyResult,
  type LoginImportState,
  type LoginSessionInfo,
  type OpenBrowserItem,
  type ThreadsCredentialsStatus,
  type ThreadsCredentialsUpdateRequest,
  type XCredentialsStatus,
  type XCredentialsUpdateRequest,
  type YouTubeCredentialsStatus,
  type YouTubeCredentialsUpdateRequest,
} from "./types";

function normalizeGroup(group: AccountGroup): AccountGroup {
  return {
    ...group,
    accounts: (group.accounts ?? []).map((m) => ({
      ...m,
      display_name: getAccountDisplayName(m),
    })),
  };
}

export const accountsApi = {
  browsers: () => apiRequest<BrowserListResponse>("/api/v1/system/browsers"),
  setCustomBrowserPath: (path: string | null) =>
    apiRequest<BrowserListResponse>("/api/v1/system/browsers/custom-path", {
      method: "PUT",
      body: JSON.stringify({ path }),
    }),
  listGroups: () =>
    apiRequest<AccountGroup[]>("/api/v1/account-groups").then((list) =>
      list.map(normalizeGroup),
    ),
  createGroup: (body: {
    name: string;
    default_tags: string[];
    default_ai_declaration: boolean;
    excluded_platforms?: string[];
    account_ids?: string[];
  }) =>
    apiRequest<AccountGroup>("/api/v1/account-groups", {
      method: "POST",
      body: JSON.stringify(body),
    }).then(normalizeGroup),
  setGroupMembers: (groupId: string, account_ids: string[]) =>
    apiRequest<AccountGroup>(`/api/v1/account-groups/${groupId}/members`, {
      method: "PUT",
      body: JSON.stringify({ account_ids }),
    }).then(normalizeGroup),
  removeGroupMember: (groupId: string, accountId: string) =>
    apiRequest<AccountGroup>(`/api/v1/account-groups/${groupId}/members/${accountId}`, {
      method: "DELETE",
    }).then(normalizeGroup),
  deleteGroup: (id: string) =>
    apiRequest<{ deleted: boolean }>(`/api/v1/account-groups/${id}`, { method: "DELETE" }),
  listAccounts: () =>
    apiRequest<Account[]>("/api/v1/accounts").then((list) =>
      list.map((acc) => ({
        ...acc,
        display_name: getAccountDisplayName(acc),
      })),
    ),
  createAccount: (body: {
    platform: string;
    display_name: string;
    group_id?: string | null;
    group_ids?: string[];
    proxy_url?: string | null;
    notes?: string;
  }) =>
    apiRequest<Account>("/api/v1/accounts", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateAccount: (
    id: string,
    body: {
      display_name?: string;
      group_id?: string | null;
      group_ids?: string[];
      proxy_url?: string | null;
      clear_proxy?: boolean;
      notes?: string;
    },
  ) =>
    apiRequest<Account>(`/api/v1/accounts/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  clearAccountSession: (accountId: string) =>
    apiRequest<{ account: Account; removed_files: string[]; message: string }>(
      `/api/v1/accounts/${accountId}/clear-session`,
      { method: "POST" },
    ),
  listOpenBrowsers: () => apiRequest<OpenBrowserItem[]>("/api/v1/accounts/open-browsers"),
  openAccountBrowserExternal: (accountId: string, url?: string) =>
    apiRequest<{
      account_id: string;
      platform: string;
      display_name?: string;
      ok: boolean;
      already_open: boolean;
      url: string;
      pid?: number | null;
      message: string;
    }>(`/api/v1/accounts/${accountId}/open-browser`, {
      method: "POST",
      body: JSON.stringify(url ? { url } : {}),
    }),
  openAccountBrowser: (accountId: string, url?: string) =>
    apiRequest<{
      account_id: string;
      platform: string;
      display_name?: string;
      ok: boolean;
      already_open: boolean;
      url: string;
      pid?: number | null;
      message: string;
    }>(`/api/v1/accounts/${accountId}/open-browser`, {
      method: "POST",
      body: JSON.stringify(url ? { url } : {}),
    }),
  focusAccountBrowser: (accountId: string) =>
    apiRequest<{
      ok: boolean;
      focused: boolean;
      account_id: string;
      platform: string;
      display_name?: string;
      message: string;
    }>(`/api/v1/accounts/${accountId}/open-browser/focus`, { method: "POST" }),
  refreshAccountBrowser: (accountId: string, url?: string) =>
    apiRequest<{
      ok: boolean;
      refreshed: boolean;
      account_id: string;
      platform: string;
      display_name?: string;
      url: string;
      pid?: number | null;
      message: string;
    }>(`/api/v1/accounts/${accountId}/open-browser/refresh`, {
      method: "POST",
      body: JSON.stringify(url ? { url } : {}),
    }),
  closeAccountBrowser: (accountId: string) =>
    apiRequest<{
      ok: boolean;
      closed: boolean;
      already_closed?: boolean;
      account_id: string;
      message: string;
    }>(`/api/v1/accounts/${accountId}/open-browser/close`, { method: "POST" }),
  closeAllAccountBrowsers: () =>
    apiRequest<{
      ok: boolean;
      closed_count: number;
      closed_account_ids: string[];
      message: string;
    }>("/api/v1/accounts/open-browsers/close-all", { method: "POST" }),
  getXCredentials: (accountId: string) =>
    apiRequest<XCredentialsStatus>(`/api/v1/accounts/${accountId}/x-credentials`),
  saveXCredentials: (accountId: string, body: XCredentialsUpdateRequest) =>
    apiRequest<XCredentialsStatus>(`/api/v1/accounts/${accountId}/x-credentials`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  authorizeXOAuth2: (
    accountId: string,
    body?: {
      oauth2_client_id?: string | null;
      oauth2_client_secret?: string | null;
      port?: number;
    },
  ) =>
    apiRequest<XCredentialsStatus>(`/api/v1/accounts/${accountId}/x-oauth2/authorize`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  deleteXCredentials: (accountId: string) =>
    apiRequest<XCredentialsStatus>(`/api/v1/accounts/${accountId}/x-credentials`, {
      method: "DELETE",
    }),
  getYouTubeCredentials: (accountId: string) =>
    apiRequest<YouTubeCredentialsStatus>(`/api/v1/accounts/${accountId}/youtube-credentials`),
  saveYouTubeCredentials: (accountId: string, body: YouTubeCredentialsUpdateRequest) =>
    apiRequest<YouTubeCredentialsStatus>(`/api/v1/accounts/${accountId}/youtube-credentials`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  authorizeYouTubeOAuth2: (
    accountId: string,
    body?: {
      client_id?: string | null;
      client_secret?: string | null;
      client_secret_json?: string | null;
      port?: number;
    },
  ) =>
    apiRequest<YouTubeCredentialsStatus>(`/api/v1/accounts/${accountId}/youtube-oauth2/authorize`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  deleteYouTubeCredentials: (accountId: string) =>
    apiRequest<YouTubeCredentialsStatus>(`/api/v1/accounts/${accountId}/youtube-credentials`, {
      method: "DELETE",
    }),
  getThreadsCredentials: (accountId: string) =>
    apiRequest<ThreadsCredentialsStatus>(`/api/v1/accounts/${accountId}/threads-credentials`),
  saveThreadsCredentials: (accountId: string, body: ThreadsCredentialsUpdateRequest) =>
    apiRequest<ThreadsCredentialsStatus>(`/api/v1/accounts/${accountId}/threads-credentials`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  exchangeThreadsOAuth: (
    accountId: string,
    body: {
      app_id?: string | null;
      app_secret?: string | null;
      code: string;
      redirect_uri: string;
      media_base_url?: string | null;
    },
  ) =>
    apiRequest<ThreadsCredentialsStatus>(`/api/v1/accounts/${accountId}/threads-oauth/exchange`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  deleteThreadsCredentials: (accountId: string) =>
    apiRequest<ThreadsCredentialsStatus>(`/api/v1/accounts/${accountId}/threads-credentials`, {
      method: "DELETE",
    }),
  verifyAccountIdentity: (
    accountId: string,
    body?: {
      platform_nickname?: string | null;
      platform_uid?: string | null;
      platform_avatar_url?: string | null;
      source?: string | null;
    },
  ) =>
    apiRequest<{
      account: Account;
      extracted: {
        platform_uid: string | null;
        platform_nickname: string | null;
        platform_avatar_url: string | null;
      };
      message: string;
    }>(`/api/v1/accounts/${accountId}/verify-identity`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  setAccountGroups: (accountId: string, group_ids: string[]) =>
    apiRequest<Account>(`/api/v1/accounts/${accountId}/groups`, {
      method: "PUT",
      body: JSON.stringify({ group_ids }),
    }),
  deleteAccount: (id: string) =>
    apiRequest<{ deleted: boolean }>(`/api/v1/accounts/${id}`, { method: "DELETE" }),
  startLoginImport: () => apiRequest<LoginImportState>("/api/v1/login-import/start", { method: "POST" }),
  getLoginImport: () => apiRequest<LoginImportState>("/api/v1/login-import"),
  stopLoginImport: () => apiRequest<{ ok: boolean }>("/api/v1/login-import", { method: "DELETE" }),
  pasteLoginImport: (body: { text: string; platform: string | null }) =>
    apiRequest<LoginImportState>("/api/v1/login-import/paste", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  openLoginExtensionFolder: () =>
    apiRequest<{ ok: boolean; path: string }>("/api/v1/login-import/extension", { method: "POST" }),
  applyLoginImport: (body: { inbox_id: string; platform: string; account_id: string | null }) =>
    apiRequest<LoginImportApplyResult>("/api/v1/login-import/apply", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  exportAccountMove: (body: { password: string; directory: string }) =>
    apiRequest<AccountMoveExportResult>("/api/v1/account-move/export", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  importAccountMove: (body: { password: string; path: string }) =>
    apiRequest<AccountMoveImportResult>("/api/v1/account-move/import", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  checkAccount: (id: string, online = false) =>
    apiRequest<{ ok: boolean; health_status: string; message: string }>(
      `/api/v1/accounts/${id}/check${online ? "?online=true" : ""}`,
      { method: "POST" },
    ),
  /** 不同平台同时查，同一个平台一个一个查；进度走 accounts_check_progress 事件。 */
  checkAccounts: (accountIds: string[]) =>
    apiRequest<{
      items: Array<{
        account_id: string;
        ok: boolean;
        health_status: string;
        message: string;
        inconclusive: boolean;
      }>;
    }>("/api/v1/accounts/check-many", {
      method: "POST",
      body: JSON.stringify({ account_ids: accountIds }),
    }),
  loginAccount: (id: string) =>
    apiRequest<{ ok: boolean; health_status: string; message: string }>(
      `/api/v1/accounts/${id}/login`,
      { method: "POST" },
    ),
  startAccountLogin: (
    id: string,
    timeoutSeconds = 1200,
    loginMode?: "auto" | "terminal_fallback",
  ) =>
    apiRequest<LoginSessionInfo>(`/api/v1/accounts/${id}/login/start`, {
      method: "POST",
      body: JSON.stringify({
        timeout_seconds: timeoutSeconds,
        ...(loginMode ? { login_mode: loginMode } : {}),
      }),
    }),
  getAccountLoginStatus: (id: string) =>
    apiRequest<LoginSessionInfo>(`/api/v1/accounts/${id}/login/status`),
  listLoginSessions: () => apiRequest<LoginSessionInfo[]>("/api/v1/accounts/login-sessions"),
  focusAccountLogin: (id: string) =>
    apiRequest<{ ok: boolean; focused: boolean; message: string }>(
      `/api/v1/accounts/${id}/login/focus`,
      { method: "POST" },
    ),
  completeAccountLogin: (id: string, sessionId?: string) =>
    apiRequest<LoginSessionInfo>(`/api/v1/accounts/${id}/login/complete`, {
      method: "POST",
      body: JSON.stringify(sessionId ? { session_id: sessionId } : {}),
    }),
  cancelAccountLogin: (id: string, sessionId?: string) =>
    apiRequest<LoginSessionInfo>(`/api/v1/accounts/${id}/login/cancel`, {
      method: "POST",
      body: JSON.stringify(sessionId ? { session_id: sessionId } : {}),
    }),
};
