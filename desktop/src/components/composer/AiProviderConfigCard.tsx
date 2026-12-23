import { useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Eye,
  EyeOff,
  Loader2,
  Save,
  Sparkles,
  Trash2,
  Wifi,
  XCircle,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { sauApi, type AIProvider } from "@/lib/api";

type PresetKey = "deepseek" | "custom";

interface ProviderPreset {
  key: PresetKey;
  label: string;
  name: string;
  baseUrl: string;
  model: string;
  hint: string;
}

const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    key: "deepseek",
    label: "DeepSeek（推荐）",
    name: "DeepSeek",
    baseUrl: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    hint: "性价比高、中文精简效果好",
  },
  {
    key: "custom",
    label: "自定义协议",
    name: "自定义 OpenAI 模型",
    baseUrl: "",
    model: "",
    hint: "任意兼容 /chat/completions 的服务",
  },
];

const DEEPSEEK_PRESET = PROVIDER_PRESETS[0];

function normalizeBaseUrl(url: string): string {
  return url.trim().replace(/\/+$/, "");
}

function inferPresetKey(baseUrl?: string | null): PresetKey {
  return normalizeBaseUrl(baseUrl ?? "") === DEEPSEEK_PRESET.baseUrl ? "deepseek" : "custom";
}

function getProviderSignature(p?: AIProvider | null): string | null {
  return p ? `${p.id}|${p.name}|${p.base_url}|${p.model}|${p.enabled}` : null;
}

export function AiProviderConfigCard({
  providers,
  onSaved,
  onNotice,
  compact = false,
}: {
  providers: AIProvider[];
  onSaved: () => void;
  onNotice?: (msg: string) => void;
  compact?: boolean;
}) {
  const existing = providers.find((p) => p.enabled) ?? providers[0] ?? null;
  const initialBaseUrl = existing?.base_url || DEEPSEEK_PRESET.baseUrl;

  const [providerId, setProviderId] = useState<string | undefined>(existing?.id);
  const [name, setName] = useState(existing?.name || DEEPSEEK_PRESET.name);
  const [baseUrl, setBaseUrl] = useState(initialBaseUrl);
  const [model, setModel] = useState(existing?.model || DEEPSEEK_PRESET.model);
  const [selectedPreset, setSelectedPreset] = useState<PresetKey>(() => inferPresetKey(initialBaseUrl));
  const lastSyncedSignatureRef = useRef<string | null>(getProviderSignature(existing));
  const [apiKey, setApiKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [enabled, setEnabled] = useState(existing ? existing.enabled : true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const target = providers.find((p) => p.id === providerId) ?? providers.find((p) => p.enabled) ?? providers[0];
    if (!target) return;
    const signature = getProviderSignature(target);
    if (signature === lastSyncedSignatureRef.current) return;
    lastSyncedSignatureRef.current = signature;
    const nextBaseUrl = target.base_url || DEEPSEEK_PRESET.baseUrl;
    setProviderId(target.id);
    setName(target.name);
    setBaseUrl(nextBaseUrl);
    setModel(target.model || DEEPSEEK_PRESET.model);
    setEnabled(target.enabled);
    setSelectedPreset(inferPresetKey(nextBaseUrl));
  }, [providers, providerId]);

  const savedTarget = providers.find((p) => p.id === providerId) ?? null;

  const applyPreset = (preset: ProviderPreset) => {
    setTestResult(null);
    setError(null);
    if (preset.key === "deepseek") {
      setSelectedPreset("deepseek");
      setName(preset.name);
      setBaseUrl(preset.baseUrl);
      setModel(preset.model);
      return;
    }
    if (selectedPreset === "custom") return;
    setSelectedPreset("custom");
    if (
      savedTarget &&
      inferPresetKey(savedTarget.base_url) === "custom" &&
      normalizeBaseUrl(baseUrl) === DEEPSEEK_PRESET.baseUrl
    ) {
      setName(savedTarget.name || preset.name);
      setBaseUrl(savedTarget.base_url);
      setModel(savedTarget.model);
      return;
    }
    if (!name.trim() || name.trim() === DEEPSEEK_PRESET.name) {
      setName(preset.name);
    }
    if (normalizeBaseUrl(baseUrl) === DEEPSEEK_PRESET.baseUrl) {
      setBaseUrl("");
    }
    if (model.trim() === DEEPSEEK_PRESET.model) {
      setModel("");
    }
  };

  const handleTest = async () => {
    setError(null);
    setTestResult(null);
    if (!baseUrl.trim()) {
      setError("请先填写 Base URL");
      return;
    }
    if (!model.trim()) {
      setError("请先填写模型名称（Model）");
      return;
    }
    setTesting(true);
    try {
      const res = await sauApi.testAIProvider({
        provider_id: providerId,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKey.trim() || undefined,
      });
      setTestResult({ ok: res.ok, message: res.message });
    } catch (err) {
      setTestResult({ ok: false, message: err instanceof Error ? err.message : String(err) });
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async () => {
    setError(null);
    if (selectedPreset === "custom") {
      if (!baseUrl.trim()) {
        setError("请填写自定义协议的 Base URL");
        return;
      }
      if (!model.trim()) {
        setError("请填写自定义协议的模型名称（Model）");
        return;
      }
    }
    setSaving(true);
    try {
      const fallbackName = selectedPreset === "custom" ? "自定义 OpenAI 模型" : DEEPSEEK_PRESET.name;
      const saved = await sauApi.upsertAIProvider({
        id: providerId,
        name: name.trim() || fallbackName,
        kind: "openai_compatible",
        base_url: baseUrl.trim() || DEEPSEEK_PRESET.baseUrl,
        model: model.trim() || DEEPSEEK_PRESET.model,
        api_key: apiKey.trim() ? apiKey.trim() : undefined,
        enabled,
      });
      setProviderId(saved.id);
      setApiKey("");
      onSaved();
      onNotice?.("已保存 AI 模型配置（API Key 仅以 0600 权限加密存储于本机）");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleClearKey = async () => {
    if (!providerId) return;
    setError(null);
    setClearing(true);
    try {
      await sauApi.upsertAIProvider({
        id: providerId,
        name: name.trim() || "DeepSeek",
        kind: "openai_compatible",
        base_url: baseUrl.trim(),
        model: model.trim(),
        clear_api_key: true,
        enabled,
      });
      setApiKey("");
      setTestResult(null);
      onSaved();
      onNotice?.("已清除已保存的 API Key，智能优化将自动回退到本地规则引擎");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setClearing(false);
    }
  };

  const body = (
    <div className="space-y-4">
      <div className="space-y-1.5">
        <div className="text-xs font-medium text-muted-foreground">快速预设（OpenAI 兼容协议）</div>
        <div className="flex flex-wrap gap-1.5">
          {PROVIDER_PRESETS.map((preset) => {
            const active = selectedPreset === preset.key;
            return (
              <button
                key={preset.key}
                type="button"
                aria-pressed={active}
                title={preset.hint}
                onClick={() => applyPreset(preset)}
                className={`rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors ${
                  active
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-card text-foreground hover:border-foreground/30"
                }`}
              >
                {preset.label}
              </button>
            );
          })}
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <label htmlFor="ai-cfg-name" className="text-xs font-medium">
            配置名称
          </label>
          <Input
            id="ai-cfg-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={selectedPreset === "custom" ? "例如：自定义 OpenAI 模型" : "例如：DeepSeek"}
            className="h-9 text-xs"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor="ai-cfg-model" className="text-xs font-medium">
            模型名称（Model）
          </label>
          <Input
            id="ai-cfg-model"
            value={model}
            onChange={(e) => setModel(e.target.value)}
            placeholder={selectedPreset === "custom" ? "输入模型名称（Model）" : "deepseek-chat"}
            className="h-9 font-mono text-xs"
          />
        </div>
      </div>

      <div className="space-y-1">
        <label htmlFor="ai-cfg-baseurl" className="text-xs font-medium">
          Base URL（自动兼容填写域名、`/v1` 或完整 `/chat/completions`）
        </label>
        <Input
          id="ai-cfg-baseurl"
          value={baseUrl}
          onChange={(e) => {
            const next = e.target.value;
            setBaseUrl(next);
            setSelectedPreset(inferPresetKey(next));
            setTestResult(null);
            setError(null);
          }}
          placeholder={
            selectedPreset === "custom" ? "https://your-endpoint.example.com/v1" : "https://api.deepseek.com/v1"
          }
          className="h-9 font-mono text-xs"
        />
      </div>

      <div className="space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label htmlFor="ai-cfg-apikey" className="text-xs font-medium">
            API Key（仅保存在本机 `ai_secrets.json`，权限 0600）
          </label>
          {savedTarget?.has_api_key && (
            <div className="flex items-center gap-1.5">
              <Badge variant="success" className="font-mono text-[10px]">
                已保存 {savedTarget.api_key_masked}
              </Badge>
              <button
                type="button"
                disabled={clearing}
                onClick={() => void handleClearKey()}
                className="inline-flex items-center gap-0.5 text-[11px] text-muted-foreground hover:text-rose-600"
              >
                <Trash2 className="h-3 w-3" />
                清除
              </button>
            </div>
          )}
        </div>
        <div className="relative">
          <Input
            id="ai-cfg-apikey"
            type={showKey ? "text" : "password"}
            value={apiKey}
            onChange={(e) => {
              setApiKey(e.target.value);
              setTestResult(null);
            }}
            placeholder={
              savedTarget?.has_api_key
                ? "留空则保留已保存的 API Key，输入新值即可替换"
                : "sk-..."
            }
            className="h-9 pr-9 font-mono text-xs"
          />
          <button
            type="button"
            onClick={() => setShowKey((v) => !v)}
            aria-label={showKey ? "隐藏 API Key" : "显示 API Key"}
            className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
          >
            {showKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-surface-subtle/60 px-3 py-2">
        <div>
          <div className="text-xs font-medium">启用 AI 智能优化</div>
          <div className="text-[11px] text-muted-foreground">
            未启用或未填 Key 时，点击「一键智能优化」仍可免费使用本地规则引擎自动精简合规
          </div>
        </div>
        <Switch aria-label="启用 AI 智能优化" checked={enabled} onCheckedChange={setEnabled} />
      </div>

      {testResult && (
        <div
          className={`flex items-start gap-2 rounded-lg border px-3 py-2 text-xs ${
            testResult.ok
              ? "border-emerald-300/70 bg-emerald-50/70 text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/35 dark:text-emerald-200"
              : "border-rose-300/70 bg-rose-50/70 text-rose-900 dark:border-rose-900 dark:bg-rose-950/35 dark:text-rose-200"
          }`}
        >
          {testResult.ok ? (
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          ) : (
            <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          )}
          <span className="break-all">{testResult.message}</span>
        </div>
      )}

      {error && (
        <div className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:bg-rose-950/40 dark:text-rose-300">
          {error}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={testing || saving}
          onClick={() => void handleTest()}
        >
          {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Wifi className="h-3.5 w-3.5" />}
          测试连接
        </Button>
        <Button type="button" size="sm" disabled={saving || testing} onClick={() => void handleSave()}>
          {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
          保存配置
        </Button>
      </div>
    </div>
  );

  if (compact) return body;

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2 text-sm">
            <Sparkles className="h-4 w-4 text-[var(--brand)]" />
            AI 智能精简与文案优化（OpenAI 协议）
          </CardTitle>
          <Badge variant={savedTarget?.has_api_key && savedTarget.enabled ? "success" : "secondary"}>
            {savedTarget?.has_api_key && savedTarget.enabled ? "已就绪 · AI 双轨" : "未配 Key · 规则模式"}
          </Badge>
        </div>
        <CardDescription className="text-xs">
          默认适配 DeepSeek，也支持任意 OpenAI 兼容的 Base URL 与 API Key，用于新建投稿的一键标题精简、视频号短标题生成与平台文案适配。
        </CardDescription>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  );
}
