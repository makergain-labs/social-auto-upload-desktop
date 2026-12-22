import { useEffect, useRef, useState } from "react";
import {
  Check,
  ChevronDown,
  Copy,
  Cpu,
  ShieldCheck,
  Sparkles,
  Terminal,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { TabsBar } from "@/components/ui/tabs";
import type { EngineManifest, StorageSummary } from "@/lib/api";

const DEFAULT_MCP_CONFIG = { command: "sau-mcp", args: [] as string[] };

const SAMPLE_PROMPTS = [
  {
    id: "status",
    label: "查账号与平台状态",
    prompt: "查看我已绑定的账号，并调用 sau_platform_status 检查各平台最近 24 小时的健康状态。",
  },
  {
    id: "plan",
    label: "发片前演练",
    prompt:
      "先调用 sau_plan_publish，帮我检查把 <视频路径> 发到我所有账号的计划（包含封面、AI 声明和平台限制），先不要真发。",
  },
  {
    id: "logs",
    label: "排查失败原因",
    prompt: "列出最近一次投稿批次的任务状态，如果有失败的，读取它的日志并告诉我原因。",
  },
  {
    id: "retry",
    label: "安全补投失败项",
    prompt:
      "只补投批次 <batch_id> 里失败的任务（sau_retry_failed_batch），不要重复发已成功或 unknown 状态的任务。",
  },
];

const MCP_TOOLS_CATALOG = [
  { name: "sau_health", desc: "检查本地守护进程健康状态（未启动时自动拉起）" },
  { name: "sau_platform_status", desc: "查询 21 个平台聚合健康状态（只读，不上报数据）" },
  { name: "sau_detect_browsers", desc: "检测本机已安装的 Chrome / Edge / Brave" },
  { name: "sau_list_account_groups", desc: "列出所有账号分组" },
  { name: "sau_create_account_group", desc: "创建账号分组（支持默认标签与 AI 声明）" },
  { name: "sau_list_accounts", desc: "列出已绑定账号及登录态健康度" },
  { name: "sau_create_account", desc: "创建新账号并分配独立隔离浏览器目录" },
  { name: "sau_plan_publish", desc: "发布前预检，返回封面/AI 声明/草稿/限制校验结果" },
  { name: "sau_publish_video", desc: "提交多账号视频投稿批次（支持定时、草稿与 dry_run）" },
  { name: "sau_get_batch", desc: "查询批次详情及各平台子任务状态" },
  { name: "sau_list_jobs", desc: "按批次或状态筛选投稿任务列表" },
  { name: "sau_get_job_logs", desc: "读取单个投稿任务的结构化日志" },
  { name: "sau_retry_failed_batch", desc: "仅补投批次中 failed 任务（跳过 success 与 unknown）" },
  { name: "sau_resolve_unknown_job", desc: "人工核对后将 unknown 任务标记为 success 或 failed" },
  { name: "sau_cancel_job", desc: "取消尚未结束的投稿任务" },
];

function formatShellArg(token: string): string {
  if (/^[A-Za-z0-9_./:@-]+$/.test(token)) {
    return token;
  }
  if (token.includes("\\")) {
    return `"${token.replace(/"/g, '\\"')}"`;
  }
  return `'${token.replace(/'/g, "'\\''")}'`;
}

export function AiConnectSection({
  storage,
  manifest,
  onNotice,
}: {
  storage: StorageSummary | null;
  manifest: EngineManifest | null;
  onNotice: (msg: string) => void;
}) {
  const [manualTab, setManualTab] = useState("json");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const handleCopy = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        setCopiedKey(null);
        copyTimerRef.current = null;
      }, 1800);
    } catch {
      onNotice("复制失败，请手动选中内容复制");
    }
  };

  const mcpConfig = storage?.mcp_config ?? DEFAULT_MCP_CONFIG;
  const mcpJson = JSON.stringify(
    {
      mcpServers: {
        "sau-desktop": {
          command: mcpConfig.command,
          args: mcpConfig.args,
        },
      },
    },
    null,
    2,
  );

  const shellCmdTokens = [mcpConfig.command, ...mcpConfig.args].map(formatShellArg).join(" ");
  const claudeCliCmd = `claude mcp add --transport stdio sau-desktop -- ${shellCmdTokens}`;
  const codexCliCmd = `codex mcp add sau-desktop -- ${shellCmdTokens}`;
  const cliBin = formatShellArg(storage?.bundled_cli_path || "sau-desk");
  const cliExamples = [
    `${cliBin} --json health`,
    `${cliBin} --json accounts list`,
    `${cliBin} --json plan --video /path/to/video.mp4 --account acc_xxx --title "标题" --tags "ai,coding" --dry-run`,
    `${cliBin} --json publish --video /path/to/video.mp4 --account acc_xxx --title "标题" --tags "ai,coding" --dry-run`,
    `${cliBin} --json batches retry-failed bat_xxx`,
  ].join("\n");

  const installPrompt = [
    "请帮我把本机已安装的「撒豆自动投稿（sau-desktop）」接入为 MCP 服务，配置如下：",
    "",
    mcpJson,
    "",
    "请按以下顺序完成：",
    "1. 将上述 `sau-desktop`（stdio 模式）添加到你当前所处客户端的 MCP 配置中（若已有同名项则更新为最新路径，不要改动其他 MCP 服务）。",
    "2. 配置完成后告诉我是否需要重启客户端或开启新会话才能加载工具。",
    "3. 加载后调用 `sau_health` 和 `sau_list_accounts` 验证连通性并汇报结果。",
    "",
    "使用约定：",
    "- 仅通过 MCP 工具（或本机 `sau-desk --json` CLI）操作，严禁直接读写 `~/.sau-desktop/state.db`。",
    "- 首次正式发布前优先调用 `sau_plan_publish` 预检，或带 `dry_run: true` 演练。",
    "- 遇到 `unknown` 状态任务不得自动重试，需先由我核对平台后台后再调用 `sau_resolve_unknown_job`。",
  ].join("\n");

  const verifyPrompt =
    "请调用 sau_health 和 sau_list_accounts，检查撒豆自动投稿服务是否正常，并列出我已绑定的账号。";

  const manualConfigMap: Record<string, { hint: string; code: string }> = {
    json: {
      hint: "适用于 Cursor、Cherry Studio、Antigravity 等使用 JSON 配置的客户端：",
      code: mcpJson,
    },
    claude: {
      hint: "在终端执行即可注册到 Claude Code（已填入本机路径）：",
      code: claudeCliCmd,
    },
    codex: {
      hint: "在终端执行即可注册到 Codex（已填入本机路径）：",
      code: codexCliCmd,
    },
    cli: {
      hint: "不需要 MCP 时，也可以在脚本或终端里直接调用本地命令行：",
      code: cliExamples,
    },
  };

  const activeManual = manualConfigMap[manualTab] ?? manualConfigMap.json;

  return (
    <div className="space-y-4">
      {/* Card 1: One-click Agent Prompt */}
      <Card className="min-w-0">
        <CardHeader className="px-5 py-4 pb-3">
          <div className="flex flex-wrap items-center gap-2">
            <CardTitle className="flex items-center gap-2 text-base">
              <Sparkles className="h-4 w-4 shrink-0 text-muted-foreground" />
              把撒豆自动投稿接进你的 AI 助手
            </CardTitle>
            <Badge variant="success">本地免 Key</Badge>
            <Badge variant="outline" className="tabular-nums">
              MCP · {MCP_TOOLS_CATALOG.length} 个工具
            </Badge>
          </div>
          <CardDescription className="mt-1 text-xs">
            复制下面的提示词直接发给 Claude Code、Codex、Cursor、Antigravity 等 AI 助手，它会自动完成本地 MCP 接入并自检。
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 px-5 pb-5">
          {/* Step 1 */}
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-xs font-medium text-foreground">
                1. 复制这段提示词，直接发给你的 AI 助手
              </div>
              <Button
                size="sm"
                className="shrink-0"
                onClick={() => void handleCopy("install-prompt", installPrompt)}
              >
                {copiedKey === "install-prompt" ? (
                  <Check className="h-3.5 w-3.5" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedKey === "install-prompt" ? "已复制" : "复制提示词"}
              </Button>
            </div>
            <pre className="w-full max-w-full whitespace-pre-wrap break-words rounded-lg border border-border bg-muted/60 p-3.5 font-mono text-xs leading-relaxed">
              {installPrompt}
            </pre>
          </div>

          {/* Step 2 */}
          <div className="rounded-lg border border-border/70 bg-surface-subtle/50 px-3.5 py-2.5 text-xs">
            <div className="font-medium text-foreground">
              2. 按 AI 提示重启客户端或开启新会话
            </div>
            <p className="mt-0.5 text-muted-foreground">
              大多数 AI 客户端在修改 MCP 配置后，需要重启应用或新开对话才会加载新工具列表。
            </p>
          </div>

          {/* Step 3 */}
          <div className="space-y-1.5">
            <div className="text-xs font-medium text-foreground">3. 发一句验证连通性</div>
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-muted/40 px-3.5 py-2.5">
              <span className="min-w-0 flex-1 text-xs leading-relaxed text-foreground">
                {verifyPrompt}
              </span>
              <Button
                variant="outline"
                size="sm"
                className="h-7 shrink-0 px-2.5 text-xs"
                onClick={() => void handleCopy("verify-prompt", verifyPrompt)}
              >
                {copiedKey === "verify-prompt" ? (
                  <Check className="h-3.5 w-3.5 text-emerald-600" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedKey === "verify-prompt" ? "已复制" : "复制"}
              </Button>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Card 2: Sample Prompts */}
      <Card className="min-w-0">
        <CardHeader className="px-5 py-4 pb-3">
          <CardTitle className="text-base">装好后可以这样使唤 AI</CardTitle>
          <CardDescription className="text-xs">
            点击复制常用指令，发片前推荐先做演练检查。
          </CardDescription>
        </CardHeader>
        <CardContent className="px-5 pb-5">
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
            {SAMPLE_PROMPTS.map((item) => {
              const isCopied = copiedKey === `sample-${item.id}`;
              return (
                <div
                  key={item.id}
                  className="flex flex-col justify-between gap-2.5 rounded-lg border border-border bg-surface-subtle/40 p-3"
                >
                  <div className="space-y-1.5">
                    <Badge variant="secondary" className="text-[10px]">
                      {item.label}
                    </Badge>
                    <p className="text-xs leading-relaxed text-foreground">{item.prompt}</p>
                  </div>
                  <div className="flex justify-end">
                    <Button
                      variant="outline"
                      size="sm"
                      className="h-7 px-2.5 text-xs"
                      onClick={() => void handleCopy(`sample-${item.id}`, item.prompt)}
                    >
                      {isCopied ? (
                        <Check className="h-3 w-3 text-emerald-600" />
                      ) : (
                        <Copy className="h-3 w-3" />
                      )}
                      {isCopied ? "已复制" : "复制"}
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        </CardContent>
      </Card>

      {/* Card 3: Manual Configuration */}
      <Card className="min-w-0">
        <CardHeader className="flex-row flex-wrap items-start justify-between gap-3 space-y-0 px-5 py-4 pb-3">
          <div className="min-w-0">
            <CardTitle className="flex items-center gap-2 text-base">
              <Terminal className="h-4 w-4 shrink-0 text-muted-foreground" />
              手动配置
            </CardTitle>
            <CardDescription className="mt-0.5 text-xs">
              如果要自己编辑配置文件或直接在终端注册，可按工具切换：
            </CardDescription>
          </div>
          <TabsBar
            layoutId="settings-ai-manual-tab"
            value={manualTab}
            onChange={setManualTab}
            options={[
              { value: "json", label: "JSON 配置" },
              { value: "claude", label: "Claude Code" },
              { value: "codex", label: "Codex" },
              { value: "cli", label: "命令行 CLI" },
            ]}
          />
        </CardHeader>
        <CardContent className="min-w-0 space-y-2.5 px-5 pb-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-muted-foreground">{activeManual.hint}</span>
            <Button
              variant="outline"
              size="sm"
              className="h-7 shrink-0 px-2.5 text-xs"
              onClick={() => void handleCopy(`manual-${manualTab}`, activeManual.code)}
            >
              {copiedKey === `manual-${manualTab}` ? (
                <Check className="h-3.5 w-3.5 text-emerald-600" />
              ) : (
                <Copy className="h-3.5 w-3.5" />
              )}
              {copiedKey === `manual-${manualTab}` ? "已复制" : "复制"}
            </Button>
          </div>
          <pre className="w-full max-w-full overflow-x-auto rounded-lg border border-border bg-muted/60 p-3 font-mono text-xs leading-relaxed">
            {activeManual.code}
          </pre>
        </CardContent>
      </Card>

      {/* Card 4: Tools & Safety Accordions */}
      <Card className="overflow-hidden">
        <CardContent className="divide-y divide-border p-0 text-xs">
          <details className="group">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-5 py-3.5 text-sm font-medium text-foreground transition-colors hover:bg-muted/35 [&::-webkit-details-marker]:hidden">
              <span>查看全部 {MCP_TOOLS_CATALOG.length} 个 MCP 工具</span>
              <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-180" />
            </summary>
            <div className="overflow-x-auto border-t border-border/70 px-5 py-3">
              <table className="w-full min-w-[420px] border-collapse text-left text-xs">
                <thead className="text-[11px] text-muted-foreground">
                  <tr className="border-b border-border/70">
                    <th className="py-1.5 pr-4 font-medium">工具名称</th>
                    <th className="py-1.5 font-medium">用途</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/50">
                  {MCP_TOOLS_CATALOG.map((tool) => (
                    <tr key={tool.name}>
                      <td className="py-2 pr-4 font-mono text-[11px] whitespace-nowrap text-foreground">
                        {tool.name}
                      </td>
                      <td className="py-2 text-muted-foreground">{tool.desc}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>

          <details className="group">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-5 py-3.5 text-sm font-medium text-foreground transition-colors hover:bg-muted/35 [&::-webkit-details-marker]:hidden">
              <span className="flex items-center gap-2">
                <ShieldCheck className="h-4 w-4 shrink-0 text-muted-foreground" />
                防重复投稿与本机安全说明
              </span>
              <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-180" />
            </summary>
            <ul className="list-disc space-y-1.5 border-t border-border/70 py-3 pl-9 pr-5 leading-relaxed text-muted-foreground">
              <li>
                所有调用均通过本机回环地址 <code className="font-mono text-[11px] text-foreground">127.0.0.1</code>{" "}
                及随机 Bearer Token 鉴权，账号 Cookie 与数据不会离开你的电脑。
              </li>
              <li>
                AI 助手必须通过 MCP 工具或 <code className="font-mono text-[11px] text-foreground">sau-desk --json</code>{" "}
                操作，严禁直接读写 <code className="font-mono text-[11px] text-foreground">~/.sau-desktop/state.db</code>。
              </li>
              <li>
                任务进入 <code className="font-mono text-[11px] text-foreground">unknown</code> 状态时永不自动重试，需人工核对平台后台后再调用{" "}
                <code className="font-mono text-[11px] text-foreground">sau_resolve_unknown_job</code> 确认结果。
              </li>
              <li>
                新账号或新参数首次发布前，建议先调用{" "}
                <code className="font-mono text-[11px] text-foreground">sau_plan_publish</code> 预检，或传入{" "}
                <code className="font-mono text-[11px] text-foreground">dry_run: true</code> 演练。
              </li>
            </ul>
          </details>
        </CardContent>
      </Card>

      {/* Card 5: Runtime Environment (preserved from SettingsView) */}
      <Card>
        <CardHeader className="px-5 py-3.5">
          <CardTitle className="flex items-center gap-2 text-base">
            <Cpu className="h-4 w-4 text-muted-foreground" />
            运行环境
          </CardTitle>
        </CardHeader>
        <CardContent className="flex flex-wrap items-center gap-2 px-5 pb-4 text-xs">
          <Badge variant="outline" className="tabular-nums">
            版本 v{manifest?.adapter_version ?? "0.1.0"}
          </Badge>
          <Badge variant={storage?.patchright_installed ? "success" : "secondary"}>
            浏览器驱动：{storage?.patchright_installed ? "已就绪" : "未安装"}
          </Badge>
          <Badge
            variant={
              storage?.engine_vendored
                ? storage.engine_deps_ok
                  ? "success"
                  : "warning"
                : storage?.upstream_sau_installed
                  ? "success"
                  : "secondary"
            }
          >
            发片引擎：
            {storage?.engine_vendored
              ? storage.engine_deps_ok
                ? "内置已就绪"
                : "缺少依赖"
              : storage?.upstream_sau_installed
                ? "外部已连接"
                : "未检测到"}
          </Badge>
        </CardContent>
      </Card>
    </div>
  );
}
