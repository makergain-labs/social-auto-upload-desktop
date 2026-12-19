import { useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  Film,
  ImagePlus,
  Loader2,
  Send,
  ShieldCheck,
  UploadCloud,
  X,
} from "lucide-react";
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
  type MediaFileInfo,
  type PlatformPolicyItem,
  type PreflightResult,
} from "@/lib/api";
import {
  AccountScheduleOverride,
  SchedulePicker,
  type PublishMode,
} from "@/components/SchedulePicker";

type CoverRatioKey = "16:9" | "4:3" | "3:4";

const COVER_SLOTS: Array<{ key: CoverRatioKey; label: string; hint: string }> = [
  { key: "16:9", label: "16:9 横版", hint: "B 站 / YouTube" },
  { key: "4:3", label: "4:3 标准", hint: "抖音横版 / B 站" },
  { key: "3:4", label: "3:4 竖版", hint: "抖音 / 视频号 / 快手" },
];

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function detectImageRatio(file: File): Promise<{ ratioKey: CoverRatioKey; previewUrl: string }> {
  return new Promise((resolve) => {
    const previewUrl = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const r = img.naturalWidth / Math.max(1, img.naturalHeight);
      const ratioKey: CoverRatioKey = r >= 1.55 ? "16:9" : r >= 1.1 ? "4:3" : "3:4";
      resolve({ ratioKey, previewUrl });
    };
    img.onerror = () => resolve({ ratioKey: "16:9", previewUrl });
    img.src = previewUrl;
  });
}

export function PublishComposer({
  groups,
  accounts,
  policies,
  onSubmitted,
}: {
  groups: AccountGroup[];
  accounts: Account[];
  policies: Record<string, PlatformPolicyItem>;
  onSubmitted: () => void;
}) {
  const [videoPath, setVideoPath] = useState("");
  const [videoSha, setVideoSha] = useState("");
  const [videoMeta, setVideoMeta] = useState<MediaFileInfo | null>(null);
  const [covers, setCovers] = useState<
    Partial<Record<CoverRatioKey, { path: string; name: string; previewUrl?: string }>>
  >({});
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [tags, setTags] = useState("");
  const [publishMode, setPublishMode] = useState<PublishMode>("automatic");
  const [scheduledAt, setScheduledAt] = useState<string | null>(null);
  const [accountSchedules, setAccountSchedules] = useState<Record<string, string | undefined>>({});
  const [aiDeclaration, setAiDeclaration] = useState(false);
  const [dryRun, setDryRun] = useState(true);
  const [allowHighRisk, setAllowHighRisk] = useState(false);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [preflight, setPreflight] = useState<PreflightResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [ingesting, setIngesting] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const [showManualPaths, setShowManualPaths] = useState(false);

  const mainInputRef = useRef<HTMLInputElement | null>(null);
  const coverInputRefs = useRef<Partial<Record<CoverRatioKey, HTMLInputElement | null>>>({});

  const hasXiaohongshu = selectedIds.some(
    (id) => accounts.find((a) => a.id === id)?.platform === "xiaohongshu",
  );
  const selectedPlatforms = Array.from(
    new Set(
      selectedIds
        .map((id) => accounts.find((a) => a.id === id)?.platform)
        .filter((p): p is string => Boolean(p)),
    ),
  );

  const buildCoverMap = useCallback((): Record<string, string> => {
    const map: Record<string, string> = {};
    for (const slot of COVER_SLOTS) {
      const p = covers[slot.key]?.path?.trim();
      if (p) map[slot.key] = p;
    }
    return map;
  }, [covers]);

  const applyVideoInfo = useCallback((info: MediaFileInfo) => {
    setVideoMeta(info);
    setVideoPath(info.path);
    setVideoSha(info.sha256);
    setTitle((prev) => (prev.trim() ? prev : info.suggested_title));
  }, []);

  const handleBrowserFiles = useCallback(
    async (files: FileList | File[], forcedCoverSlot?: CoverRatioKey) => {
      const list = Array.from(files);
      if (list.length === 0) return;
      setError(null);
      setIngesting(true);
      try {
        for (const file of list) {
          const info = await sauApi.intakeMediaFile(file);
          if (forcedCoverSlot || info.kind === "image" || file.type.startsWith("image/")) {
            const { ratioKey, previewUrl } = await detectImageRatio(file);
            const targetKey = forcedCoverSlot ?? ratioKey;
            setCovers((prev) => {
              const old = prev[targetKey]?.previewUrl;
              if (old) URL.revokeObjectURL(old);
              return {
                ...prev,
                [targetKey]: { path: info.path, name: info.filename, previewUrl },
              };
            });
          } else {
            applyVideoInfo(info);
          }
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setIngesting(false);
      }
    },
    [applyVideoInfo],
  );

  // Native Tauri v2 zero-copy drag-and-drop (safe dynamic import so browser dev never breaks)
  useEffect(() => {
    if (typeof window === "undefined" || !("__TAURI_INTERNALS__" in window)) return;
    let unlisten: (() => void) | undefined;
    import("@tauri-apps/api/webview")
      .then(({ getCurrentWebview }) =>
        getCurrentWebview().onDragDropEvent(async (event) => {
          if (event.payload.type === "over" || event.payload.type === "enter") {
            setIsDragging(true);
          } else if (event.payload.type === "leave") {
            setIsDragging(false);
          } else if (event.payload.type === "drop") {
            setIsDragging(false);
            setIngesting(true);
            setError(null);
            try {
              for (const path of event.payload.paths) {
                const info = await sauApi.inspectLocalMedia(path);
                if (info.kind === "image") {
                  setCovers((prev) => {
                    const slot: CoverRatioKey = !prev["16:9"]
                      ? "16:9"
                      : !prev["3:4"]
                        ? "3:4"
                        : "4:3";
                    return { ...prev, [slot]: { path: info.path, name: info.filename } };
                  });
                } else {
                  applyVideoInfo(info);
                }
              }
            } catch (err) {
              setError(err instanceof Error ? err.message : String(err));
            } finally {
              setIngesting(false);
            }
          }
        }),
      )
      .then((fn) => {
        unlisten = fn;
      })
      .catch(() => {});
    return () => {
      if (unlisten) unlisten();
    };
  }, [applyVideoInfo]);

  const toggleAccount = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    );
  };

  const selectByGroup = (group: AccountGroup) => {
    const excluded = new Set(group.excluded_platforms ?? []);
    const memberIds = new Set(group.account_ids ?? []);
    const ids = accounts
      .filter((a) => memberIds.has(a.id) && !excluded.has(a.platform))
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
    const platformScheduledAt: Record<string, string> = {};
    if (publishMode === "scheduled") {
      for (const id of selectedIds) {
        if (accountSchedules[id]) platformScheduledAt[id] = accountSchedules[id]!;
      }
    }
    const res = await sauApi.validateBatch({
      title: title.trim(),
      description: description.trim(),
      tags: tagList,
      cover_map: buildCoverMap(),
      scheduled_at: publishMode === "scheduled" ? scheduledAt : null,
      platform_scheduled_at: platformScheduledAt,
      dry_run: dryRun,
      allow_high_risk_auto_publish: allowHighRisk,
      account_ids: selectedIds,
    });
    setPreflight(res);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!videoPath.trim()) return setError("请拖入或选择视频文件");
    if (selectedIds.length === 0) return setError("请至少选择一个目标账号");
    if (publishMode === "scheduled" && !scheduledAt) {
      return setError("请选择定时发布时间，或切换到「立即发布」");
    }

    const effectiveSha =
      videoSha.trim() ||
      `ui_${Math.random().toString(16).slice(2)}_${Date.now().toString(16)}`;
    const tagList = tags
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);

    setSubmitting(true);
    try {
      await sauApi.createBatch({
        title_hint: title.trim(),
        video_path: videoPath.trim(),
        video_sha256: effectiveSha,
        cover_map: buildCoverMap(),
        scheduled_at: publishMode === "scheduled" ? scheduledAt : null,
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
            publish_mode: publishMode,
            scheduled_at:
              publishMode === "scheduled"
                ? (accountSchedules[account_id] ?? scheduledAt)
                : null,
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

  const clearVideo = () => {
    setVideoMeta(null);
    setVideoPath("");
    setVideoSha("");
  };

  const clearCover = (key: CoverRatioKey) => {
    setCovers((prev) => {
      const old = prev[key]?.previewUrl;
      if (old) URL.revokeObjectURL(old);
      const next = { ...prev };
      delete next[key];
      return next;
    });
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">新建投稿</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          直接把视频和封面拖进来，自动识别比例并校验防重复投稿；支持立即发、定时发与仅填表手动发。
        </p>
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>素材与稿件信息</CardTitle>
            <CardDescription>默认不勾选可选 AI 声明，避免普通实拍内容误标。</CardDescription>
          </CardHeader>
          <CardContent className="space-y-5">
            {/* Primary Drag & Drop Zone */}
            <input
              ref={mainInputRef}
              type="file"
              multiple
              accept="video/*,image/*"
              className="hidden"
              onChange={(e) => {
                if (e.target.files) void handleBrowserFiles(e.target.files);
                e.target.value = "";
              }}
            />

            <motion.div
              animate={isDragging ? { scale: 1.01 } : { scale: 1 }}
              transition={{ type: "spring", stiffness: 420, damping: 28 }}
              onClick={() => mainInputRef.current?.click()}
              onDragEnter={(e) => {
                e.preventDefault();
                e.stopPropagation();
                setIsDragging(true);
              }}
              onDragOver={(e) => {
                e.preventDefault();
                e.stopPropagation();
                setIsDragging(true);
              }}
              onDragLeave={(e) => {
                e.preventDefault();
                e.stopPropagation();
                if (e.currentTarget === e.target) setIsDragging(false);
              }}
              onDrop={(e) => {
                e.preventDefault();
                e.stopPropagation();
                setIsDragging(false);
                if (e.dataTransfer.files?.length) {
                  void handleBrowserFiles(e.dataTransfer.files);
                }
              }}
              className={`group relative cursor-pointer rounded-xl border-2 border-dashed p-6 text-center transition-all ${
                isDragging
                  ? "border-[var(--brand)] bg-[var(--brand)]/5 shadow-[0_0_0_4px_color-mix(in_oklch,var(--brand)_14%,transparent)]"
                  : videoPath
                    ? "border-emerald-300/80 bg-emerald-50/40 dark:border-emerald-900 dark:bg-emerald-950/20"
                    : "border-border bg-surface-subtle/60 hover:border-foreground/30 hover:bg-surface-subtle"
              }`}
            >
              <AnimatePresence mode="wait">
                {ingesting ? (
                  <motion.div
                    key="loading"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    className="flex flex-col items-center gap-2 py-2"
                  >
                    <Loader2 className="h-7 w-7 animate-spin text-[var(--brand)]" />
                    <div className="text-sm font-medium">正在读取文件并计算 SHA-256...</div>
                  </motion.div>
                ) : videoMeta ? (
                  <motion.div
                    key="ready"
                    initial={{ opacity: 0, y: 4 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0 }}
                    className="flex flex-wrap items-center justify-between gap-3 text-left"
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-700 dark:text-emerald-300">
                        <Film className="h-5 w-5" />
                      </div>
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium">{videoMeta.filename}</div>
                        <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                          <span>{formatBytes(videoMeta.size_bytes)}</span>
                          <Badge variant="success">文件已校验 · 防重复投稿</Badge>
                        </div>
                      </div>
                    </div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      onClick={(e) => {
                        e.stopPropagation();
                        clearVideo();
                      }}
                      title="移除视频"
                    >
                      <X className="h-4 w-4" />
                    </Button>
                  </motion.div>
                ) : (
                  <motion.div
                    key="empty"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    className="flex flex-col items-center gap-2 py-2"
                  >
                    <motion.div
                      animate={isDragging ? { y: -4 } : { y: 0 }}
                      className="flex h-11 w-11 items-center justify-center rounded-xl border border-border bg-card shadow-xs"
                    >
                      <UploadCloud className="h-5 w-5 text-foreground" />
                    </motion.div>
                    <div className="text-sm font-medium">
                      {isDragging ? "松开即可导入视频 / 封面" : "拖入视频或封面图片到这里，或点击选择"}
                    </div>
                    <div className="text-xs text-muted-foreground">
                      支持同时拖入 MP4 / MOV 与多比例封面（JPG / PNG / WebP）
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </motion.div>

            {/* Multi-ratio Cover Drop Slots */}
            <div className="grid gap-3 sm:grid-cols-3">
              {COVER_SLOTS.map((slot) => {
                const entry = covers[slot.key];
                return (
                  <div
                    key={slot.key}
                    onClick={() => coverInputRefs.current[slot.key]?.click()}
                    onDragOver={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                    }}
                    onDrop={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      if (e.dataTransfer.files?.length) {
                        void handleBrowserFiles(e.dataTransfer.files, slot.key);
                      }
                    }}
                    className="group relative flex h-24 cursor-pointer flex-col items-center justify-center overflow-hidden rounded-lg border border-dashed border-border bg-surface-subtle/50 px-2 text-center transition-colors hover:border-foreground/30"
                  >
                    <input
                      ref={(el) => {
                        coverInputRefs.current[slot.key] = el;
                      }}
                      type="file"
                      accept="image/*"
                      className="hidden"
                      onChange={(e) => {
                        if (e.target.files) void handleBrowserFiles(e.target.files, slot.key);
                        e.target.value = "";
                      }}
                    />
                    {entry ? (
                      <>
                        {entry.previewUrl ? (
                          <img
                            src={entry.previewUrl}
                            alt={slot.label}
                            className="absolute inset-0 h-full w-full object-cover opacity-90"
                          />
                        ) : null}
                        <div className="absolute inset-x-0 bottom-0 flex items-center justify-between bg-black/55 px-2 py-1 text-[10px] text-white backdrop-blur-[2px]">
                          <span className="truncate">{slot.label} · {entry.name}</span>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              clearCover(slot.key);
                            }}
                            className="ml-1 rounded p-0.5 hover:bg-white/20"
                          >
                            <X className="h-3 w-3" />
                          </button>
                        </div>
                      </>
                    ) : (
                      <>
                        <ImagePlus className="mb-1 h-4 w-4 text-muted-foreground group-hover:text-foreground" />
                        <div className="text-[11px] font-medium">{slot.label}</div>
                        <div className="text-[10px] text-muted-foreground">{slot.hint}</div>
                      </>
                    )}
                  </div>
                );
              })}
            </div>

            {/* Optional collapsible manual path override */}
            <div>
              <button
                type="button"
                onClick={() => setShowManualPaths((v) => !v)}
                className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
              >
                <ChevronDown
                  className={`h-3.5 w-3.5 transition-transform ${showManualPaths ? "rotate-180" : ""}`}
                />
                手动输入本地路径 / SHA-256（高级）
              </button>
              <AnimatePresence>
                {showManualPaths && (
                  <motion.div
                    initial={{ height: 0, opacity: 0 }}
                    animate={{ height: "auto", opacity: 1 }}
                    exit={{ height: 0, opacity: 0 }}
                    className="overflow-hidden"
                  >
                    <div className="mt-3 grid gap-3 sm:grid-cols-2">
                      <Input
                        value={videoPath}
                        onChange={(e) => setVideoPath(e.target.value)}
                        placeholder="/path/to/video.mp4"
                      />
                      <Input
                        value={videoSha}
                        onChange={(e) => setVideoSha(e.target.value)}
                        placeholder="视频 SHA-256（留空自动生成）"
                      />
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-medium">标题</label>
              <Input
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="拖入视频后自动填入文件名，可按需修改"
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

            <div>
              <label className="mb-1.5 block text-xs font-medium">标签（逗号分隔）</label>
              <Input
                value={tags}
                onChange={(e) => setTags(e.target.value)}
                placeholder="AI, 效率工具, 创作者"
              />
            </div>

            <SchedulePicker
              mode={publishMode}
              onModeChange={setPublishMode}
              scheduledAt={scheduledAt}
              onScheduledAtChange={setScheduledAt}
              selectedPlatforms={selectedPlatforms}
              policies={policies}
            />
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
                  const step5 = policies[acc.platform]?.schedule_minute_step === 5;
                  return (
                    <div
                      key={acc.id}
                      className={`rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                        active
                          ? "border-primary bg-primary/5 text-foreground"
                          : "border-border hover:border-foreground/25"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => toggleAccount(acc.id)}
                        className="flex w-full items-center justify-between text-left"
                      >
                        <div>
                          <div className="font-medium">{acc.display_name}</div>
                          <div className="text-[11px] text-muted-foreground">
                            {PLATFORM_LABELS[acc.platform] ?? acc.platform}
                          </div>
                        </div>
                        <div className="flex items-center gap-2">
                          <Badge variant={acc.health_status === "ok" ? "success" : "secondary"}>
                            {acc.health_status === "ok" ? "就绪" : "待登录"}
                          </Badge>
                          {active && <Check className="h-3.5 w-3.5" />}
                        </div>
                      </button>
                      {active && publishMode === "scheduled" && (
                        <AccountScheduleOverride
                          common={scheduledAt}
                          override={accountSchedules[acc.id]}
                          step5={step5}
                          onChange={(nextIso) =>
                            setAccountSchedules((prev) => {
                              const copy = { ...prev };
                              if (nextIso === undefined) delete copy[acc.id];
                              else copy[acc.id] = nextIso;
                              return copy;
                            })
                          }
                        />
                      )}
                    </div>
                  );
                })
              )}
            </CardContent>
          </Card>

          <Card>
            <CardContent className="space-y-4 pt-5">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-xs font-medium">试跑模式</div>
                  <div className="text-[11px] text-muted-foreground">仅模拟流程与检查，不会真正发稿</div>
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
                    该平台风控较严，存在限发或封禁风险，默认禁止自动发布。仅在明确知晓风险时解锁。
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
              <Button className="w-full" type="button" variant="outline" onClick={handlePreflight}>
                <ShieldCheck className="h-3.5 w-3.5" />
                发布前检查
              </Button>
              <Button className="w-full" type="submit" disabled={submitting || ingesting}>
                <Send className="h-3.5 w-3.5" />
                {submitting
                  ? "正在提交..."
                  : dryRun
                    ? "开始试跑"
                    : publishMode === "scheduled"
                      ? "提交定时发布"
                      : publishMode === "manual"
                        ? "上传并填表"
                        : "立即发布"}
              </Button>
            </CardContent>
          </Card>
        </div>
      </div>
    </form>
  );
}
