import { useState } from "react";
import { motion } from "framer-motion";
import { AlertTriangle, Check, CheckCircle2, Send, ShieldCheck } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import {
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
  type PreflightResult,
} from "@/lib/api";

export function PublishComposer({
  groups,
  accounts,
  onSubmitted,
}: {
  groups: AccountGroup[];
  accounts: Account[];
  onSubmitted: () => void;
}) {
  const [videoPath, setVideoPath] = useState("");
  const [videoSha, setVideoSha] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [tags, setTags] = useState("");
  const [cover169, setCover169] = useState("");
  const [cover34, setCover34] = useState("");
  const [scheduledAt, setScheduledAt] = useState("");
  const [aiDeclaration, setAiDeclaration] = useState(false);
  const [dryRun, setDryRun] = useState(true);
  const [allowHighRisk, setAllowHighRisk] = useState(false);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);

  const hasXiaohongshu = selectedIds.some(
    (id) => accounts.find((a) => a.id === id)?.platform === "xiaohongshu",
  );
  const [preflight, setPreflight] = useState<PreflightResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const selectByGroup = (group: AccountGroup) => {
    const excluded = new Set(group.excluded_platforms ?? []);
    const ids = accounts
      .filter((a) => a.group_id === group.id && !excluded.has(a.platform))
      .map((a) => a.id);
    setSelectedIds(ids);
    if (!tags.trim() && group.default_tags.length > 0) {
      setTags(group.default_tags.join(", "));
    }
    setPreflight(null);
  };

  const handlePreflight = async () => {
    setError(null);
    if (selectedIds.length === 0) return setError("请先选择至少一个目标账号再执行预检");
    const tagList = tags
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const coverMap: Record<string, string> = {};
    if (cover169.trim()) coverMap["16:9"] = cover169.trim();
    if (cover34.trim()) coverMap["3:4"] = cover34.trim();
    const res = await sauApi.validateBatch({
      title: title.trim(),
      description: description.trim(),
      tags: tagList,
      cover_map: coverMap,
      scheduled_at: scheduledAt.trim() || null,
      dry_run: dryRun,
      allow_high_risk_auto_publish: allowHighRisk,
      account_ids: selectedIds,
    });
    setPreflight(res);
  };

  const toggleAccount = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    );
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!videoPath.trim()) return setError("请填写本地视频路径");
    if (selectedIds.length === 0) return setError("请至少选择一个目标账号");

    const effectiveSha =
      videoSha.trim() ||
      `ui_${Math.random().toString(16).slice(2)}_${Date.now().toString(16)}`;
    const tagList = tags
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const coverMap: Record<string, string> = {};
    if (cover169.trim()) coverMap["16:9"] = cover169.trim();
    if (cover34.trim()) coverMap["3:4"] = cover34.trim();

    setSubmitting(true);
    try {
      await sauApi.createBatch({
        title_hint: title.trim(),
        video_path: videoPath.trim(),
        video_sha256: effectiveSha,
        cover_map: coverMap,
        scheduled_at: scheduledAt.trim() || null,
        ai_declaration: aiDeclaration,
        dry_run: dryRun,
        allow_high_risk_auto_publish: allowHighRisk,
        jobs: selectedIds.map((account_id) => ({
          account_id,
          payload: {
            title: title.trim(),
            description: description.trim(),
            tags: tagList,
            ai_declaration: aiDeclaration,
            dry_run: dryRun,
          },
        })),
      });
      onSubmitted();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">新建投稿</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          支持幂等键防重投、多画幅封面映射与可选 <code className="rounded bg-muted px-1 py-0.5 text-xs">dry_run</code> 演练模式。
        </p>
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>稿件信息</CardTitle>
            <CardDescription>默认不勾选可选 AI 声明，避免普通实拍内容误标。</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label className="mb-1.5 block text-xs font-medium">视频文件路径 *</label>
                <Input
                  value={videoPath}
                  onChange={(e) => setVideoPath(e.target.value)}
                  placeholder="/path/to/video.mp4"
                />
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-medium">视频 SHA-256（可选，幂等去重）</label>
                <Input
                  value={videoSha}
                  onChange={(e) => setVideoSha(e.target.value)}
                  placeholder="留空自动生成临时键"
                />
              </div>
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-medium">标题</label>
              <Input
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="输入作品标题"
              />
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-medium">简介</label>
              <Textarea
                rows={3}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="输入作品简介或正文内容"
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label className="mb-1.5 block text-xs font-medium">标签（逗号分隔）</label>
                <Input
                  value={tags}
                  onChange={(e) => setTags(e.target.value)}
                  placeholder="AI, 效率工具, 创作者"
                />
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-medium">定时发布（ISO-8601 UTC，可选）</label>
                <Input
                  value={scheduledAt}
                  onChange={(e) => setScheduledAt(e.target.value)}
                  placeholder="2026-12-20T12:00:00Z"
                />
              </div>
            </div>

            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label className="mb-1.5 block text-xs font-medium">横版封面 16:9（可选）</label>
                <Input
                  value={cover169}
                  onChange={(e) => setCover169(e.target.value)}
                  placeholder="/path/to/cover-16x9.jpg"
                />
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-medium">竖版封面 3:4（可选）</label>
                <Input
                  value={cover34}
                  onChange={(e) => setCover34(e.target.value)}
                  placeholder="/path/to/cover-3x4.jpg"
                />
              </div>
            </div>
          </CardContent>
        </Card>

        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle>目标账号</CardTitle>
              <CardDescription>同平台多个账号将自动串行发布以降低风控。</CardDescription>
              {groups.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-2">
                  {groups.map((g) => (
                    <button
                      key={g.id}
                      type="button"
                      onClick={() => selectByGroup(g)}
                      className="rounded-md border border-border bg-secondary px-2 py-0.5 text-[11px] font-medium hover:border-foreground/30"
                    >
                      按组选择：{g.name}
                    </button>
                  ))}
                </div>
              )}
            </CardHeader>
            <CardContent className="space-y-2">
              {accounts.length === 0 ? (
                <p className="text-xs text-muted-foreground">请先前往「账号与分组」创建账号。</p>
              ) : (
                accounts.map((acc) => {
                  const active = selectedIds.includes(acc.id);
                  return (
                    <motion.button
                      key={acc.id}
                      type="button"
                      whileTap={{ scale: 0.985 }}
                      onClick={() => toggleAccount(acc.id)}
                      className={`flex w-full items-center justify-between rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                        active
                          ? "border-primary bg-primary/5 text-foreground"
                          : "border-border hover:border-foreground/25"
                      }`}
                    >
                      <div>
                        <div className="font-medium">{acc.display_name}</div>
                        <div className="text-[11px] text-muted-foreground">
                          {PLATFORM_LABELS[acc.platform] ?? acc.platform} · {acc.id}
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <Badge variant={acc.health_status === "ok" ? "success" : "secondary"}>
                          {acc.health_status === "ok" ? "就绪" : "待检查"}
                        </Badge>
                        {active && <Check className="h-3.5 w-3.5" />}
                      </div>
                    </motion.button>
                  );
                })
              )}
            </CardContent>
          </Card>

          <Card>
            <CardContent className="space-y-4 pt-5">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-xs font-medium">演练模式（dry_run）</div>
                  <div className="text-[11px] text-muted-foreground">仅模拟提交与回执，不发真实请求</div>
                </div>
                <Switch checked={dryRun} onCheckedChange={setDryRun} />
              </div>
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-xs font-medium">AI 生成内容声明</div>
                  <div className="text-[11px] text-muted-foreground">默认关闭，按需显式声明</div>
                </div>
                <Switch checked={aiDeclaration} onCheckedChange={setAiDeclaration} />
              </div>
              {hasXiaohongshu && !dryRun && (
                <div className="space-y-2 rounded-lg border border-amber-300 bg-amber-50/70 p-3 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
                  <div className="flex items-center gap-1.5 font-medium">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                    <span>小红书防风控保护已开启</span>
                  </div>
                  <p className="text-[11px] leading-relaxed opacity-90">
                    上游 #188/#289 与实测均有封禁/限发风险，默认禁止自动发布。仅在明确知晓风险时解锁。
                  </p>
                  <div className="flex items-center justify-between pt-1">
                    <span className="text-[11px] font-medium">我已了解风险，解锁本次自动发布</span>
                    <Switch checked={allowHighRisk} onCheckedChange={setAllowHighRisk} />
                  </div>
                </div>
              )}
              {preflight && (
                <div className="space-y-2 rounded-lg border border-border bg-muted/40 p-3 text-[11px]">
                  <div className="flex items-center gap-1.5 font-medium">
                    {preflight.ok ? (
                      <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                    ) : (
                      <AlertTriangle className="h-3.5 w-3.5 text-rose-600" />
                    )}
                    <span>{preflight.ok ? "预检通过（请留意软提醒）" : "存在平台限长/时间错误"}</span>
                  </div>
                  {preflight.accounts.map((item) => (
                    <div key={item.account_id} className="space-y-0.5 border-t border-border/60 pt-1.5">
                      <div className="font-medium">
                        {item.display_name} ({PLATFORM_LABELS[item.platform] ?? item.platform})
                      </div>
                      {item.errors.map((err, i) => (
                        <div key={i} className="text-rose-600 dark:text-rose-400">
                          • {err}
                        </div>
                      ))}
                      {item.warnings.map((w, i) => (
                        <div key={i} className="text-amber-700 dark:text-amber-300">
                          • {w}
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
              )}
              {error && (
                <p className="rounded-md bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:bg-rose-950/50 dark:text-rose-300">
                  {error}
                </p>
              )}
              <Button
                className="w-full"
                type="button"
                variant="outline"
                onClick={handlePreflight}
              >
                <ShieldCheck className="h-3.5 w-3.5" />
                执行平台规则预检
              </Button>
              <Button className="w-full" type="submit" disabled={submitting}>
                <Send className="h-3.5 w-3.5" />
                {submitting ? "正在提交..." : dryRun ? "提交演练批次" : "提交正式投稿"}
              </Button>
            </CardContent>
          </Card>
        </div>
      </div>
    </form>
  );
}
