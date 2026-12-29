import {
  KeyRound,
  Loader2,
  Trash2,
} from "lucide-react";
import { OfficialApiGuideBody, OfficialApiGuideTrigger } from "@/components/OfficialApiGuide";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import type {
  Account,
  ThreadsCredentialsStatus,
  XCredentialsStatus,
  YouTubeCredentialsStatus,
} from "@/lib/api";

interface XCredDialogProps {
  account: Account | null;
  onClose: () => void;
  status: XCredentialsStatus | null;
  clientId: string;
  onClientIdChange: (v: string) => void;
  clientSecret: string;
  onClientSecretChange: (v: string) => void;
  accessToken: string;
  onAccessTokenChange: (v: string) => void;
  refreshToken: string;
  onRefreshTokenChange: (v: string) => void;
  showManualToken: boolean;
  onToggleManualToken: () => void;
  copiedCallback: boolean;
  onCopiedCallback: (v: boolean) => void;
  message: string | null;
  busy: boolean;
  onDelete: () => void;
  onSaveManual: () => void;
  onAuthorize: () => void;
}

export function XOAuthCredentialsDialog({
  account,
  onClose,
  status,
  clientId,
  onClientIdChange,
  clientSecret,
  onClientSecretChange,
  accessToken,
  onAccessTokenChange,
  refreshToken,
  onRefreshTokenChange,
  showManualToken,
  onToggleManualToken,
  copiedCallback,
  onCopiedCallback,
  message,
  busy,
  onDelete,
  onSaveManual,
  onAuthorize,
}: XCredDialogProps) {
  return (
    <Dialog
      open={account !== null}
      onClose={onClose}
      title={account ? `「${account.display_name}」X OAuth 2.0 授权` : "X OAuth 2.0 授权"}
      description="使用 X API v2 + OAuth 2.0 (PKCE + offline.access) 授权并自动续期，凭证仅保存在本机 0600 文件。"
      maxWidthClass="max-w-lg"
    >
      <div className="space-y-4">
        {status && (
          <div className="rounded-lg border border-border bg-surface-subtle/50 px-3 py-2 text-xs text-muted-foreground">
            当前状态：
            <span className="font-medium text-foreground">{status.configured ? "已授权" : "未授权"}</span>
            {status.username ? ` · @${status.username}` : ""}
            {status.oauth2_client_id_masked ? ` · Client ID: ${status.oauth2_client_id_masked}` : ""}
            {status.has_oauth2_refresh_token ? " · 已开启自动续期" : ""}
          </div>
        )}
        <div className="rounded-lg border border-border/70 bg-muted/30 px-3 py-2 text-[11px] leading-relaxed text-muted-foreground">
          请先在 X Developer Portal 配置 Callback URI：
          <button
            type="button"
            onClick={() => {
              void navigator.clipboard?.writeText(status?.callback_uri || "http://127.0.0.1:8787/callback");
              onCopiedCallback(true);
              window.setTimeout(() => onCopiedCallback(false), 1500);
            }}
            className="ml-1 inline-flex items-center gap-1 rounded border border-border bg-card px-1.5 py-0.5 font-mono text-[10px] text-foreground hover:border-foreground/30"
          >
            {status?.callback_uri || "http://127.0.0.1:8787/callback"}
            <span>{copiedCallback ? "已复制" : "复制"}</span>
          </button>
        </div>
        <div className="grid gap-2.5 sm:grid-cols-2">
          <Input
            value={clientId}
            onChange={(e) => onClientIdChange(e.target.value)}
            placeholder="Client ID (留空沿用已保存值)"
          />
          <Input
            type="password"
            value={clientSecret}
            onChange={(e) => onClientSecretChange(e.target.value)}
            placeholder="Client Secret (机密应用选填)"
          />
        </div>
        <div className="border-t border-border/60 pt-2">
          <button
            type="button"
            onClick={onToggleManualToken}
            className="text-xs text-muted-foreground hover:text-foreground"
          >
            {showManualToken ? "收起手动 Token 输入" : "高级：手动粘贴已有 OAuth 2.0 Token"}
          </button>
          {showManualToken && (
            <div className="mt-2 grid gap-2">
              <Input
                type="password"
                value={accessToken}
                onChange={(e) => onAccessTokenChange(e.target.value)}
                placeholder="OAuth 2.0 Access Token (留空保留原值)"
              />
              <Input
                type="password"
                value={refreshToken}
                onChange={(e) => onRefreshTokenChange(e.target.value)}
                placeholder="Refresh Token（可选，配合 Client ID 自动续期）"
              />
            </div>
          )}
        </div>
        {message && (
          <div className="rounded-lg border border-border bg-card px-3 py-2 text-xs text-foreground">
            {message}
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          {status?.configured ? (
            <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onDelete}>
              <Trash2 className="h-3.5 w-3.5" />
              清除凭证
            </Button>
          ) : (
            <span />
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" variant="ghost" disabled={busy} onClick={onClose}>
              关闭
            </Button>
            {showManualToken && (
              <Button type="button" variant="outline" disabled={busy} onClick={onSaveManual}>
                保存并验证 Token
              </Button>
            )}
            <Button type="button" disabled={busy} onClick={onAuthorize}>
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <KeyRound className="h-3.5 w-3.5" />}
              {busy ? "等待授权..." : "浏览器一键授权"}
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  );
}

interface YouTubeCredDialogProps {
  account: Account | null;
  onClose: () => void;
  status: YouTubeCredentialsStatus | null;
  clientId: string;
  onClientIdChange: (v: string) => void;
  clientSecret: string;
  onClientSecretChange: (v: string) => void;
  clientSecretJson: string;
  onClientSecretJsonChange: (v: string) => void;
  accessToken: string;
  onAccessTokenChange: (v: string) => void;
  refreshToken: string;
  onRefreshTokenChange: (v: string) => void;
  showJsonInput: boolean;
  onToggleJsonInput: () => void;
  showManualToken: boolean;
  onToggleManualToken: () => void;
  showGuide: boolean;
  onToggleGuide: () => void;
  copiedCallback: boolean;
  onCopiedCallback: (v: boolean) => void;
  message: string | null;
  busy: boolean;
  extractGoogleSecret: (raw: string) => { clientId: string; clientSecret: string } | null;
  onDelete: () => void;
  onSaveManual: () => void;
  onAuthorize: () => void;
}

export function YouTubeCredentialsDialog({
  account,
  onClose,
  status,
  clientId,
  onClientIdChange,
  clientSecret,
  onClientSecretChange,
  clientSecretJson,
  onClientSecretJsonChange,
  accessToken,
  onAccessTokenChange,
  refreshToken,
  onRefreshTokenChange,
  showJsonInput,
  onToggleJsonInput,
  showManualToken,
  onToggleManualToken,
  showGuide,
  onToggleGuide,
  copiedCallback,
  onCopiedCallback,
  message,
  busy,
  extractGoogleSecret,
  onDelete,
  onSaveManual,
  onAuthorize,
}: YouTubeCredDialogProps) {
  return (
    <Dialog
      open={account !== null}
      onClose={onClose}
      title={account ? `「${account.display_name}」YouTube API 授权` : "YouTube API 授权"}
      description="凭据仅存本机 0600 文件，原有浏览器登录仍保留。"
      maxWidthClass="max-w-lg"
    >
      <div className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-surface-subtle/50 px-2.5 py-1.5 text-[11px] text-muted-foreground">
          <div className="min-w-0 truncate">
            <span className="font-medium text-foreground">
              {status?.configured ? "已接入 API" : "未接入 API"}
            </span>
            {status?.browser_configured ? " · 已保留浏览器" : ""}
            {status?.channel_title ? ` · ${status.channel_title}` : ""}
            {status?.has_refresh_token ? " · 自动续期" : ""}
          </div>
          <div className="flex items-center gap-1">
            <button
              type="button"
              title={`复制 Web 应用回调地址：${status?.callback_uri || "http://127.0.0.1:8788/callback"}`}
              onClick={() => {
                void navigator.clipboard?.writeText(status?.callback_uri || "http://127.0.0.1:8788/callback");
                onCopiedCallback(true);
                window.setTimeout(() => onCopiedCallback(false), 1500);
              }}
              className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-1.5 py-0.5 text-[10px] text-muted-foreground hover:text-foreground"
            >
              {copiedCallback ? "已复制回调" : "回调地址"}
            </button>
            <OfficialApiGuideTrigger open={showGuide} onToggle={onToggleGuide} />
          </div>
        </div>
        {showGuide && <OfficialApiGuideBody platform="youtube" />}
        <div className="grid gap-2 sm:grid-cols-2">
          <Input
            className="h-8 text-xs"
            value={clientId}
            onChange={(e) => {
              const val = e.target.value;
              const parsed = extractGoogleSecret(val);
              if (parsed) {
                onClientIdChange(parsed.clientId);
                if (parsed.clientSecret) onClientSecretChange(parsed.clientSecret);
                onClientSecretJsonChange(val);
                return;
              }
              onClientIdChange(val);
            }}
            placeholder="Client ID（或直接粘贴 JSON）"
          />
          <Input
            className="h-8 text-xs"
            type="password"
            value={clientSecret}
            onChange={(e) => onClientSecretChange(e.target.value)}
            placeholder="Client Secret（留空沿用已存值）"
          />
        </div>
        {showJsonInput && (
          <textarea
            value={clientSecretJson}
            onChange={(e) => {
              const val = e.target.value;
              onClientSecretJsonChange(val);
              const parsed = extractGoogleSecret(val);
              if (parsed) {
                onClientIdChange(parsed.clientId);
                if (parsed.clientSecret) onClientSecretChange(parsed.clientSecret);
              }
            }}
            rows={2}
            placeholder="粘贴 Google Cloud 下载的 client_secret_*.json"
            className="w-full rounded-lg border border-border bg-card px-2.5 py-1.5 font-mono text-[11px] text-foreground placeholder:text-muted-foreground/70 focus:outline-none focus:ring-1 focus:ring-primary"
          />
        )}
        {showManualToken && (
          <div className="grid gap-2 sm:grid-cols-2">
            <Input
              className="h-8 text-xs"
              type="password"
              value={accessToken}
              onChange={(e) => onAccessTokenChange(e.target.value)}
              placeholder="Access Token（选填）"
            />
            <Input
              className="h-8 text-xs"
              type="password"
              value={refreshToken}
              onChange={(e) => onRefreshTokenChange(e.target.value)}
              placeholder="Refresh Token（自动续期）"
            />
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
          <span>免费 · 支持定时与断点续传</span>
          <div className="flex items-center gap-2">
            <button type="button" onClick={onToggleJsonInput} className="hover:text-foreground">
              {showJsonInput ? "收起 JSON" : "粘贴 JSON"}
            </button>
            <span className="text-border">·</span>
            <button type="button" onClick={onToggleManualToken} className="hover:text-foreground">
              {showManualToken ? "收起 Token" : "手动 Token"}
            </button>
          </div>
        </div>
        {message && (
          <div className="rounded-lg border border-border bg-card px-2.5 py-1.5 text-xs text-foreground">
            {message}
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          {status?.configured ? (
            <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onDelete}>
              <Trash2 className="h-3.5 w-3.5" />
              清除 API 凭据
            </Button>
          ) : (
            <span />
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" variant="ghost" disabled={busy} onClick={onClose}>
              关闭
            </Button>
            {showManualToken && (
              <Button type="button" variant="outline" disabled={busy} onClick={onSaveManual}>
                保存并验证
              </Button>
            )}
            <Button type="button" disabled={busy} onClick={onAuthorize}>
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <KeyRound className="h-3.5 w-3.5" />}
              {busy ? "等待授权..." : "浏览器一键授权"}
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  );
}

interface ThreadsCredDialogProps {
  account: Account | null;
  onClose: () => void;
  status: ThreadsCredentialsStatus | null;
  accessToken: string;
  onAccessTokenChange: (v: string) => void;
  mediaBaseUrl: string;
  onMediaBaseUrlChange: (v: string) => void;
  appId: string;
  onAppIdChange: (v: string) => void;
  appSecret: string;
  onAppSecretChange: (v: string) => void;
  redirectUri: string;
  onRedirectUriChange: (v: string) => void;
  code: string;
  onCodeChange: (v: string) => void;
  showOAuthExchange: boolean;
  onToggleOAuthExchange: () => void;
  showGuide: boolean;
  onToggleGuide: () => void;
  message: string | null;
  busy: boolean;
  onDelete: () => void;
  onExchangeOAuth: () => void;
  onSave: () => void;
}

export function ThreadsCredentialsDialog({
  account,
  onClose,
  status,
  accessToken,
  onAccessTokenChange,
  mediaBaseUrl,
  onMediaBaseUrlChange,
  appId,
  onAppIdChange,
  appSecret,
  onAppSecretChange,
  redirectUri,
  onRedirectUriChange,
  code,
  onCodeChange,
  showOAuthExchange,
  onToggleOAuthExchange,
  showGuide,
  onToggleGuide,
  message,
  busy,
  onDelete,
  onExchangeOAuth,
  onSave,
}: ThreadsCredDialogProps) {
  return (
    <Dialog
      open={account !== null}
      onClose={onClose}
      title={account ? `「${account.display_name}」Threads API 授权` : "Threads API 授权"}
      description="凭据仅存本机 0600 文件，原有浏览器登录仍保留。"
      maxWidthClass="max-w-lg"
    >
      <div className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-surface-subtle/50 px-2.5 py-1.5 text-[11px] text-muted-foreground">
          <div className="min-w-0 truncate">
            <span className="font-medium text-foreground">
              {status?.configured ? "已接入 API" : "未接入 API"}
            </span>
            {status?.browser_configured ? " · 已保留浏览器" : ""}
            {status?.username ? ` · @${status.username}` : ""}
            {status?.media_base_url ? " · 已设前缀" : ""}
          </div>
          <OfficialApiGuideTrigger open={showGuide} onToggle={onToggleGuide} />
        </div>
        {showGuide && <OfficialApiGuideBody platform="threads" />}
        <div className="grid gap-2 sm:grid-cols-[1.3fr_1fr]">
          <Input
            className="h-8 text-xs"
            type="password"
            value={accessToken}
            onChange={(e) => onAccessTokenChange(e.target.value)}
            placeholder="User Access Token（留空沿用）"
          />
          <Input
            className="h-8 text-xs"
            value={mediaBaseUrl}
            onChange={(e) => onMediaBaseUrlChange(e.target.value)}
            placeholder="公网媒体前缀（选填）"
          />
        </div>
        {showOAuthExchange && (
          <div className="grid gap-2 sm:grid-cols-2">
            <Input
              className="h-8 text-xs"
              value={appId}
              onChange={(e) => onAppIdChange(e.target.value)}
              placeholder="Threads App ID"
            />
            <Input
              className="h-8 text-xs"
              type="password"
              value={appSecret}
              onChange={(e) => onAppSecretChange(e.target.value)}
              placeholder="Threads App Secret"
            />
            <Input
              className="h-8 text-xs"
              value={redirectUri}
              onChange={(e) => onRedirectUriChange(e.target.value)}
              placeholder="HTTPS Redirect URI"
            />
            <Input
              className="h-8 text-xs"
              value={code}
              onChange={(e) => onCodeChange(e.target.value)}
              placeholder="回调 code 参数"
            />
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
          <span>本地视频未配前缀时自动回退浏览器</span>
          <button type="button" onClick={onToggleOAuthExchange} className="hover:text-foreground">
            {showOAuthExchange ? "收起 OAuth 换取" : "OAuth 换取 Token ▾"}
          </button>
        </div>
        {message && (
          <div className="rounded-lg border border-border bg-card px-2.5 py-1.5 text-xs text-foreground">
            {message}
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          {status?.configured ? (
            <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onDelete}>
              <Trash2 className="h-3.5 w-3.5" />
              清除 API 凭据
            </Button>
          ) : (
            <span />
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" variant="ghost" disabled={busy} onClick={onClose}>
              关闭
            </Button>
            {showOAuthExchange && (
              <Button
                type="button"
                variant="outline"
                disabled={busy || !code.trim() || !redirectUri.trim()}
                onClick={onExchangeOAuth}
              >
                换取长期 Token
              </Button>
            )}
            <Button type="button" disabled={busy} onClick={onSave}>
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <KeyRound className="h-3.5 w-3.5" />}
              {busy ? "验证中..." : accessToken.trim() ? "保存并验证" : "保存配置"}
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  );
}
