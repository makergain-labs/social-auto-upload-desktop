import { useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  FileText,
  Film,
  ImagePlus,
  Images,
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
import { TabsBar } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  ARTICLE_THEMES,
  MarkdownPreview,
  type ArticleTheme,
} from "@/components/MarkdownPreview";
import {
  CONTENT_TYPE_LABELS,
  PLATFORM_CATALOG,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
  type ContentType,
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

const PLATFORM_SUPPORTED_MAP: Record<string, ContentType[]> = Object.fromEntries(
  PLATFORM_CATALOG.map((p) => [p.key, p.supportedContentTypes]),
);

function supportsContentType(platform: string, ct: ContentType): boolean {
  const list = PLATFORM_SUPPORTED_MAP[platform];
  return list ? list.includes(ct) : ct === "video";
}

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

interface GalleryImage {
  path: string;
  name: string;
  sha256: string;
  previewUrl?: string;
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
  const [contentType, setContentType] = useState<ContentType>("video");

  // Video mode state
  const [videoPath, setVideoPath] = useState("");
  const [videoSha, setVideoSha] = useState("");
  const [videoMeta, setVideoMeta] = useState<MediaFileInfo | null>(null);
  const [covers, setCovers] = useState<
    Partial<Record<CoverRatioKey, { path: string; name: string; previewUrl?: string }>>
  >({});

  // Image note mode state
  const [noteImages, setNoteImages] = useState<GalleryImage[]>([]);

  // Article mode state
  const [articleBody, setArticleBody] = useState("");
  const [articleTheme, setArticleTheme] = useState<ArticleTheme>("modern");
  const [articleView, setArticleView] = useState<"split" | "edit" | "preview">("split");
  const [articleFileName, setArticleFileName] = useState<string | null>(null);
  const [articleAssets, setArticleAssets] = useState<Array<{ path: string; name: string }>>([]);

  // Platform-specific optional parameters
  const [showPlatformParams, setShowPlatformParams] = useState(false);
  const [shortTitle, setShortTitle] = useState("");
  const [category, setCategory] = useState("");
  const [originality, setOriginality] = useState("");
  const [repostSource, setRepostSource] = useState("");
  const [creationStatement, setCreationStatement] = useState("");
  const [articleAuthor, setArticleAuthor] = useState("");
  const [coverIndex, setCoverIndex] = useState("");
  const [channelName, setChannelName] = useState("");
  const [paidPromotion, setPaidPromotion] = useState(false);
  const [saveDraft, setSaveDraft] = useState(false);

  // Common metadata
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
  const [selectedGroupIds, setSelectedGroupIds] = useState<string[]>([]);
  const [preflight, setPreflight] = useState<PreflightResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [ingesting, setIngesting] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const [showManualPaths, setShowManualPaths] = useState(false);

  const mainInputRef = useRef<HTMLInputElement | null>(null);
  const noteInputRef = useRef<HTMLInputElement | null>(null);
  const articleInputRef = useRef<HTMLInputElement | null>(null);
  const articleAssetInputRef = useRef<HTMLInputElement | null>(null);
  const coverInputRefs = useRef<Partial<Record<CoverRatioKey, HTMLInputElement | null>>>({});

  const selectedPlatforms = Array.from(
    new Set(
      selectedIds
        .map((id) => accounts.find((a) => a.id === id)?.platform)
        .filter((p): p is string => Boolean(p)),
    ),
  );
  const hasXiaohongshu = selectedPlatforms.includes("xiaohongshu");
  const hasTencent = selectedPlatforms.includes("tencent");
  const hasYoutube = selectedPlatforms.includes("youtube");
  const needsCategory = selectedPlatforms.some((p) => ["bilibili", "dayu", "zhihu"].includes(p));
  const needsDeclaration = selectedPlatforms.some((p) =>
    ["zhihu", "dayu", "baijiahao", "wechat"].includes(p),
  );
  const categorySuggestions = Array.from(
    new Set(
      selectedPlatforms.flatMap((p) => policies[p]?.categories ?? []),
    ),
  );
  const hasAnyExtraParam =
    hasTencent || hasYoutube || needsCategory || needsDeclaration || contentType === "article";

  // Automatically deselect accounts that don't support the newly chosen content type
  const handleSwitchContentType = (next: ContentType) => {
    setContentType(next);
    setPreflight(null);
    setError(null);
    setSelectedIds((prev) =>
      prev.filter((id) => {
        const acc = accounts.find((a) => a.id === id);
        return acc ? supportsContentType(acc.platform, next) : false;
      }),
    );
  };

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
    async (
      files: FileList | File[],
      opts?: { forcedCoverSlot?: CoverRatioKey; target?: "video" | "note" | "article" },
    ) => {
      const list = Array.from(files);
      if (list.length === 0) return;
      setError(null);
      setIngesting(true);
      const targetMode = opts?.target ?? contentType;
      try {
        for (const file of list) {
          const info = await sauApi.intakeMediaFile(file);
          if (targetMode === "article" && (info.kind === "article" || /\.(md|markdown|html|htm|txt)$/i.test(file.name))) {
            const text = info.text_content ?? (await file.text());
            setArticleBody(text);
            setArticleFileName(info.filename);
            setTitle((prev) => (prev.trim() ? prev : info.suggested_title));
          } else if (targetMode === "note" && (info.kind === "image" || file.type.startsWith("image/"))) {
            const previewUrl = URL.createObjectURL(file);
            setNoteImages((prev) => [
              ...prev,
              { path: info.path, name: info.filename, sha256: info.sha256, previewUrl },
            ]);
          } else if (opts?.forcedCoverSlot || info.kind === "image" || file.type.startsWith("image/")) {
            const { ratioKey, previewUrl } = await detectImageRatio(file);
            const targetKey = opts?.forcedCoverSlot ?? ratioKey;
            setCovers((prev) => {
              const old = prev[targetKey]?.previewUrl;
              if (old) URL.revokeObjectURL(old);
              return {
                ...prev,
                [targetKey]: { path: info.path, name: info.filename, previewUrl },
              };
            });
          } else if (info.kind === "article") {
            const text = info.text_content ?? (await file.text());
            setContentType("article");
            setArticleBody(text);
            setArticleFileName(info.filename);
            setTitle((prev) => (prev.trim() ? prev : info.suggested_title));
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
    [applyVideoInfo, contentType],
  );

  // Native Tauri v2 zero-copy drag-and-drop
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
                if (info.kind === "article") {
                  setContentType("article");
                  setArticleBody(info.text_content ?? "");
                  setArticleFileName(info.filename);
                  setTitle((prev) => (prev.trim() ? prev : info.suggested_title));
                } else if (info.kind === "image") {
                  if (contentType === "image_note") {
                    setNoteImages((prev) => [
                      ...prev,
                      { path: info.path, name: info.filename, sha256: info.sha256 },
                    ]);
                  } else {
                    setCovers((prev) => {
                      const slot: CoverRatioKey = !prev["16:9"]
                        ? "16:9"
                        : !prev["3:4"]
                          ? "3:4"
                          : "4:3";
                      return { ...prev, [slot]: { path: info.path, name: info.filename } };
                    });
                  }
                } else {
                  setContentType("video");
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
  }, [applyVideoInfo, contentType]);

  const toggleAccount = (id: string) => {
    const acc = accounts.find((a) => a.id === id);
    if (!acc || !supportsContentType(acc.platform, contentType)) return;
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    );
  };

  const selectByGroup = (group: AccountGroup) => {
    const excluded = new Set(group.excluded_platforms ?? []);
    const memberIds = new Set(group.account_ids ?? []);
    const ids = accounts
      .filter(
        (a) =>
          memberIds.has(a.id) &&
          !excluded.has(a.platform) &&
          supportsContentType(a.platform, contentType),
      )
      .map((a) => a.id);
    setSelectedIds(ids);
    setSelectedGroupIds([group.id]);
    if (!tags.trim() && group.default_tags.length > 0) {
      setTags(group.default_tags.join(", "));
    }
    setPreflight(null);
  };

  const moveNoteImage = (idx: number, dir: -1 | 1) => {
    setNoteImages((prev) => {
      const next = [...prev];
      const target = idx + dir;
      if (target < 0 || target >= next.length) return prev;
      [next[idx], next[target]] = [next[target], next[idx]];
      return next;
    });
  };

  const removeNoteImage = (idx: number) => {
    setNoteImages((prev) => {
      const target = prev[idx];
      if (target?.previewUrl) URL.revokeObjectURL(target.previewUrl);
      return prev.filter((_, i) => i !== idx);
    });
  };

  const handleInsertArticleImages = async (files: FileList) => {
    setError(null);
    setIngesting(true);
    try {
      const additions: Array<{ path: string; name: string }> = [];
      const snippets: string[] = [];
      for (const file of Array.from(files)) {
        const info = await sauApi.intakeMediaFile(file);
        additions.push({ path: info.path, name: info.filename });
        snippets.push(`![${info.suggested_title || info.filename}](${info.path})`);
      }
      setArticleAssets((prev) => [...prev, ...additions]);
      setArticleBody((prev) => (prev.trim() ? `${prev.trimEnd()}\n\n${snippets.join("\n\n")}\n` : `${snippets.join("\n\n")}\n`));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setIngesting(false);
    }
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
      content_type: contentType,
      media_paths: contentType === "image_note" ? noteImages.map((i) => i.path) : [],
      content_body: contentType === "article" ? articleBody : "",
      title: title.trim(),
      short_title: shortTitle.trim() || null,
      category: category.trim() || null,
      originality: originality || null,
      creation_statement: creationStatement || null,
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

    if (contentType === "video" && !videoPath.trim()) {
      return setError("请拖入或选择视频文件");
    }
    if (contentType === "image_note" && noteImages.length === 0) {
      return setError("请至少拖入或添加 1 张图片");
    }
    if (contentType === "article" && !articleBody.trim()) {
      return setError("请输入文章正文或拖入 Markdown / HTML 文件");
    }
    if (selectedIds.length === 0) {
      return setError("请至少选择一个支持当前形态的目标账号");
    }
    if (publishMode === "scheduled" && !scheduledAt) {
      return setError("请选择定时发布时间，或切换到「立即发布」");
    }

    const tagList = tags
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);

    // Derive group_ids: explicit selectedGroupIds if user clicked 按组选择, else leave empty
    // so backend analytics also resolves memberships cleanly.
    const coverMap = buildCoverMap();
    const bodyPayload: Record<string, unknown> = {
      title_hint: title.trim(),
      content_type: contentType,
      cover_map: coverMap,
      scheduled_at: publishMode === "scheduled" ? scheduledAt : null,
      ai_declaration: aiDeclaration,
      dry_run: dryRun,
      allow_high_risk_auto_publish: allowHighRisk,
      group_ids: selectedGroupIds,
      jobs: selectedIds.map((account_id) => ({
        account_id,
        payload: {
          title: title.trim(),
          short_title: shortTitle.trim() || null,
          description: description.trim(),
          digest: contentType === "article" ? (description.trim() || null) : null,
          author: articleAuthor.trim() || null,
          cover_index: coverIndex ? Number(coverIndex) : null,
          article_assets: contentType === "article" ? articleAssets.map((a) => a.path) : [],
          category: category.trim() || null,
          originality: originality || null,
          repost_source: repostSource.trim() || null,
          creation_statement: creationStatement || null,
          channel_name: channelName.trim() || null,
          paid_promotion: paidPromotion,
          save_draft: saveDraft || publishMode === "manual",
          tags: tagList,
          ai_declaration: aiDeclaration,
          dry_run: dryRun,
          publish_mode: publishMode,
          content_type: contentType,
          scheduled_at:
            publishMode === "scheduled"
              ? (accountSchedules[account_id] ?? scheduledAt)
              : null,
        },
      })),
    };

    if (contentType === "video") {
      bodyPayload.video_path = videoPath.trim();
      bodyPayload.video_sha256 =
        videoSha.trim() || `ui_${Math.random().toString(16).slice(2)}_${Date.now().toString(16)}`;
    } else if (contentType === "image_note") {
      bodyPayload.media_paths = noteImages.map((i) => i.path);
      bodyPayload.content_body = description.trim();
    } else {
      bodyPayload.content_body = articleBody;
      bodyPayload.article_theme = articleTheme;
    }

    setSubmitting(true);
    try {
      await sauApi.createBatch(bodyPayload);
      onSubmitted();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const supportedCount = accounts.filter((a) => supportsContentType(a.platform, contentType)).length;

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      {/* Header + Content type switcher */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">新建投稿</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            支持视频、图文笔记与长文章三种形态，右侧账号列表自动筛选可发布的平台。
          </p>
        </div>
        <TabsBar
          layoutId="composer-content-type"
          value={contentType}
          onChange={(v) => handleSwitchContentType(v as ContentType)}
          options={[
            { value: "video", label: "视频" },
            { value: "image_note", label: "图文" },
            { value: "article", label: "文章" },
          ]}
        />
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              {contentType === "video" && <Film className="h-4 w-4" />}
              {contentType === "image_note" && <Images className="h-4 w-4" />}
              {contentType === "article" && <FileText className="h-4 w-4" />}
              <span>
                {CONTENT_TYPE_LABELS[contentType]}素材与稿件信息
              </span>
            </CardTitle>
            <CardDescription>
              {contentType === "video"
                ? "直接把视频和封面拖进来，自动识别比例并校验防重复投稿。"
                : contentType === "image_note"
                  ? "支持一次性拖入多张图片并调整顺序，第一张图片默认作为封面。"
                  : "在线编写 Markdown 或直接拖入 .md / .html 文件，实时预览四种排版主题。"}
            </CardDescription>
          </CardHeader>

          <CardContent className="space-y-5">
            <AnimatePresence mode="wait">
              {contentType === "video" && (
                <motion.div
                  key="pane-video"
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -4 }}
                  transition={{ duration: 0.14 }}
                  className="space-y-4"
                >
                  <input
                    ref={mainInputRef}
                    type="file"
                    multiple
                    accept="video/*,image/*"
                    className="hidden"
                    onChange={(e) => {
                      if (e.target.files) void handleBrowserFiles(e.target.files, { target: "video" });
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
                        void handleBrowserFiles(e.dataTransfer.files, { target: "video" });
                      }
                    }}
                    className={`group relative cursor-pointer rounded-xl border-2 border-dashed p-6 text-center transition-all ${
                      isDragging
                        ? "border-[var(--brand)] bg-[var(--brand)]/5"
                        : videoPath
                          ? "border-emerald-300/80 bg-emerald-50/40 dark:border-emerald-900 dark:bg-emerald-950/20"
                          : "border-border bg-surface-subtle/60 hover:border-foreground/30 hover:bg-surface-subtle"
                    }`}
                  >
                    {ingesting ? (
                      <div className="flex flex-col items-center gap-2 py-2">
                        <Loader2 className="h-7 w-7 animate-spin text-[var(--brand)]" />
                        <div className="text-sm font-medium">正在导入文件并校验防重复...</div>
                      </div>
                    ) : videoMeta ? (
                      <div className="flex flex-wrap items-center justify-between gap-3 text-left">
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
                            setVideoMeta(null);
                            setVideoPath("");
                            setVideoSha("");
                          }}
                          title="移除视频"
                        >
                          <X className="h-4 w-4" />
                        </Button>
                      </div>
                    ) : (
                      <div className="flex flex-col items-center gap-2 py-2">
                        <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-border bg-card shadow-xs">
                          <UploadCloud className="h-5 w-5 text-foreground" />
                        </div>
                        <div className="text-sm font-medium">
                          {isDragging ? "松开即可导入视频 / 封面" : "拖入视频或封面图片到这里，或点击选择"}
                        </div>
                        <div className="text-xs text-muted-foreground">
                          支持 MP4 / MOV 与多比例封面（JPG / PNG / WebP）
                        </div>
                      </div>
                    )}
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
                              void handleBrowserFiles(e.dataTransfer.files, {
                                forcedCoverSlot: slot.key,
                              });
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
                              if (e.target.files) {
                                void handleBrowserFiles(e.target.files, {
                                  forcedCoverSlot: slot.key,
                                });
                              }
                              e.target.value = "";
                            }}
                          />
                          {entry ? (
                            <>
                              {entry.previewUrl && (
                                <img
                                  src={entry.previewUrl}
                                  alt={slot.label}
                                  className="absolute inset-0 h-full w-full object-cover opacity-90"
                                />
                              )}
                              <div className="absolute inset-x-0 bottom-0 flex items-center justify-between bg-black/55 px-2 py-1 text-[10px] text-white backdrop-blur-[2px]">
                                <span className="truncate">
                                  {slot.label} · {entry.name}
                                </span>
                                <button
                                  type="button"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setCovers((prev) => {
                                      const old = prev[slot.key]?.previewUrl;
                                      if (old) URL.revokeObjectURL(old);
                                      const next = { ...prev };
                                      delete next[slot.key];
                                      return next;
                                    });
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

                  {/* Optional manual path */}
                  <div>
                    <button
                      type="button"
                      onClick={() => setShowManualPaths((v) => !v)}
                      className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                    >
                      <ChevronDown
                        className={`h-3.5 w-3.5 transition-transform ${showManualPaths ? "rotate-180" : ""}`}
                      />
                      手动输入本地文件路径（高级）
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
                              placeholder="视频校验值（留空自动生成）"
                            />
                          </div>
                        </motion.div>
                      )}
                    </AnimatePresence>
                  </div>
                </motion.div>
              )}

              {contentType === "image_note" && (
                <motion.div
                  key="pane-note"
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -4 }}
                  transition={{ duration: 0.14 }}
                  className="space-y-4"
                >
                  <input
                    ref={noteInputRef}
                    type="file"
                    multiple
                    accept="image/*"
                    className="hidden"
                    onChange={(e) => {
                      if (e.target.files) {
                        void handleBrowserFiles(e.target.files, { target: "note" });
                      }
                      e.target.value = "";
                    }}
                  />

                  <div
                    onDragOver={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      setIsDragging(true);
                    }}
                    onDragLeave={(e) => {
                      e.preventDefault();
                      if (e.currentTarget === e.target) setIsDragging(false);
                    }}
                    onDrop={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      setIsDragging(false);
                      if (e.dataTransfer.files?.length) {
                        void handleBrowserFiles(e.dataTransfer.files, { target: "note" });
                      }
                    }}
                    className={`rounded-xl border-2 border-dashed p-4 transition-colors ${
                      isDragging
                        ? "border-[var(--brand)] bg-[var(--brand)]/5"
                        : "border-border bg-surface-subtle/50"
                    }`}
                  >
                    {noteImages.length === 0 ? (
                      <button
                        type="button"
                        onClick={() => noteInputRef.current?.click()}
                        className="flex w-full flex-col items-center justify-center gap-2 py-8 text-center"
                      >
                        <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-border bg-card shadow-xs">
                          <Images className="h-5 w-5" />
                        </div>
                        <div className="text-sm font-medium">拖入多张图文图片，或点击批量选择</div>
                        <div className="text-xs text-muted-foreground">
                          支持 JPG / PNG / WebP，拖入后可自由调整展示顺序（第 1 张为封面）
                        </div>
                      </button>
                    ) : (
                      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                        {noteImages.map((img, idx) => (
                          <div
                            key={`${img.path}-${idx}`}
                            className="group relative overflow-hidden rounded-lg border border-border bg-card"
                          >
                            <div className="aspect-[3/4] w-full bg-muted">
                              {img.previewUrl ? (
                                <img
                                  src={img.previewUrl}
                                  alt={img.name}
                                  className="h-full w-full object-cover"
                                />
                              ) : (
                                <div className="flex h-full items-center justify-center px-2 text-center text-[11px] text-muted-foreground">
                                  {img.name}
                                </div>
                              )}
                            </div>
                            {idx === 0 && (
                              <span className="absolute left-1.5 top-1.5 rounded bg-black/70 px-1.5 py-0.5 text-[10px] font-medium text-white">
                                首图
                              </span>
                            )}
                            <button
                              type="button"
                              onClick={() => removeNoteImage(idx)}
                              className="absolute right-1.5 top-1.5 rounded bg-black/60 p-1 text-white opacity-90 hover:bg-black/80"
                              title="移除图片"
                            >
                              <X className="h-3 w-3" />
                            </button>
                            <div className="flex items-center justify-between border-t border-border/60 bg-card px-1.5 py-1">
                              <button
                                type="button"
                                disabled={idx === 0}
                                onClick={() => moveNoteImage(idx, -1)}
                                className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30"
                                title="前移"
                              >
                                <ArrowLeft className="h-3 w-3" />
                              </button>
                              <span className="truncate px-1 text-[10px] text-muted-foreground">
                                {idx + 1} / {noteImages.length}
                              </span>
                              <button
                                type="button"
                                disabled={idx === noteImages.length - 1}
                                onClick={() => moveNoteImage(idx, 1)}
                                className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30"
                                title="后移"
                              >
                                <ArrowRight className="h-3 w-3" />
                              </button>
                            </div>
                          </div>
                        ))}
                        <button
                          type="button"
                          onClick={() => noteInputRef.current?.click()}
                          className="flex aspect-[3/4] flex-col items-center justify-center gap-1.5 rounded-lg border border-dashed border-border bg-card/70 text-xs text-muted-foreground transition-colors hover:border-foreground/30 hover:text-foreground"
                        >
                          <ImagePlus className="h-5 w-5" />
                          <span>继续加图</span>
                        </button>
                      </div>
                    )}
                  </div>
                </motion.div>
              )}

              {contentType === "article" && (
                <motion.div
                  key="pane-article"
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -4 }}
                  transition={{ duration: 0.14 }}
                  className="space-y-4"
                >
                  <input
                    ref={articleInputRef}
                    type="file"
                    accept=".md,.markdown,.html,.htm,.txt,text/markdown,text/html,text/plain"
                    className="hidden"
                    onChange={(e) => {
                      if (e.target.files) {
                        void handleBrowserFiles(e.target.files, { target: "article" });
                      }
                      e.target.value = "";
                    }}
                  />

                  <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-surface-subtle/60 px-3 py-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="mr-1 text-[11px] text-muted-foreground">排版主题</span>
                      {ARTICLE_THEMES.map((t) => (
                        <button
                          key={t.key}
                          type="button"
                          onClick={() => setArticleTheme(t.key)}
                          title={t.hint}
                          className={`rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                            articleTheme === t.key
                              ? "border-primary bg-primary text-primary-foreground"
                              : "border-border bg-card text-muted-foreground hover:text-foreground"
                          }`}
                        >
                          {t.label}
                        </button>
                      ))}
                    </div>
                    <div className="flex items-center gap-2">
                      <TabsBar
                        layoutId="article-view-mode"
                        value={articleView}
                        onChange={(v) => setArticleView(v as "split" | "edit" | "preview")}
                        options={[
                          { value: "edit", label: "编辑" },
                          { value: "split", label: "分栏" },
                          { value: "preview", label: "预览" },
                        ]}
                      />
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => articleInputRef.current?.click()}
                      >
                        <UploadCloud className="h-3.5 w-3.5" />
                        导入文稿
                      </Button>
                      <input
                        ref={articleAssetInputRef}
                        type="file"
                        multiple
                        accept="image/*"
                        className="hidden"
                        onChange={(e) => {
                          if (e.target.files) void handleInsertArticleImages(e.target.files);
                          e.target.value = "";
                        }}
                      />
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => articleAssetInputRef.current?.click()}
                      >
                        <ImagePlus className="h-3.5 w-3.5" />
                        插入正文图片
                      </Button>
                    </div>
                  </div>

                  <div
                    onDragOver={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      setIsDragging(true);
                    }}
                    onDragLeave={(e) => {
                      e.preventDefault();
                      if (e.currentTarget === e.target) setIsDragging(false);
                    }}
                    onDrop={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      setIsDragging(false);
                      if (e.dataTransfer.files?.length) {
                        void handleBrowserFiles(e.dataTransfer.files, { target: "article" });
                      }
                    }}
                    className={`grid gap-3 ${articleView === "split" ? "md:grid-cols-2" : "grid-cols-1"}`}
                  >
                    {articleView !== "preview" && (
                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                          <span>Markdown / HTML 正文（支持直接拖入 .md / .html 文件）</span>
                          <span>{articleBody.length} 字</span>
                        </div>
                        <Textarea
                          rows={12}
                          value={articleBody}
                          onChange={(e) => setArticleBody(e.target.value)}
                          placeholder={"# 文章主标题\n\n在这里撰写正文，支持 **加粗**、`代码`、引用与列表..."}
                          className="font-mono text-xs leading-relaxed"
                        />
                        {articleFileName && (
                          <div className="text-[11px] text-muted-foreground">
                            已导入文稿：{articleFileName}
                          </div>
                        )}
                        {articleAssets.length > 0 && (
                          <div className="flex flex-wrap gap-1.5 pt-1">
                            {articleAssets.map((asset, idx) => (
                              <span
                                key={`${asset.path}-${idx}`}
                                className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-0.5 text-[10px] text-muted-foreground"
                              >
                                <span className="max-w-[140px] truncate">{asset.name}</span>
                                <button
                                  type="button"
                                  onClick={() =>
                                    setArticleAssets((prev) => prev.filter((_, i) => i !== idx))
                                  }
                                  className="hover:text-foreground"
                                  title="移除图片引用"
                                >
                                  <X className="h-2.5 w-2.5" />
                                </button>
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                    {articleView !== "edit" && (
                      <div className="space-y-1.5">
                        <div className="text-[11px] text-muted-foreground">实时排版预览</div>
                        <div className="max-h-[340px] overflow-y-auto">
                          <MarkdownPreview
                            content={articleBody}
                            theme={articleTheme}
                            title={title.trim()}
                          />
                        </div>
                      </div>
                    )}
                  </div>

                  {/* Optional 16:9 article cover */}
                  <div className="max-w-xs">
                    <div
                      onClick={() => coverInputRefs.current["16:9"]?.click()}
                      className="relative flex h-20 cursor-pointer items-center justify-center gap-2 overflow-hidden rounded-lg border border-dashed border-border bg-surface-subtle/50 px-3 text-xs text-muted-foreground hover:border-foreground/30"
                    >
                      <input
                        ref={(el) => {
                          coverInputRefs.current["16:9"] = el;
                        }}
                        type="file"
                        accept="image/*"
                        className="hidden"
                        onChange={(e) => {
                          if (e.target.files) {
                            void handleBrowserFiles(e.target.files, { forcedCoverSlot: "16:9" });
                          }
                          e.target.value = "";
                        }}
                      />
                      {covers["16:9"] ? (
                        <>
                          {covers["16:9"]?.previewUrl && (
                            <img
                              src={covers["16:9"]!.previewUrl}
                              alt="文章封面"
                              className="absolute inset-0 h-full w-full object-cover opacity-85"
                            />
                          )}
                          <span className="relative z-10 rounded bg-black/60 px-2 py-0.5 text-[11px] text-white">
                            已选封面 · {covers["16:9"]!.name}
                          </span>
                        </>
                      ) : (
                        <>
                          <ImagePlus className="h-4 w-4" />
                          <span>添加文章封面图（可选，建议 16:9）</span>
                        </>
                      )}
                    </div>
                  </div>
                </motion.div>
              )}
            </AnimatePresence>

            <div>
              <label className="mb-1.5 block text-xs font-medium">标题</label>
              <Input
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={
                  contentType === "article"
                    ? "输入文章标题"
                    : "拖入素材后自动填入文件名，可按需修改"
                }
              />
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-medium">
                {contentType === "image_note" ? "图文正文" : contentType === "article" ? "摘要（可选）" : "简介"}
              </label>
              <Textarea
                rows={3}
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder={
                  contentType === "image_note"
                    ? "输入图文笔记正文内容"
                    : contentType === "article"
                      ? "用于公众号、头条等平台的文章摘要"
                      : "输入作品简介"
                }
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

            {hasAnyExtraParam && (
              <div className="rounded-lg border border-border bg-surface-subtle/50 p-3">
                <button
                  type="button"
                  onClick={() => setShowPlatformParams((v) => !v)}
                  className="flex w-full items-center justify-between text-xs font-medium text-foreground"
                >
                  <span>平台专属参数（按当前所选平台自动匹配，均可选）</span>
                  <ChevronDown
                    className={`h-4 w-4 text-muted-foreground transition-transform ${showPlatformParams ? "rotate-180" : ""}`}
                  />
                </button>
                <AnimatePresence>
                  {showPlatformParams && (
                    <motion.div
                      initial={{ height: 0, opacity: 0 }}
                      animate={{ height: "auto", opacity: 1 }}
                      exit={{ height: 0, opacity: 0 }}
                      className="overflow-hidden"
                    >
                      <div className="mt-3 grid gap-3 sm:grid-cols-2">
                        {hasTencent && (
                          <div>
                            <label className="mb-1 block text-[11px] font-medium">
                              视频号短标题（6~16 字符）
                            </label>
                            <Input
                              value={shortTitle}
                              onChange={(e) => setShortTitle(e.target.value)}
                              placeholder="留空则不单独设置短标题"
                            />
                          </div>
                        )}
                        {needsCategory && (
                          <div>
                            <label className="mb-1 block text-[11px] font-medium">
                              分区 / 领域分类
                            </label>
                            <Input
                              list="sau-category-presets"
                              value={category}
                              onChange={(e) => setCategory(e.target.value)}
                              placeholder="如：科技 / 人工智能 / 数码"
                            />
                            <datalist id="sau-category-presets">
                              {categorySuggestions.map((c) => (
                                <option key={c} value={c} />
                              ))}
                            </datalist>
                          </div>
                        )}
                        {needsDeclaration && (
                          <>
                            <div>
                              <label className="mb-1 block text-[11px] font-medium">
                                原创 / 转载
                              </label>
                              <select
                                value={originality}
                                onChange={(e) => setOriginality(e.target.value)}
                                className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-xs"
                              >
                                <option value="">不单独声明</option>
                                <option value="original">原创</option>
                                <option value="repost">转载</option>
                              </select>
                            </div>
                            <div>
                              <label className="mb-1 block text-[11px] font-medium">
                                创作 / 来源声明
                              </label>
                              <select
                                value={creationStatement}
                                onChange={(e) => setCreationStatement(e.target.value)}
                                className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-xs"
                              >
                                <option value="">无需声明</option>
                                <option value="含AI生成内容">含AI生成内容</option>
                                <option value="内容为转载">内容为转载</option>
                                <option value="含虚构演绎内容">含虚构演绎内容</option>
                                <option value="内容含营销信息">内容含营销信息</option>
                                <option value="个人观点，仅供参考">个人观点，仅供参考</option>
                              </select>
                            </div>
                            {originality === "repost" && (
                              <div className="sm:col-span-2">
                                <label className="mb-1 block text-[11px] font-medium">
                                  转载来源说明
                                </label>
                                <Input
                                  value={repostSource}
                                  onChange={(e) => setRepostSource(e.target.value)}
                                  placeholder="填写原作者或来源链接"
                                />
                              </div>
                            )}
                          </>
                        )}
                        {contentType === "article" && (
                          <>
                            <div>
                              <label className="mb-1 block text-[11px] font-medium">
                                文章作者（选填）
                              </label>
                              <Input
                                value={articleAuthor}
                                onChange={(e) => setArticleAuthor(e.target.value)}
                                placeholder="留空则使用账号默认昵称"
                              />
                            </div>
                            <div>
                              <label className="mb-1 block text-[11px] font-medium">
                                封面图序号（从正文第 N 张选）
                              </label>
                              <Input
                                type="number"
                                min={1}
                                value={coverIndex}
                                onChange={(e) => setCoverIndex(e.target.value)}
                                placeholder="例如：1"
                              />
                            </div>
                          </>
                        )}
                        {hasYoutube && (
                          <>
                            <div>
                              <label className="mb-1 block text-[11px] font-medium">
                                YouTube 品牌频道（选填）
                              </label>
                              <Input
                                value={channelName}
                                onChange={(e) => setChannelName(e.target.value)}
                                placeholder="多频道账号可指定切换"
                              />
                            </div>
                            <div className="flex items-center justify-between rounded-md border border-border bg-card px-3 py-2 text-xs">
                              <span>包含付费推广内容</span>
                              <Switch
                                checked={paidPromotion}
                                onCheckedChange={setPaidPromotion}
                              />
                            </div>
                          </>
                        )}
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            )}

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
              <CardTitle className="flex items-center justify-between gap-2">
                <span>目标账号</span>
                <Badge variant="outline" className="font-normal">
                  支持当前形态 {supportedCount}/{accounts.length}
                </Badge>
              </CardTitle>
              <CardDescription>同平台多个账号将自动错峰发布以降低风控。</CardDescription>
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
                  const supported = supportsContentType(acc.platform, contentType);
                  const active = selectedIds.includes(acc.id);
                  const step5 = policies[acc.platform]?.schedule_minute_step === 5;
                  return (
                    <div
                      key={acc.id}
                      className={`rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                        !supported
                          ? "border-border/50 bg-muted/40 opacity-55"
                          : active
                            ? "border-primary bg-primary/5 text-foreground"
                            : "border-border hover:border-foreground/25"
                      }`}
                    >
                      <button
                        type="button"
                        disabled={!supported}
                        onClick={() => toggleAccount(acc.id)}
                        className="flex w-full items-center justify-between text-left disabled:cursor-not-allowed"
                      >
                        <div>
                          <div className="font-medium">{acc.display_name}</div>
                          <div className="text-[11px] text-muted-foreground">
                            {PLATFORM_LABELS[acc.platform] ?? acc.platform}
                          </div>
                        </div>
                        <div className="flex items-center gap-2">
                          {supported ? (
                            <>
                              <Badge variant={acc.health_status === "ok" ? "success" : "secondary"}>
                                {acc.health_status === "ok" ? "就绪" : "待登录"}
                              </Badge>
                              {active && <Check className="h-3.5 w-3.5" />}
                            </>
                          ) : (
                            <Badge variant="outline" className="text-[10px]">
                              不支持{CONTENT_TYPE_LABELS[contentType]}
                            </Badge>
                          )}
                        </div>
                      </button>
                      {active && supported && publishMode === "scheduled" && (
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
                  <div className="text-xs font-medium">存为平台草稿</div>
                  <div className="text-[11px] text-muted-foreground">仅上传并保存草稿，稍后在日志中心一键发布</div>
                </div>
                <Switch checked={saveDraft} onCheckedChange={setSaveDraft} />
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
                    <span>{preflight.ok ? "预检通过（请留意软提醒）" : "存在平台限制或必填项错误"}</span>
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
                    ? `开始试跑${CONTENT_TYPE_LABELS[contentType]}`
                    : publishMode === "scheduled"
                      ? "提交定时发布"
                      : publishMode === "manual"
                        ? "上传并填表"
                        : `立即发布${CONTENT_TYPE_LABELS[contentType]}`}
              </Button>
            </CardContent>
          </Card>
        </div>
      </div>
    </form>
  );
}
