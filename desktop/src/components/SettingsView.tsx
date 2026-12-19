import { useState } from "react";
import { Check, Copy, Cpu, KeyRound, Terminal } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { sauApi, type AIProvider, type EngineManifest } from "@/lib/api";

const MCP_SNIPPET = `{
  "mcpServers": {
    "sau-desktop": {
      "command": "sau-mcp",
      "args": []
    }
  }
}`;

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

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Agent 与设置</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          通过 <code className="rounded bg-muted px-1 py-0.5 text-xs">sau-desk --json</code> 或{" "}
          <code className="rounded bg-muted px-1 py-0.5 text-xs">stdio</code> MCP 接入 Claude Code / Codex / Cursor / Antigravity。
        </p>
      </div>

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
