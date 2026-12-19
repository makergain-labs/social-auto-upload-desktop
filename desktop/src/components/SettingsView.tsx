import { useEffect, useState } from "react";
import {
  Bell,
  Check,
  Copy,
  Cpu,
  Download,
  HardDrive,
  KeyRound,
  Terminal,
  Trash2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  sauApi,
  type AIProvider,
  type EngineManifest,
  type NotificationSettings,
  type StorageSummary,
} from "@/lib/api";

const MCP_SNIPPET = `{
  "mcpServers": {
    "sau-desktop": {
      "command": "sau-mcp",
      "args": []
    }
  }
}`;

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function SettingsView({
  manifest,
  providers,
  onRefresh,
}: {
  manifest: EngineManifest | null;
  providers: AIProvider[];
  onRefresh: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const [name, setName] = useState("");
  const [model, setModel] = useState("gemini-2.5-flash");
  const [apiKey, setApiKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [storage, setStorage] = useState<StorageSummary | null>(null);
  const [notif, setNotif] = useState<NotificationSettings | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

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

  const handleCopy = async () => {
    await navigator.clipboard.writeText(MCP_SNIPPET);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  const handleAddProvider = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    try {
      const keychainRef = `sau_desktop_ai_${name.trim().toLowerCase().replace(/[^a-z0-9]/g, "_")}`;
      if (apiKey.trim()) {
        await sauApi.keychainSet(keychainRef, apiKey.trim());
      }
      await sauApi.upsertAIProvider({
        name: name.trim(),
        kind: "openai_compatible",
        model: model.trim(),
        keychain_ref: keychainRef,
        enabled: true,
      });
      setName("");
      setApiKey("");
      onRefresh();
    } finally {
      setSaving(false);
    }
  };

  const handlePrune = async () => {
    const res = await sauApi.pruneLogs(7);
    setNotice(
      `已清理 ${res.deleted_log_files} 个旧日志文件与 ${res.deleted_job_log_rows} 条过期日志（保留最近 ${res.retention_days} 天）。`,
    );
    await loadMeta();
  };

  const handleSaveNotif = async () => {
    if (!notif) return;
    const saved = await sauApi.saveNotificationSettings({
      desktop_enabled: notif.desktop_enabled,
      webhook_url: notif.webhook_url,
      webhook_kind: notif.webhook_kind,
      notify_on_complete: notif.notify_on_complete,
      notify_on_waiting_human: notif.notify_on_waiting_human,
      notify_on_unknown: notif.notify_on_unknown,
    });
    setNotif(saved);
    setNotice("通知设置已保存。");
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Agent 与设置</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          数据与日志位置、7 天自动清理与导出、投稿完成提醒、MCP 接入与 BYOK AI 密钥管理。
        </p>
      </div>

      {notice && (
        <div className="rounded-lg border border-border bg-card px-4 py-2.5 text-xs text-foreground">
          {notice}
        </div>
      )}

      {/* Storage & 7-day log center */}
      <Card>
        <CardHeader className="flex-row flex-wrap items-start justify-between gap-3 space-y-0">
          <div>
            <CardTitle className="flex items-center gap-2">
              <HardDrive className="h-4 w-4" />
              本地数据与日志中心
            </CardTitle>
            <CardDescription className="mt-1">
              所有登录态与台账均严格保存在本机目录；日志默认自动仅保留最近{" "}
              <strong className="text-foreground">{storage?.log_retention_days ?? 7} 天</strong>（保留投稿台账本身）。
            </CardDescription>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={handlePrune}>
              <Trash2 className="h-3.5 w-3.5" />
              清理 7 天前日志
            </Button>
            <Button
              size="sm"
              onClick={async () => {
                await sauApi.downloadLogsZip();
                setNotice("已导出脱敏日志压缩包 sau-desktop-logs.zip");
              }}
            >
              <Download className="h-3.5 w-3.5" />
              导出脱敏日志包 (.zip)
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-2 text-xs">
          {storage ? (
            <div className="grid gap-2 md:grid-cols-2">
              <div className="rounded-lg border border-border bg-surface-subtle/60 p-3">
                <div className="text-[11px] text-muted-foreground">SQLite 台账（WAL 单写者）</div>
                <div className="mt-1 truncate font-mono text-[11px]">{storage.db_path}</div>
                <div className="mt-1 text-[11px] text-muted-foreground">
                  占用 {formatBytes(storage.db_size_bytes)} · 任务日志 {storage.job_log_count} 条
                </div>
              </div>
              <div className="rounded-lg border border-border bg-surface-subtle/60 p-3">
                <div className="text-[11px] text-muted-foreground">每日滚动日志目录（0700）</div>
                <div className="mt-1 truncate font-mono text-[11px]">{storage.logs_dir}</div>
                <div className="mt-1 text-[11px] text-muted-foreground">
                  共 {storage.log_file_count} 个文件 · {formatBytes(storage.logs_size_bytes)}
                </div>
              </div>
              <div className="rounded-lg border border-border bg-surface-subtle/60 p-3">
                <div className="text-[11px] text-muted-foreground">账号隔离 Profile 目录（0700）</div>
                <div className="mt-1 truncate font-mono text-[11px]">{storage.profiles_dir}</div>
              </div>
              <div className="rounded-lg border border-border bg-surface-subtle/60 p-3">
                <div className="text-[11px] text-muted-foreground">浏览器自动化引擎状态</div>
                <div className="mt-1.5 flex items-center gap-2">
                  <Badge variant={storage.patchright_installed ? "success" : "warning"}>
                    patchright: {storage.patchright_installed ? "已就绪" : "未安装"}
                  </Badge>
                  <Badge variant={storage.upstream_sau_installed ? "success" : "secondary"}>
                    sau 引擎: {storage.upstream_sau_installed ? "已就绪" : "dry_run 演练态"}
                  </Badge>
                </div>
              </div>
            </div>
          ) : (
            <div className="text-muted-foreground">正在读取存储信息...</div>
          )}
        </CardContent>
      </Card>

      {/* Completion & Human-Action Notifications */}
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Bell className="h-4 w-4" />
            投稿完成与人工接力提醒
          </CardTitle>
          <CardDescription>支持本机系统通知及可选飞书 / 企微 / 通用 Webhook。</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {notif && (
            <>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <div className="flex items-center justify-between rounded-lg border border-border px-3 py-2 text-xs">
                  <span>系统桌面通知</span>
                  <Switch
                    checked={notif.desktop_enabled}
                    onCheckedChange={(v) => setNotif({ ...notif, desktop_enabled: v })}
                  />
                </div>
                <div className="flex items-center justify-between rounded-lg border border-border px-3 py-2 text-xs">
                  <span>投稿完成提醒</span>
                  <Switch
                    checked={notif.notify_on_complete}
                    onCheckedChange={(v) => setNotif({ ...notif, notify_on_complete: v })}
                  />
                </div>
                <div className="flex items-center justify-between rounded-lg border border-border px-3 py-2 text-xs">
                  <span>扫码/滑块提醒</span>
                  <Switch
                    checked={notif.notify_on_waiting_human}
                    onCheckedChange={(v) => setNotif({ ...notif, notify_on_waiting_human: v })}
                  />
                </div>
                <div className="flex items-center justify-between rounded-lg border border-border px-3 py-2 text-xs">
                  <span>unknown 核对提醒</span>
                  <Switch
                    checked={notif.notify_on_unknown}
                    onCheckedChange={(v) => setNotif({ ...notif, notify_on_unknown: v })}
                  />
                </div>
              </div>
              <div className="flex flex-wrap gap-2">
                <select
                  value={notif.webhook_kind}
                  onChange={(e) => setNotif({ ...notif, webhook_kind: e.target.value })}
                  className="h-9 rounded-md border border-input bg-background px-3 text-xs"
                >
                  <option value="generic">通用 JSON</option>
                  <option value="feishu">飞书机器人</option>
                  <option value="wecom">企业微信</option>
                </select>
                <Input
                  className="flex-1 min-w-[240px]"
                  value={notif.webhook_url}
                  onChange={(e) => setNotif({ ...notif, webhook_url: e.target.value })}
                  placeholder="可选 Webhook URL（https://...）"
                />
                <Button variant="outline" size="sm" onClick={handleSaveNotif}>
                  保存通知设置
                </Button>
                <Button
                  size="sm"
                  onClick={async () => {
                    await sauApi.testNotification();
                    setNotice("已触发测试通知。");
                  }}
                >
                  发送测试提醒
                </Button>
              </div>
            </>
          )}
        </CardContent>
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader className="flex-row items-center justify-between space-y-0">
            <div>
              <CardTitle className="flex items-center gap-2">
                <Terminal className="h-4 w-4" />
                MCP Server (stdio)
              </CardTitle>
              <CardDescription className="mt-1">零公网暴露面，自动代理到本地 Daemon。</CardDescription>
            </div>
            <Button variant="outline" size="sm" onClick={handleCopy}>
              {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
              {copied ? "已复制" : "复制配置"}
            </Button>
          </CardHeader>
          <CardContent>
            <pre className="overflow-x-auto rounded-lg border border-border bg-muted/60 p-3 font-mono text-xs leading-relaxed">
              {MCP_SNIPPET}
            </pre>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <KeyRound className="h-4 w-4" />
              BYOK AI 提供商（Keychain）
            </CardTitle>
            <CardDescription>密钥仅写入系统 Keychain，SQLite 仅保存引用名。</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <form onSubmit={handleAddProvider} className="space-y-2.5">
              <div className="grid grid-cols-2 gap-2">
                <Input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="名称（如 Gemini）"
                />
                <Input
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  placeholder="模型 ID"
                />
              </div>
              <div className="flex gap-2">
                <Input
                  type="password"
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder="API Key（写入系统 Keychain）"
                />
                <Button type="submit" size="sm" disabled={saving}>
                  保存
                </Button>
              </div>
            </form>
            {providers.length > 0 && (
              <div className="space-y-1.5">
                {providers.map((p) => (
                  <div
                    key={p.id}
                    className="flex items-center justify-between rounded-md border border-border px-3 py-1.5 text-xs"
                  >
                    <span className="font-medium">{p.name}</span>
                    <span className="font-mono text-[11px] text-muted-foreground">{p.model}</span>
                  </div>
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Cpu className="h-4 w-4" />
            引擎兼容清单（engine-manifest.json）
          </CardTitle>
          <CardDescription>
            适配层 v{manifest?.adapter_version ?? "0.1.0"} · 上游{" "}
            {manifest?.upstream_repo ?? "dreammis/social-auto-upload"}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="flex flex-wrap gap-2">
            {manifest &&
              Object.entries(manifest.platforms).map(([key, info]) => (
                <Badge key={key} variant={info.supported_in_v01 ? "outline" : "secondary"}>
                  {info.display_name} ({key})
                </Badge>
              ))}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
