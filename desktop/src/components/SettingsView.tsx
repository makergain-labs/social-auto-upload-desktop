import { useEffect, useState } from "react";
import {
  Bell,
  Check,
  Copy,
  Cpu,
  Download,
  HardDrive,
  KeyRound,
  Plus,
  Send,
  ShieldCheck,
  Terminal,
  Trash2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { TabsBar } from "@/components/ui/tabs";
import { DISCLAIMER_ITEMS } from "@/components/DisclaimerDialog";
import {
  PLATFORM_CATALOG,
  sauApi,
  type AIProvider,
  type EngineManifest,
  type NotificationSettings,
  type StorageSummary,
  type WebhookTarget,
} from "@/lib/api";

const WEBHOOK_KIND_META: Record<
  string,
  { label: string; badge: "info" | "success" | "warning" | "secondary" | "outline" }
> = {
  feishu: { label: "飞书机器人", badge: "info" },
  wecom: { label: "企业微信", badge: "success" },
  dingtalk: { label: "钉钉机器人", badge: "info" },
  discord: { label: "Discord", badge: "secondary" },
  slack: { label: "Slack", badge: "warning" },
  bark: { label: "Bark", badge: "warning" },
  serverchan: { label: "Server酱", badge: "secondary" },
  generic: { label: "通用 Webhook", badge: "outline" },
};

function detectWebhookKindClient(rawUrl: string): string {
  const trimmed = rawUrl.trim();
  if (!trimmed) return "generic";
  try {
    const parsed = new URL(trimmed);
    const host = parsed.hostname.toLowerCase();
    const path = parsed.pathname.toLowerCase();
    if (
      host === "open.feishu.cn" ||
      host === "open.larksuite.com" ||
      `${host}${path}`.includes("feishu.cn/open-apis/bot") ||
      `${host}${path}`.includes("larksuite.com/open-apis/bot")
    ) {
      return "feishu";
    }
    if (host === "qyapi.weixin.qq.com" && path.includes("/cgi-bin/webhook/send")) return "wecom";
    if (host === "oapi.dingtalk.com" && path.includes("/robot/send")) return "dingtalk";
    if (
      (host === "discord.com" ||
        host === "discordapp.com" ||
        host === "canary.discord.com" ||
        host === "ptb.discord.com") &&
      path.includes("/api/webhooks/")
    ) {
      return "discord";
    }
    if (host === "hooks.slack.com" && path.includes("/services/")) return "slack";
    if (host === "api.day.app" || host.includes("bark") || path.includes("/bark/")) return "bark";
    if (host === "sctapi.ftqq.com" || host === "push.ft07.com" || host.endsWith(".ftqq.com")) {
      return "serverchan";
    }
  } catch {
    return "generic";
  }
  return "generic";
}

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
  onOpenLogsCenter,
}: {
  manifest: EngineManifest | null;
  providers: AIProvider[];
  onRefresh: () => void;
  onOpenLogsCenter?: () => void;
}) {
  const [tab, setTab] = useState("general");
  const [copied, setCopied] = useState(false);
  const [name, setName] = useState("");
  const [model, setModel] = useState("gemini-2.5-flash");
  const [apiKey, setApiKey] = useState("");
  const [saving, setSaving] = useState(false);
  const [storage, setStorage] = useState<StorageSummary | null>(null);
  const [notif, setNotif] = useState<NotificationSettings | null>(null);
  const [newWebhookName, setNewWebhookName] = useState("");
  const [newWebhookUrl, setNewWebhookUrl] = useState("");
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
      `已清理 ${res.deleted_log_files} 个旧日志文件与 ${res.deleted_job_log_rows} 条过期记录（仅保留最近 ${res.retention_days} 天）。`,
    );
    await loadMeta();
  };

  const handleSaveNotif = async (nextState?: NotificationSettings) => {
    const target = nextState ?? notif;
    if (!target) return;
    const saved = await sauApi.saveNotificationSettings({
      desktop_enabled: target.desktop_enabled,
      webhook_url: target.webhooks.find((w) => w.enabled)?.url ?? "",
      webhook_kind: target.webhooks.find((w) => w.enabled)?.kind ?? "generic",
      webhooks: target.webhooks,
      notify_on_complete: true,
      notify_on_waiting_human: true,
      notify_on_unknown: true,
    });
    setNotif(saved);
    setNotice("提醒设置已保存。");
  };

  const handleAddWebhook = async () => {
    if (!notif) return;
    const url = newWebhookUrl.trim();
    if (!url) return;
    if (!/^https?:\/\//i.test(url)) {
      setNotice("通知地址必须以 http:// 或 https:// 开头。");
      return;
    }
    const kind = detectWebhookKindClient(url);
    const entry: WebhookTarget = {
      id: `wh_${Date.now().toString(36)}_${Math.random().toString(16).slice(2, 6)}`,
      name: newWebhookName.trim(),
      url,
      kind,
      enabled: true,
    };
    const next: NotificationSettings = {
      ...notif,
      webhooks: [...(notif.webhooks ?? []), entry],
    };
    setNewWebhookName("");
    setNewWebhookUrl("");
    setNotif(next);
    await handleSaveNotif(next);
    setNotice(`已添加 ${WEBHOOK_KIND_META[kind]?.label ?? kind} 通知通道并保存。`);
  };

  const handleToggleWebhook = async (id: string, enabled: boolean) => {
    if (!notif) return;
    const next: NotificationSettings = {
      ...notif,
      webhooks: notif.webhooks.map((w) => (w.id === id ? { ...w, enabled } : w)),
    };
    setNotif(next);
    await handleSaveNotif(next);
  };

  const handleDeleteWebhook = async (id: string) => {
    if (!notif) return;
    const next: NotificationSettings = {
      ...notif,
      webhooks: notif.webhooks.filter((w) => w.id !== id),
    };
    setNotif(next);
    await handleSaveNotif(next);
    setNotice("已移除该通知地址。");
  };

  const domesticList = PLATFORM_CATALOG.filter((p) => p.region === "domestic");
  const overseasList = PLATFORM_CATALOG.filter((p) => p.region === "overseas");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">设置</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            管理通知提醒、本地数据与 7 天日志保留、免责声明以及高级接入选项。
          </p>
        </div>
        <TabsBar
          layoutId="settings-section-tab"
          value={tab}
          onChange={setTab}
          options={[
            { value: "general", label: "常规与提醒" },
            { value: "legal", label: "隐私与免责声明" },
            { value: "developer", label: "开发者与 AI 接入" },
          ]}
        />
      </div>

      {notice && (
        <div className="rounded-lg border border-border bg-card px-4 py-2.5 text-xs text-foreground">
          {notice}
        </div>
      )}

      {tab === "general" && (
        <div className="space-y-6">
          {/* Storage & 7-day log center */}
          <Card>
            <CardHeader className="flex-row flex-wrap items-start justify-between gap-3 space-y-0">
              <div>
                <CardTitle className="flex items-center gap-2">
                  <HardDrive className="h-4 w-4" />
                  本地数据与日志
                </CardTitle>
                <CardDescription className="mt-1">
                  所有数据仅保存在你自己的电脑上；运行日志自动仅保留最近{" "}
                  <strong className="text-foreground">{storage?.log_retention_days ?? 7} 天</strong>（发布记录本身不会删除）。
                </CardDescription>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {onOpenLogsCenter && (
                  <Button variant="outline" size="sm" onClick={onOpenLogsCenter}>
                    前往日志中心
                  </Button>
                )}
                <Button variant="outline" size="sm" onClick={handlePrune}>
                  <Trash2 className="h-3.5 w-3.5" />
                  清理旧日志
                </Button>
                <Button
                  size="sm"
                  onClick={async () => {
                    await sauApi.downloadLogsZip();
                    setNotice("已导出脱敏日志包 sau-desktop-logs.zip");
                  }}
                >
                  <Download className="h-3.5 w-3.5" />
                  导出日志包
                </Button>
              </div>
            </CardHeader>
            <CardContent className="text-xs">
              {storage ? (
                <div className="grid gap-3 md:grid-cols-3">
                  <div className="rounded-lg border border-border bg-surface-subtle/60 p-3">
                    <div className="text-[11px] text-muted-foreground">数据存放位置</div>
                    <div className="mt-1 truncate font-mono text-[11px]" title={storage.home_dir}>
                      {storage.home_dir}
                    </div>
                    <div className="mt-1 text-[11px] text-muted-foreground">
                      发布记录占用 {formatBytes(storage.db_size_bytes)}
                    </div>
                  </div>
                  <div className="rounded-lg border border-border bg-surface-subtle/60 p-3">
                    <div className="text-[11px] text-muted-foreground">运行日志（自动保留 7 天）</div>
                    <div className="mt-1 truncate font-mono text-[11px]" title={storage.logs_dir}>
                      {storage.logs_dir}
                    </div>
                    <div className="mt-1 text-[11px] text-muted-foreground">
                      {storage.log_file_count} 个文件 · {formatBytes(storage.logs_size_bytes)}
                    </div>
                  </div>
                  <div className="rounded-lg border border-border bg-surface-subtle/60 p-3">
                    <div className="text-[11px] text-muted-foreground">账号独立空间</div>
                    <div className="mt-1 truncate font-mono text-[11px]" title={storage.profiles_dir}>
                      {storage.profiles_dir}
                    </div>
                    <div className="mt-1 text-[11px] text-muted-foreground">
                      登录态仅存本机，绝不上云
                    </div>
                  </div>
                </div>
              ) : (
                <div className="text-muted-foreground">正在读取本地存储信息...</div>
              )}
            </CardContent>
          </Card>

          {/* Notifications */}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <Bell className="h-4 w-4" />
                发布提醒
              </CardTitle>
              <CardDescription>
                开启后，发布完成、扫码验证与结果待确认都会自动提醒你；下方可添加多个免密群机器人或 Webhook 地址。
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-5">
              {notif && (
                <>
                  {/* Single master desktop toggle */}
                  <div className="flex items-center justify-between gap-4 rounded-xl border border-border bg-surface-subtle/60 px-4 py-3">
                    <div>
                      <div className="text-sm font-medium">系统桌面通知</div>
                      <div className="mt-0.5 text-xs text-muted-foreground">
                        仅保留一个总开关：开启后将自动提醒发布完成、需人工扫码验证及结果待确认事件
                      </div>
                    </div>
                    <Switch
                      checked={notif.desktop_enabled}
                      onCheckedChange={async (v) => {
                        const next = { ...notif, desktop_enabled: v };
                        setNotif(next);
                        await handleSaveNotif(next);
                      }}
                    />
                  </div>

                  {/* Multi-URL auto-detect webhooks */}
                  <div className="space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <div className="text-xs font-medium">群机器人与 Webhook 通知通道（可添加多个）</div>
                        <div className="mt-0.5 text-[11px] text-muted-foreground">
                          粘贴链接自动识别：飞书、企业微信、钉钉、Discord、Slack、Bark、Server酱及通用 Webhook（均免 AK/SK）
                        </div>
                      </div>
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={async () => {
                          const res = await sauApi.testNotification();
                          const total = res.webhook_results?.length ?? 0;
                          const okCount = res.webhook_results?.filter((r) => r.ok).length ?? 0;
                          setNotice(
                            total > 0
                              ? `已触发测试提醒：桌面通知${res.desktop_sent ? "已发送" : "已跳过"}，通道成功 ${okCount}/${total}。`
                              : "已发送桌面测试提醒。",
                          );
                        }}
                      >
                        <Send className="h-3.5 w-3.5" />
                        测试全部提醒
                      </Button>
                    </div>

                    {/* Add new webhook row with live auto-detection badge */}
                    <div className="flex flex-wrap items-center gap-2 rounded-xl border border-dashed border-border bg-surface-subtle/40 p-2.5">
                      <Input
                        className="w-full sm:w-36"
                        value={newWebhookName}
                        onChange={(e) => setNewWebhookName(e.target.value)}
                        placeholder="备注（如：运营群）"
                      />
                      <div className="relative flex min-w-[240px] flex-1 items-center gap-2">
                        <Input
                          className="pr-24"
                          value={newWebhookUrl}
                          onChange={(e) => setNewWebhookUrl(e.target.value)}
                          placeholder="粘贴机器人 Webhook 地址（https://...）"
                        />
                        {newWebhookUrl.trim() && (() => {
                          const detected = detectWebhookKindClient(newWebhookUrl);
                          const meta = WEBHOOK_KIND_META[detected] ?? WEBHOOK_KIND_META.generic;
                          return (
                            <Badge
                              variant={meta.badge}
                              className="pointer-events-none absolute right-2 text-[10px]"
                            >
                              {meta.label}
                            </Badge>
                          );
                        })()}
                      </div>
                      <Button
                        size="sm"
                        disabled={!newWebhookUrl.trim()}
                        onClick={handleAddWebhook}
                      >
                        <Plus className="h-3.5 w-3.5" />
                        添加通道
                      </Button>
                    </div>

                    {/* Configured webhooks list */}
                    {notif.webhooks && notif.webhooks.length > 0 ? (
                      <div className="space-y-2">
                        {notif.webhooks.map((wh) => {
                          const resolvedKind =
                            wh.kind && wh.kind !== "auto" ? wh.kind : detectWebhookKindClient(wh.url);
                          const meta = WEBHOOK_KIND_META[resolvedKind] ?? WEBHOOK_KIND_META.generic;
                          return (
                            <div
                              key={wh.id}
                              className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-card px-3.5 py-2.5 text-xs"
                            >
                              <div className="flex min-w-0 flex-1 items-center gap-2.5">
                                <Badge variant={meta.badge} className="shrink-0">
                                  {meta.label}
                                </Badge>
                                <div className="min-w-0 flex-1">
                                  <div className="truncate font-medium text-foreground">
                                    {wh.name || meta.label}
                                  </div>
                                  <div
                                    className="truncate font-mono text-[11px] text-muted-foreground"
                                    title={wh.url}
                                  >
                                    {wh.url}
                                  </div>
                                </div>
                              </div>
                              <div className="flex items-center gap-2">
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={async () => {
                                    const res = await sauApi.testNotification(wh.id);
                                    const r = res.webhook_results?.[0];
                                    setNotice(
                                      r
                                        ? `${wh.name || meta.label} 测试${r.ok ? "成功" : "失败"}（${r.detail}）`
                                        : "未找到该通道。",
                                    );
                                  }}
                                >
                                  测试
                                </Button>
                                <Switch
                                  checked={wh.enabled}
                                  onCheckedChange={(v) => handleToggleWebhook(wh.id, v)}
                                />
                                <Button
                                  variant="ghost"
                                  size="icon"
                                  title="移除此通知地址"
                                  onClick={() => handleDeleteWebhook(wh.id)}
                                >
                                  <Trash2 className="h-3.5 w-3.5 text-muted-foreground" />
                                </Button>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <div className="rounded-lg border border-border/60 bg-surface-subtle/30 px-4 py-3 text-center text-xs text-muted-foreground">
                        暂未添加群机器人或 Webhook 地址，可上方粘贴链接自动识别添加（支持同时添加多个飞书 / 企业微信 / 钉钉机器人）。
                      </div>
                    )}
                  </div>
                </>
              )}
            </CardContent>
          </Card>

          {/* Supported platforms overview */}
          <Card>
            <CardHeader>
              <CardTitle>支持平台一览（共 {PLATFORM_CATALOG.length} 个）</CardTitle>
              <CardDescription>覆盖主流国内与海外内容平台；高风控平台默认保护不自动发稿。</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <div>
                <div className="mb-1.5 text-[11px] font-medium text-muted-foreground">
                  国内平台（{domesticList.length}）
                </div>
                <div className="flex flex-wrap gap-2">
                  {domesticList.map((p) => (
                    <Badge key={p.key} variant={p.highRisk ? "warning" : "outline"}>
                      {p.label}
                      {p.highRisk ? " · 高风控保护" : ""}
                    </Badge>
                  ))}
                </div>
              </div>
              <div>
                <div className="mb-1.5 text-[11px] font-medium text-muted-foreground">
                  海外平台（{overseasList.length}）
                </div>
                <div className="flex flex-wrap gap-2">
                  {overseasList.map((p) => (
                    <Badge key={p.key} variant="outline">
                      {p.label}
                    </Badge>
                  ))}
                </div>
              </div>
            </CardContent>
          </Card>
        </div>
      )}

      {tab === "legal" && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4" />
              免责声明与隐私承诺
            </CardTitle>
            <CardDescription>本软件遵循 MIT 开源协议，永久免费，默认零遥测、零云端上传。</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 text-xs leading-relaxed">
            {DISCLAIMER_ITEMS.map((item) => (
              <div key={item.title} className="rounded-lg border border-border bg-surface-subtle/60 p-4">
                <div className="text-sm font-medium text-foreground">{item.title}</div>
                <p className="mt-1.5 text-muted-foreground">{item.body}</p>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {tab === "developer" && (
        <div className="space-y-6">
          <div className="grid gap-6 lg:grid-cols-2">
            <Card>
              <CardHeader className="flex-row items-center justify-between space-y-0">
                <div>
                  <CardTitle className="flex items-center gap-2">
                    <Terminal className="h-4 w-4" />
                    AI Agent 接入（MCP stdio）
                  </CardTitle>
                  <CardDescription className="mt-1">本地安全通信，可接入 Claude Code / Codex / Cursor / Antigravity。</CardDescription>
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
                  自定义 AI 服务密钥
                </CardTitle>
                <CardDescription>密钥仅写入系统钥匙串，本地数据库只记录引用名称。</CardDescription>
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
                      placeholder="模型名称"
                    />
                  </div>
                  <div className="flex gap-2">
                    <Input
                      type="password"
                      value={apiKey}
                      onChange={(e) => setApiKey(e.target.value)}
                      placeholder="API Key"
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
                运行环境与兼容信息
              </CardTitle>
              <CardDescription>
                版本 v{manifest?.adapter_version ?? "0.1.0"} · 浏览器自动驱动：
                {storage?.patchright_installed ? "已安装" : "未安装（试跑模式可用）"} · 发布执行引擎：
                {storage?.upstream_sau_installed
                  ? `已连接（${storage.upstream_sau_bin ?? "sau"}）`
                  : "未检测到本地 sau 命令（可设置 SAU_UPSTREAM_BIN）"}
              </CardDescription>
            </CardHeader>
            <CardContent className="flex flex-wrap gap-2">
              {manifest &&
                Object.entries(manifest.platforms).map(([key, info]) => (
                  <Badge key={key} variant="outline">
                    {info.display_name}
                  </Badge>
                ))}
            </CardContent>
          </Card>
        </div>
      )}
    </div>
  );
}
