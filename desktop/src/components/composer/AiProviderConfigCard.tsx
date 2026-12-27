import { useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Eye,
  EyeOff,
  Loader2,
  Save,
  Sparkles,
  Trash2,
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
    label: "DeepSeek",
    name: "DeepSeek",
    baseUrl: "https://api.deepseek.com/v1",
    model: "deepseek-flash",
    hint: "性价比高、中文精简效果好",
  },
  {
    key: "custom",
    label: "其他 AI 服务",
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

  const runTest = async (id: string) => {
    setTesting(true);
    try {
      const res = await sauApi.testAIProvider({
        provider_id: id,
        base_url: baseUrl.trim() || DEEPSEEK_PRESET.baseUrl,
        model: model.trim() || DEEPSEEK_PRESET.model,
      });
      setTestResult({ ok: res.ok, message: res.message });
    } catch (err) {
      setTestResult({ ok: false, message: err instanceof Error ? err.message : String(err) });
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async (nextEnabled = true) => {
    setError(null);
    setTestResult(null);
    if (!apiKey.trim() && !savedTarget?.has_api_key) {
      setError("请先粘贴密钥");
      return;
    }
    if (selectedPreset === "custom") {
      if (!baseUrl.trim()) {
        setError("请填写服务地址");
        return;
      }
      if (!model.trim()) {
        setError("请填写模型名称");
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
        enabled: nextEnabled,
      });
      setProviderId(saved.id);
      setEnabled(nextEnabled);
      setApiKey("");
      onSaved();
      onNotice?.(nextEnabled ? "已保存" : "已关闭 AI 写文案");
      if (nextEnabled) await runTest(saved.id);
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
      onNotice?.("已清除密钥，之后按固定规则整理文案");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setClearing(false);
    }
  };

  const body = (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="font-medium">服务</span>
        {PROVIDER_PRESETS.map((preset) => {
          const active = selectedPreset === preset.key;
          return (
            <button
              key={preset.key}
              type="button"
              aria-pressed={active}
              onClick={() => applyPreset(preset)}
              className={`rounded-lg border px-2.5 py-1 font-medium transition-colors ${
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

      {selectedPreset === "custom" && (
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor="ai-cfg-baseurl" className="text-xs font-medium">
              服务地址（Base URL）
            </label>
            <Input
              id="ai-cfg-baseurl"
              value={baseUrl}
              onChange={(e) => {
                setBaseUrl(e.target.value);
                setTestResult(null);
                setError(null);
              }}
              placeholder="https://your-endpoint.example.com/v1"
              className="h-9 font-mono text-xs"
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
              className="h-9 font-mono text-xs"
            />
          </div>
          <p className="text-[11px] text-muted-foreground sm:col-span-2">
            支持 OpenAI 格式的服务都能用，这两项在服务商的说明里可以找到。
          </p>
        </div>
      )}

      <div className="space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label htmlFor="ai-cfg-apikey" className="text-xs font-medium">
            密钥（API Key）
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
                ? "要换新的密钥，粘贴到这里"
                : "粘贴到这里"
            }
            className="h-9 pr-9 font-mono text-xs"
          />
          <button
            type="button"
            onClick={() => setShowKey((v) => !v)}
            aria-label={showKey ? "隐藏密钥" : "显示密钥"}
            className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
          >
            {showKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
          </button>
        </div>
        <p className="text-[11px] text-muted-foreground">
          密钥只存在这台电脑上。
          {selectedPreset === "deepseek" && (
            <a
              href="https://platform.deepseek.com/api_keys"
              target="_blank"
              rel="noreferrer"
              className="underline underline-offset-2 hover:text-foreground"
            >
              怎么拿到密钥？
            </a>
          )}
        </p>
      </div>

      {savedTarget?.has_api_key && (
        <div className="flex items-center justify-between gap-3 text-xs">
          <span>用 AI 写文案</span>
          <Switch
            aria-label="用 AI 写文案"
            checked={enabled}
            disabled={saving || testing}
            onCheckedChange={(checked) => void handleSave(checked)}
          />
        </div>
      )}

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
        <Button type="button" size="sm" disabled={saving || testing} onClick={() => void handleSave()}>
          {saving || testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
          {testing ? "正在测试" : "保存并测试"}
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
            AI 写文案
          </CardTitle>
          <Badge variant={savedTarget?.has_api_key && savedTarget.enabled ? "success" : "secondary"}>
            {savedTarget?.has_api_key && savedTarget.enabled ? "已开启" : "没有开启"}
          </Badge>
        </div>
        <CardDescription className="text-xs">
          投稿时帮你按各平台的要求改标题和简介。不开启也能用，会按固定规则整理。
        </CardDescription>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  );
}
