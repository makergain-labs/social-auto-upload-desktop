import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  BookmarkPlus,
  CheckCircle2,
  ChevronDown,
  Clock,
  Crop,
  ExternalLink,
  FileText,
  Film,
  FolderOpen,
  GripVertical,
  Headphones,
  History,
  ImagePlus,
  Images,
  Layers,
  Loader2,
  Maximize2,
  Minimize2,
  Plus,
  Save,
  Search,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  UploadCloud,
  X,
} from "lucide-react";
import { AddAccountDialog } from "@/components/AddAccountDialog";
import { getDesktopBridge } from "@/lib/desktopBridge";
import { AccountAvatar, PlatformIcon, getGroupColor } from "@/components/PlatformIcon";
import { PlatformStatusBadge } from "@/components/PlatformStatusBadge";
import { AccountConfigPanel } from "@/components/composer/AccountConfigPanel";
import { AccountPickerDialog } from "@/components/composer/AccountPickerDialog";
import { AiProviderConfigCard } from "@/components/composer/AiProviderConfigCard";
import { PlatformPreviewPanel } from "@/components/composer/PlatformPreviewPanel";
import {
  BILIBILI_LEAF_CATEGORY_PRESETS,
  CategoryCombobox,
} from "@/components/composer/CategoryCombobox";
import { CoverToolsDialog } from "@/components/composer/CoverToolsDialog";
import { PublishTemplatesDialog } from "@/components/composer/PublishTemplatesDialog";
import { SubmitConfirmDialog } from "@/components/composer/SubmitConfirmDialog";
import { TagQuickFillInput } from "@/components/composer/TagQuickFillInput";
import {
  clearAutosaveDraft,
  deriveOrthogonalModes,
  deriveUnifiedAction,
  hasAccountOverrideContent,
  hasMeaningfulDraft,
  loadAutosaveDraft,
  loadLastPublishSettings,
  normalizeDeliveryMode,
  parseTagsInput,
  readTagOverflowPolicy,
  saveAutosaveDraft,
  saveLastPublishSettings,
  saveTagOverflowPolicy,
  type AccountOverride,
  type ComposerDraftData,
  type CoverRatioKey,
  type DeliveryMode,
  type ExecutionMode,
  type TagOverflowPolicy,
  type UnifiedPublishAction,
} from "@/components/composer/draftStorage";
import {
  extractFilesFromDataTransfer,
  parseTitleAndTagsFromFilename,
  readAutoSmartFillSetting,
  writeAutoSmartFillSetting,
} from "@/lib/mediaSmartFill";
import { evaluateComposerValidation } from "@/lib/publishValidation";
import {
  ARTICLE_THEMES,
  MarkdownPreview,
  type ArticleTheme,
} from "@/components/MarkdownPreview";
import {
  readDefaultScheduleIso,
  SchedulePicker,
  type PublishMode,
} from "@/components/SchedulePicker";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { TabsBar } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  CONTENT_TYPE_LABELS,
  DEFAULT_STATUS_PAGE_URL,
  buildStatusPageUrl,
  isPlatformSelectable,
  PLATFORM_CATALOG,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
  type AIProvider,
  type ContentType,
  type LocalDraft,
  type MediaFileInfo,
  type PlatformLiveStatusResponse,
  type PlatformPolicyItem,
  type PreflightResult,
  type PublishBatch,
  type PublishTemplate,
  type TelemetryStateResponse,
} from "@/lib/api";

const COVER_SLOTS: Array<{ key: CoverRatioKey; label: string; hint: string }> = [
  { key: "16:9", label: "16:9 横版", hint: "B 站 / YouTube / 爱奇艺" },
  { key: "4:3", label: "4:3 横版", hint: "抖音横版 / B 站" },
  { key: "3:4", label: "3:4 竖版", hint: "抖音 / 视频号 / 快手" },
  { key: "1:1", label: "1:1 方形", hint: "小宇宙播客单集封面" },
];

const AUDIO_COVER_SLOT: { key: CoverRatioKey; label: string; hint: string } = {
  key: "1:1",
  label: "1:1 方形封面",
  hint: "小宇宙推荐 1400×1400",
};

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

function detectImageRatioFromFile(file: File): Promise<{ ratioKey: CoverRatioKey; previewUrl: string }> {
  return new Promise((resolve) => {
    const previewUrl = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      const r = img.naturalWidth / Math.max(1, img.naturalHeight);
      const ratioKey: CoverRatioKey =
        r >= 1.55 ? "16:9" : r >= 1.15 ? "4:3" : r >= 0.88 ? "1:1" : "3:4";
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

interface PendingMultiVideo {
  items: MediaFileInfo[];
  sourceFiles: File[];
}

export type ComposerLaunch =
  | { kind: "resume_autosave"; seq: number }
  | { kind: "new_blank"; seq: number }
  | { kind: "quick_files"; files: File[]; seq: number }
  | { kind: "quick_paths"; paths: string[]; seq: number }
  | { kind: "open_draft"; draft: LocalDraft; seq: number }
  | { kind: "reuse_dry_run"; batch: PublishBatch; seq: number };

function buildReuseDraftFromBatch(batch: PublishBatch): {
  data: Partial<ComposerDraftData>;
  notice: string;
} {
  const snap = batch.composer_snapshot as Partial<ComposerDraftData> | undefined;
  const ct = (snap?.contentType ?? batch.content_type ?? "video") as ContentType;

  // Prefer full composer snapshot when present so every account override restores identically.
  if (snap && Object.keys(snap).length > 0 && (snap.videoPath || snap.articleBody || (snap.noteImages?.length ?? 0) > 0 || snap.title)) {
    let nextAction: UnifiedPublishAction = "immediate";
    let nextDelivery: DeliveryMode = "immediate";
    let nextSched: string | null = null;
    const candidateSched = snap.scheduledAt || batch.scheduled_at || null;
    const wasScheduled = snap.deliveryMode === "scheduled" || snap.publishAction === "scheduled";
    if (wasScheduled && candidateSched) {
      const t = new Date(candidateSched).getTime();
      if (!Number.isNaN(t) && t > Date.now()) {
        nextAction = "scheduled";
        nextDelivery = "scheduled";
        nextSched = candidateSched;
      }
    }
    return {
      data: {
        ...snap,
        draftId: null,
        contentType: ct,
        executionMode: "live",
        deliveryMode: nextDelivery,
        publishAction: nextAction,
        scheduledAt: nextSched,
        selectedIds:
          Array.isArray(snap.selectedIds) && snap.selectedIds.length > 0
            ? snap.selectedIds
            : batch.jobs.map((j) => j.account_id),
        selectedGroupIds:
          Array.isArray(snap.selectedGroupIds) && snap.selectedGroupIds.length > 0
            ? snap.selectedGroupIds
            : batch.group_ids || [],
        accountOverrides: snap.accountOverrides ? { ...snap.accountOverrides } : {},
      },
      notice:
        "已完整恢复模拟演练的稿件与各账号独立设置（含标题、简介、标签、封面）并切换为正式发布模式，请核验账号登录状态后再确认发布。",
    };
  }

  // Legacy fallback: reconstruct per-account overrides deterministically by account_id (order-independent).
  const jobs = batch.jobs || [];
  const commonTitle = (batch.title_hint || "").trim();
  const pickCommon = (vals: string[]) => {
    const nonEmpty = vals.map((v) => v.trim());
    if (nonEmpty.length === 0) return "";
    const first = nonEmpty[0];
    return nonEmpty.every((v) => v === first) ? first : "";
  };
  const commonDesc = pickCommon(jobs.map((j) => String((j.payload ?? {}).description ?? "")));
  const tagStrings = jobs.map((j) => {
    const t = (j.payload ?? {}).tags;
    return Array.isArray(t) ? t.join(", ") : "";
  });
  const commonTags = pickCommon(tagStrings);
  const commonShortTitle = pickCommon(jobs.map((j) => String((j.payload ?? {}).short_title ?? "")));
  const commonCategory = pickCommon(jobs.map((j) => String((j.payload ?? {}).category ?? "")));
  const commonOriginality = pickCommon(jobs.map((j) => String((j.payload ?? {}).originality ?? "")));
  const commonStmt = pickCommon(jobs.map((j) => String((j.payload ?? {}).creation_statement ?? "")));

  const rebuiltOverrides: Record<string, AccountOverride> = {};
  let hasPerAccountDiff = false;
  for (const j of jobs) {
    const jp = (j.payload ?? {}) as Record<string, unknown>;
    const ov: AccountOverride = {};
    const jTitle = String(jp.title ?? "").trim();
    const jDesc = String(jp.description ?? "").trim();
    const jTags = Array.isArray(jp.tags) ? jp.tags.join(", ").trim() : "";
    const jCover = String(jp.cover_path ?? "").trim();
    const jSched = typeof jp.scheduled_at === "string" && jp.scheduled_at.trim() ? jp.scheduled_at.trim() : undefined;

    if (jTitle && jTitle !== commonTitle) ov.title = jTitle;
    if (jDesc && jDesc !== commonDesc) ov.description = jDesc;
    if (jTags && jTags !== commonTags) ov.tags = jTags;
    if (jCover) {
      ov.coverPath = jCover;
      ov.coverName = jCover.split(/[/\\]/).pop() || jCover;
    }
    if (jSched) {
      const dt = new Date(jSched).getTime();
      if (!Number.isNaN(dt) && dt > Date.now()) ov.scheduledAt = jSched;
    }
    if (Object.keys(ov).length > 0) {
      rebuiltOverrides[j.account_id] = ov;
      hasPerAccountDiff = true;
    }
  }

  return {
    data: {
      contentType: ct,
      videoPath: ct === "video" ? batch.video_path : "",
      videoSha: ct === "video" ? batch.video_sha256 : "",
      covers: (() => {
        const mapped: Partial<Record<CoverRatioKey, { path: string; name: string }>> = {};
        const cm = batch.cover_map || {};
        for (const [k, v] of Object.entries(cm)) {
          if (!v) continue;
          if (k === "16:9" || k === "4:3" || k === "3:4") {
            mapped[k] = { path: v, name: v.split(/[/\\]/).pop() || v };
          }
        }
        // Preserve batch cover_map.default so reusing a batch simulation never silently drops its cover.
        if (cm.default && Object.keys(mapped).length === 0) {
          mapped["16:9"] = { path: cm.default, name: cm.default.split(/[/\\]/).pop() || cm.default };
        }
        return mapped;
      })(),
      noteImages:
        ct === "image_note"
          ? (batch.media_paths || []).map((p) => ({
              path: p,
              name: p.split(/[/\\]/).pop() || p,
              sha256: "",
            }))
          : [],
      articleBody: ct === "article" ? batch.content_body || "" : "",
      articleTheme: (batch.article_theme || "modern") as ArticleTheme,
      title: commonTitle,
      description: commonDesc,
      tags: commonTags,
      shortTitle: commonShortTitle,
      category: commonCategory,
      originality: commonOriginality,
      creationStatement: commonStmt,
      aiDeclaration: Boolean(batch.ai_declaration),
      publishAction: "immediate",
      selectedIds: jobs.map((j) => j.account_id),
      selectedGroupIds: batch.group_ids || [],
      accountOverrides: rebuiltOverrides,
    },
    notice: hasPerAccountDiff
      ? "旧演练记录无完整快照，已按账号逐条还原独立标题/简介/标签/封面并切换为「立即发布」；请在最终确认前核对每条内容。"
      : "已沿用模拟演练的稿件内容并切换为「立即发布」，请核验账号登录状态后再确认发布。",
  };
}

export function PublishComposer({
  groups,
  accounts,
  policies,
  templates,
  providers = [],
  onRefreshProviders,
  platformStatus,
  telemetryState,
  onTelemetryStateChange,
  devDryRunEnabled = false,
  launch,
  onSubmitted,
  onRefreshAccounts,
  onRefreshTemplates,
  onRefreshDrafts,
  onSendToBatch,
  onConsumedInit,
}: {
  groups: AccountGroup[];
  accounts: Account[];
  policies: Record<string, PlatformPolicyItem>;
  templates: PublishTemplate[];
  providers?: AIProvider[];
  onRefreshProviders?: () => void;
  platformStatus?: PlatformLiveStatusResponse | null;
  telemetryState?: TelemetryStateResponse | null;
  onTelemetryStateChange?: (next: TelemetryStateResponse) => void;
  devDryRunEnabled?: boolean;
  launch?: ComposerLaunch | null;
  onSubmitted: (batch: PublishBatch) => void;
  onRefreshAccounts: () => void;
  onRefreshTemplates: () => void;
  onRefreshDrafts: () => void;
  onSendToBatch: (videos: MediaFileInfo[]) => void;
  onConsumedInit?: () => void;
}) {
  const [contentType, setContentType] = useState<ContentType>("video");
  const [draftId, setDraftId] = useState<string | null>(null);

  // Video mode state
  const [videoPath, setVideoPath] = useState("");
  const [videoSha, setVideoSha] = useState("");
  const [videoMeta, setVideoMeta] = useState<MediaFileInfo | null>(null);
  const [videoPreviewUrl, setVideoPreviewUrl] = useState<string | null>(null);
  const [videoMissing, setVideoMissing] = useState(false);
  const [missingExtraPaths, setMissingExtraPaths] = useState<string[]>([]);
  const [covers, setCovers] = useState<
    Partial<Record<CoverRatioKey, { path: string; name: string; previewUrl?: string }>>
  >({});

  // Multi-video protection state (P0 fix)
  const [pendingMultiVideo, setPendingMultiVideo] = useState<PendingMultiVideo | null>(null);
  const [pendingTitleSync, setPendingTitleSync] = useState<string | null>(null);

  // Image note mode state
  const [noteImages, setNoteImages] = useState<GalleryImage[]>([]);

  // Article mode state
  const [articleBody, setArticleBody] = useState("");
  const [articleTheme, setArticleTheme] = useState<ArticleTheme>("modern");
  const [pendingUnlockTheme, setPendingUnlockTheme] = useState<ArticleTheme | null>(null);
  const [unlockingTheme, setUnlockingTheme] = useState(false);
  const [articleView, setArticleView] = useState<"split" | "edit" | "preview">("split");
  const [articleFileName, setArticleFileName] = useState<string | null>(null);
  const [articleAssets, setArticleAssets] = useState<Array<{ path: string; name: string }>>([]);
  const [articleFocusMode, setArticleFocusMode] = useState(false);
  const [draggedNoteIdx, setDraggedNoteIdx] = useState<number | null>(null);
  const [dragOverNoteIdx, setDragOverNoteIdx] = useState<number | null>(null);
  const focusTextareaRef = useRef<HTMLTextAreaElement | null>(null);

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

  // Common metadata
  const [title, setTitle] = useState("");
  const [titleWasAutoFilled, setTitleWasAutoFilled] = useState(false);
  const [tagsWasAutoFilled, setTagsWasAutoFilled] = useState(false);
  const [autoSmartFill, setAutoSmartFill] = useState<boolean>(() => readAutoSmartFillSetting());
  const autoSmartFillRef = useRef(autoSmartFill);
  autoSmartFillRef.current = autoSmartFill;
  const [description, setDescription] = useState("");
  const [tags, setTags] = useState("");
  const [tagOverflowPolicy, setTagOverflowPolicy] = useState<TagOverflowPolicy>(() =>
    readTagOverflowPolicy(),
  );
  const [executionMode, setExecutionMode] = useState<ExecutionMode>("live");
  const [deliveryMode, setDeliveryMode] = useState<DeliveryMode>("immediate");
  useEffect(() => {
    if (!devDryRunEnabled && executionMode === "dry_run") {
      setExecutionMode("live");
    }
  }, [devDryRunEnabled, executionMode]);
  const publishAction: UnifiedPublishAction = deriveUnifiedAction(executionMode, deliveryMode);
  const setPublishAction = (next: UnifiedPublishAction) => {
    const { executionMode: em, deliveryMode: dm } = deriveOrthogonalModes(next);
    setExecutionMode(em);
    setDeliveryMode(dm);
  };
  const [scheduledAt, setScheduledAt] = useState<string | null>(null);
  const [scheduleNotice, setScheduleNotice] = useState<string | null>(null);
  const [aiDeclaration, setAiDeclaration] = useState(false);
  const [lastTemplateUndo, setLastTemplateUndo] = useState<{
    name: string;
    contentType: ContentType;
    selectedIds: string[];
    selectedGroupIds: string[];
    category: string;
    tags: string;
    originality: string;
    creationStatement: string;
    description: string;
    deliveryMode: DeliveryMode;
  } | null>(null);

  // Accounts & per-account overrides
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [selectedGroupIds, setSelectedGroupIds] = useState<string[]>([]);
  const [accountOverrides, setAccountOverrides] = useState<Record<string, AccountOverride>>({});
  const [activeTarget, setActiveTarget] = useState<"__common__" | string>("__common__");
  const [railFilter, setRailFilter] = useState<"all" | "customized" | "issues">("all");
  const [railSearch, setRailSearch] = useState("");
  const [showAccountPicker, setShowAccountPicker] = useState(false);
  const [showAiConfigDialog, setShowAiConfigDialog] = useState(false);
  const [optimizing, setOptimizing] = useState(false);
  const [aiUndoSnapshot, setAiUndoSnapshot] = useState<{
    title: string;
    shortTitle: string;
    description: string;
    tags: string;
    category: string;
    accountOverrides: Record<string, AccountOverride>;
  } | null>(null);
  const [deselectedNotice, setDeselectedNotice] = useState<{
    names: string[];
    ids: string[];
    prevType: ContentType;
  } | null>(null);

  // UI state
  const [preflight, setPreflight] = useState<PreflightResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [autosaveState, setAutosaveState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [autosaveStatus, setAutosaveStatus] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [checking, setChecking] = useState(false);
  const [ingesting, setIngesting] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const [showManualPaths, setShowManualPaths] = useState(false);
  const [showAddAccount, setShowAddAccount] = useState(false);
  const [showCoverTools, setShowCoverTools] = useState(false);
  const [showConfirmDialog, setShowConfirmDialog] = useState(false);
  const [showSaveTemplateDialog, setShowSaveTemplateDialog] = useState(false);
  const [showTemplateManager, setShowTemplateManager] = useState(false);
  const [newTemplateName, setNewTemplateName] = useState("");
  const [newTemplateSuffix, setNewTemplateSuffix] = useState("");

  const initializedRef = useRef(false);
  const lastLaunchSeqRef = useRef<number>(-1);
  const sessionSeqRef = useRef(0);
  const activeVideoPathRef = useRef("");
  const suppressAutosaveRef = useRef(false);
  const suppressSeqRef = useRef(0);
  const [autosaveEpoch, setAutosaveEpoch] = useState(0);
  const preflightReqSeqRef = useRef(0);
  const autosaveIdRef = useRef<string>("autosave_current");
  const pendingAutosaveRef = useRef<{
    id: string;
    title: string;
    content_type: ContentType;
    data: Record<string, unknown>;
    is_autosave: boolean;
  } | null>(null);
  const onRefreshDraftsRef = useRef(onRefreshDrafts);
  onRefreshDraftsRef.current = onRefreshDrafts;
  const [validatedSnapshot, setValidatedSnapshot] = useState<{
    draftData: ComposerDraftData;
    coverMap: Record<string, string>;
    publishAction: UnifiedPublishAction;
    effectiveScheduleMode: PublishMode;
    effectiveIsDryRun: boolean;
    scheduledAt: string | null;
    selectedIds: string[];
    selectedGroupIds: string[];
    accountOverrides: Record<string, AccountOverride>;
    customizedAccountIds: Set<string>;
    coverPreviewByPath: Record<string, string>;
  } | null>(null);
  const mainInputRef = useRef<HTMLInputElement | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);
  const relinkInputRef = useRef<HTMLInputElement | null>(null);
  const noteInputRef = useRef<HTMLInputElement | null>(null);
  const articleInputRef = useRef<HTMLInputElement | null>(null);
  const articleAssetInputRef = useRef<HTMLInputElement | null>(null);
  const coverInputRefs = useRef<Partial<Record<CoverRatioKey, HTMLInputElement | null>>>({});

  // Clear stale preflight, release checking state, and cancel any in-flight validation response
  const invalidatePreflight = useCallback(() => {
    preflightReqSeqRef.current += 1;
    setChecking(false);
    setPreflight(null);
    setValidatedSnapshot(null);
  }, []);

  const newSessionAutosaveId = () =>
    `autosave_${Date.now()}_${Math.random().toString(16).slice(2, 7)}`;

  const buildCoverMap = useCallback((): Record<string, string> => {
    const map: Record<string, string> = {};
    for (const slot of COVER_SLOTS) {
      const p = covers[slot.key]?.path?.trim();
      if (p) {
        map[slot.key] = p;
        if (slot.key === "1:1") map.square_1_1 = p;
      }
    }
    return map;
  }, [covers]);

  const resetComposerBlank = useCallback((): boolean => {
    let savedPrevious = false;
    const previousLocal = loadAutosaveDraft();
    if (previousLocal && hasMeaningfulDraft(previousLocal)) {
      savedPrevious = true;
      const prevId = previousLocal.draftId || "autosave_current";
      clearAutosaveDraft();
      void sauApi
        .saveDraft({
          id: prevId,
          title: previousLocal.title?.trim() || previousLocal.videoFilename || "未命名草稿",
          content_type: previousLocal.contentType || "video",
          data: { ...previousLocal, draftId: prevId } as unknown as Record<string, unknown>,
          is_autosave: prevId.startsWith("autosave_"),
        })
        .then(() => {
          onRefreshDraftsRef.current?.();
        })
        .catch(() => {});
    }
    sessionSeqRef.current += 1;
    preflightReqSeqRef.current += 1;
    activeVideoPathRef.current = "";
    autosaveIdRef.current = newSessionAutosaveId();
    suppressSeqRef.current += 1;
    const mySuppress = suppressSeqRef.current;
    suppressAutosaveRef.current = true;
    pendingAutosaveRef.current = null;
    setIngesting(false);
    setChecking(false);
    setDraftId(null);
    setValidatedSnapshot(null);
    setContentType("video");
    setVideoPath("");
    setVideoSha("");
    setVideoMeta(null);
    setVideoPreviewUrl((prev) => {
      if (prev) URL.revokeObjectURL(prev);
      return null;
    });
    setVideoMissing(false);
    setPendingMultiVideo(null);
    setPendingTitleSync(null);
    setCovers((prev) => {
      Object.values(prev).forEach((c) => {
        if (c?.previewUrl) URL.revokeObjectURL(c.previewUrl);
      });
      return {};
    });
    setNoteImages((prev) => {
      prev.forEach((img) => {
        if (img.previewUrl) URL.revokeObjectURL(img.previewUrl);
      });
      return [];
    });
    setArticleBody("");
    setArticleTheme("modern");
    setArticleFileName(null);
    setArticleAssets([]);
    setTitle("");
    setTitleWasAutoFilled(false);
    setShortTitle("");
    setDescription("");
    setTags("");
    setCategory("");
    setOriginality("");
    setRepostSource("");
    setCreationStatement("");
    setArticleAuthor("");
    setCoverIndex("");
    setChannelName("");
    setPaidPromotion(false);
    setAiDeclaration(false);
    setPublishAction("immediate");
    setScheduledAt(null);
    setScheduleNotice(null);
    setSelectedIds([]);
    setSelectedGroupIds([]);
    setActiveTarget("__common__");
    setAiUndoSnapshot(null);
    setAccountOverrides((prev) => {
      Object.values(prev).forEach((ov) => {
        if (ov.coverPreviewUrl) URL.revokeObjectURL(ov.coverPreviewUrl);
      });
      return {};
    });
    setDeselectedNotice(null);
    setPreflight(null);
    setError(null);
    setNotice(null);
    setAutosaveState("idle");
    setAutosaveStatus(null);
    window.setTimeout(() => {
      if (suppressSeqRef.current !== mySuppress) return;
      suppressAutosaveRef.current = false;
      setAutosaveEpoch((e) => e + 1);
    }, 0);
    return savedPrevious;
  }, []);

  const restoreFromDraftData = useCallback((d: Partial<ComposerDraftData>, idOverride?: string | null) => {
    const reqSession = sessionSeqRef.current + 1;
    sessionSeqRef.current = reqSession;
    const nextVideoPath = d.videoPath ?? "";
    activeVideoPathRef.current = nextVideoPath;

    setDraftId(idOverride !== undefined ? idOverride : (d.draftId ?? null));
    setContentType(d.contentType ?? "video");
    setVideoPath(nextVideoPath);
    setVideoSha(d.videoSha ?? "");
    if (nextVideoPath) {
      setVideoMeta({
        path: nextVideoPath,
        filename: d.videoFilename || nextVideoPath.split(/[/\\]/).pop() || nextVideoPath,
        sha256: d.videoSha || "",
        size_bytes: d.videoSizeBytes || 0,
        kind: "video",
        suggested_title: d.title || "",
      });
      // Guard async media check against both session changes and path replacements (P0-1).
      void sauApi
        .inspectLocalMedia(nextVideoPath)
        .then((info) => {
          if (sessionSeqRef.current !== reqSession || activeVideoPathRef.current !== nextVideoPath) return;
          setVideoMeta(info);
          if (!d.videoSha) {
            setVideoSha(info.sha256 || "");
          } else if (info.sha256 && info.sha256 !== d.videoSha) {
            setNotice("检测到原视频文件已修改，提交前请重新确认。");
          }
          setVideoMissing(false);
        })
        .catch(() => {
          if (sessionSeqRef.current !== reqSession || activeVideoPathRef.current !== nextVideoPath) return;
          setVideoMissing(true);
        });
    } else {
      setVideoMeta(null);
      setVideoMissing(false);
    }

    const restoredCovers = d.covers ?? {};
    setCovers(restoredCovers);
    for (const slot of COVER_SLOTS) {
      const c = restoredCovers[slot.key];
      if (c?.path) {
        void sauApi.fetchMediaBlobUrl(c.path).then((url) => {
          if (!url) return;
          if (sessionSeqRef.current !== reqSession) {
            URL.revokeObjectURL(url);
            return;
          }
          setCovers((prev) => {
            if (prev[slot.key]?.path !== c.path) {
              URL.revokeObjectURL(url);
              return prev;
            }
            return { ...prev, [slot.key]: { ...c, previewUrl: url } };
          });
        });
      }
    }

    const imgs = (d.noteImages ?? []).map((img) => ({ ...img }));
    setNoteImages(imgs);
    imgs.forEach((img) => {
      void sauApi.fetchMediaBlobUrl(img.path).then((url) => {
        if (!url) return;
        if (sessionSeqRef.current !== reqSession) {
          URL.revokeObjectURL(url);
          return;
        }
        setNoteImages((prev) =>
          prev.map((item) => (item.path === img.path && !item.previewUrl ? { ...item, previewUrl: url } : item)),
        );
      });
    });

    setArticleBody(d.articleBody ?? "");
    setArticleTheme(d.articleTheme ?? "modern");
    setArticleFileName(d.articleFileName ?? null);
    setArticleAssets(d.articleAssets ?? []);
    setTitle(d.title ?? "");
    setTitleWasAutoFilled(Boolean(d.titleWasAutoFilled));
    setShortTitle(d.shortTitle ?? "");
    setDescription(d.description ?? "");
    setTags(d.tags ?? "");
    if (d.tagOverflowPolicy === "auto_fit" || d.tagOverflowPolicy === "strict") {
      setTagOverflowPolicy(d.tagOverflowPolicy);
    }
    setCategory(d.category ?? "");
    setOriginality(d.originality ?? "");
    setRepostSource(d.repostSource ?? "");
    setCreationStatement(d.creationStatement ?? "");
    setArticleAuthor(d.articleAuthor ?? "");
    setCoverIndex(d.coverIndex ?? "");
    setChannelName(d.channelName ?? "");
    setPaidPromotion(Boolean(d.paidPromotion));
    setAiDeclaration(Boolean(d.aiDeclaration));
    if (d.executionMode && d.deliveryMode) {
      setExecutionMode(devDryRunEnabled ? d.executionMode : "live");
      setDeliveryMode(normalizeDeliveryMode(d.deliveryMode));
    } else {
      const nextAction = d.publishAction ?? "immediate";
      setPublishAction(!devDryRunEnabled && nextAction === "dry_run" ? "immediate" : nextAction);
    }
    if (d.scheduledAt) {
      const dt = new Date(d.scheduledAt).getTime();
      if (!Number.isNaN(dt) && dt <= Date.now()) {
        setScheduledAt(null);
        setScheduleNotice("恢复的草稿中定时时间已过期，请重新确认发布时间。");
      } else {
        setScheduledAt(d.scheduledAt);
      }
    } else {
      setScheduledAt(null);
    }
    setSelectedIds(d.selectedIds ?? []);
    setSelectedGroupIds(d.selectedGroupIds ?? []);
    const restoredOverrides = d.accountOverrides ?? {};
    setAccountOverrides(restoredOverrides);
    Object.entries(restoredOverrides).forEach(([accId, ov]) => {
      if (ov.coverPath) {
        const path = ov.coverPath;
        void sauApi.fetchMediaBlobUrl(path).then((url) => {
          if (!url) return;
          if (sessionSeqRef.current !== reqSession) {
            URL.revokeObjectURL(url);
            return;
          }
          setAccountOverrides((prev) => {
            if (prev[accId]?.coverPath !== path) {
              URL.revokeObjectURL(url);
              return prev;
            }
            return { ...prev, [accId]: { ...prev[accId], coverPreviewUrl: url } };
          });
        });
      }
    });
    setPreflight(null);
  }, [devDryRunEnabled]);

  // Explicit launch-intent router (P0-1: strictly isolates new_blank, quick_files, open_draft, reuse_dry_run, resume_autosave)
  useEffect(() => {
    if (launch) {
      if (lastLaunchSeqRef.current === launch.seq) return;
      lastLaunchSeqRef.current = launch.seq;
      initializedRef.current = true;
      if (launch.kind === "new_blank") {
        const savedPrev = resetComposerBlank();
        if (savedPrev) {
          setNotice("已新建空白投稿，上一份未提交内容已自动保存到草稿箱");
        }
        onConsumedInit?.();
        return;
      }
      if (launch.kind === "open_draft") {
        resetComposerBlank();
        autosaveIdRef.current = launch.draft.id;
        const local = loadAutosaveDraft();
        const localTs = local?.updatedAt ? new Date(local.updatedAt).getTime() : 0;
        const serverTs = launch.draft.updated_at ? new Date(launch.draft.updated_at).getTime() : 0;
        if (local && local.draftId === launch.draft.id && localTs > serverTs) {
          restoreFromDraftData(local, launch.draft.id);
          setNotice(`已恢复草稿「${launch.draft.title || "未命名草稿"}」（含本地最新未同步编辑）`);
        } else {
          restoreFromDraftData(launch.draft.data as Partial<ComposerDraftData>, launch.draft.id);
          setNotice(`已载入草稿「${launch.draft.title || "未命名草稿"}」`);
        }
        onConsumedInit?.();
        return;
      }
      if (launch.kind === "reuse_dry_run") {
        resetComposerBlank();
        const rebuilt = buildReuseDraftFromBatch(launch.batch);
        restoreFromDraftData(rebuilt.data, null);
        setNotice(rebuilt.notice);
        onConsumedInit?.();
        return;
      }
      if (launch.kind === "quick_paths") {
        resetComposerBlank();
        const reqSession = sessionSeqRef.current;
        void handleNativePaths(launch.paths, { isolated: true, sessionSeq: reqSession });
        onConsumedInit?.();
        return;
      }
      if (launch.kind === "quick_files") {
        // Quick publish ALWAYS creates a brand-new isolated draft; never touches existing drafts.
        resetComposerBlank();
        const reqSession = sessionSeqRef.current;
        const hasVideoOrArticle = launch.files.some((f) =>
          /\.(mp4|mov|m4v|mkv|webm|avi|md|markdown|html|htm|txt)$/i.test(f.name),
        );
        const hasImage = launch.files.some(
          (f) => f.type.startsWith("image/") || /\.(jpg|jpeg|png|webp)$/i.test(f.name),
        );
        const quickTarget = !hasVideoOrArticle && hasImage ? "note" : "video";
        if (quickTarget === "note") {
          setContentType("image_note");
        }
        void handleBrowserFiles(launch.files, { target: quickTarget, isolated: true, sessionSeq: reqSession });
        onConsumedInit?.();
        return;
      }
      // kind === "resume_autosave"
      const saved = loadAutosaveDraft();
      if (saved && hasMeaningfulDraft(saved)) {
        autosaveIdRef.current = saved.draftId || "autosave_current";
        restoreFromDraftData(saved, saved.draftId ?? null);
        setAutosaveStatus("已恢复上次未提交的稿件");
      }
      onConsumedInit?.();
      return;
    }

    if (initializedRef.current) return;
    initializedRef.current = true;
    const saved = loadAutosaveDraft();
    if (saved && hasMeaningfulDraft(saved)) {
      autosaveIdRef.current = saved.draftId || "autosave_current";
      restoreFromDraftData(saved, saved.draftId ?? null);
      setAutosaveStatus("已恢复上次未提交的稿件");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [launch]);

  // Serialize current draft snapshot for local autosave
  const currentDraftData = useMemo<ComposerDraftData>(
    () => ({
      draftId,
      contentType,
      videoPath,
      videoSha,
      videoFilename: videoMeta?.filename,
      videoSizeBytes: videoMeta?.size_bytes,
      covers: Object.fromEntries(
        Object.entries(covers)
          .filter(([, v]) => v?.path)
          .map(([k, v]) => [k, { path: v!.path, name: v!.name }]),
      ) as Partial<Record<CoverRatioKey, { path: string; name: string }>>,
      noteImages: noteImages.map(({ path, name, sha256 }) => ({ path, name, sha256 })),
      articleBody,
      articleTheme,
      articleFileName,
      articleAssets,
      title,
      titleWasAutoFilled,
      shortTitle,
      description,
      tags,
      tagOverflowPolicy,
      category,
      originality,
      repostSource,
      creationStatement,
      articleAuthor,
      coverIndex,
      channelName,
      paidPromotion,
      aiDeclaration,
      executionMode,
      deliveryMode,
      publishAction,
      scheduledAt,
      selectedIds,
      selectedGroupIds,
      accountOverrides: Object.fromEntries(
        Object.entries(accountOverrides).map(([k, v]) => [
          k,
          {
            title: v.title,
            shortTitle: v.shortTitle,
            description: v.description,
            tags: v.tags,
            category: v.category,
            originality: v.originality,
            creationStatement: v.creationStatement,
            channelName: v.channelName,
            coverSlot: v.coverSlot,
            coverPath: v.coverPath,
            coverName: v.coverName,
            scheduledAt: v.scheduledAt,
          },
        ]),
      ),
      updatedAt: new Date().toISOString(),
    }),
    [
      accountOverrides,
      aiDeclaration,
      articleAssets,
      articleBody,
      articleFileName,
      articleTheme,
      category,
      channelName,
      contentType,
      coverIndex,
      covers,
      creationStatement,
      description,
      draftId,
      articleAuthor,
      noteImages,
      originality,
      paidPromotion,
      deliveryMode,
      executionMode,
      publishAction,
      repostSource,
      scheduledAt,
      selectedGroupIds,
      selectedIds,
      shortTitle,
      tags,
      tagOverflowPolicy,
      title,
      titleWasAutoFilled,
      videoMeta,
      videoPath,
      videoSha,
    ],
  );

  // Instant localStorage autosave + debounced backend autosave (decoupled from callback identity)
  useEffect(() => {
    if (!initializedRef.current || suppressAutosaveRef.current) return;
    if (!hasMeaningfulDraft(currentDraftData)) return;
    const reqSession = sessionSeqRef.current;
    const targetDraftId = draftId ?? autosaveIdRef.current;
    const nowIso = new Date().toISOString();
    const snapshotToSave: ComposerDraftData = {
      ...currentDraftData,
      draftId: targetDraftId,
      updatedAt: nowIso,
    };
    const pendingPayload = {
      id: targetDraftId,
      title: title.trim() || videoMeta?.filename || "未命名草稿",
      content_type: contentType,
      data: snapshotToSave as unknown as Record<string, unknown>,
      is_autosave: !draftId || draftId.startsWith("autosave_"),
    };
    saveAutosaveDraft(snapshotToSave);
    pendingAutosaveRef.current = pendingPayload;
    setAutosaveState("saving");
    setAutosaveStatus("保存中...");
    const timer = window.setTimeout(() => {
      if (sessionSeqRef.current !== reqSession || suppressAutosaveRef.current) return;
      pendingAutosaveRef.current = null;
      void sauApi
        .saveDraft(pendingPayload)
        .then(() => {
          if (sessionSeqRef.current !== reqSession) return;
          setAutosaveState("saved");
          setAutosaveStatus(draftId && !draftId.startsWith("autosave_") ? "已保存" : "已自动保存");
          onRefreshDraftsRef.current();
        })
        .catch(() => {
          if (sessionSeqRef.current !== reqSession) return;
          setAutosaveState("error");
          setAutosaveStatus("保存失败");
        });
    }, 800);
    return () => window.clearTimeout(timer);
  }, [autosaveEpoch, contentType, currentDraftData, draftId, title, videoMeta]);

  // Flush any pending debounced autosave when navigating away from the composer.
  useEffect(() => {
    return () => {
      const pending = pendingAutosaveRef.current;
      if (pending && !suppressAutosaveRef.current) {
        pendingAutosaveRef.current = null;
        void sauApi
          .saveDraft(pending)
          .then(() => onRefreshDraftsRef.current())
          .catch(() => {});
      }
    };
  }, []);

  const applyVideoInfo = useCallback(
    (info: MediaFileInfo, previewFile?: File, opts?: { forceFreshTitle?: boolean }) => {
      const replacing = Boolean(activeVideoPathRef.current && activeVideoPathRef.current !== info.path);
      activeVideoPathRef.current = info.path;
      setVideoMeta(info);
      setVideoPath(info.path);
      setVideoSha(info.sha256);
      setVideoMissing(false);
      invalidatePreflight();
      if (previewFile) {
        setVideoPreviewUrl((prev) => {
          if (prev) URL.revokeObjectURL(prev);
          return URL.createObjectURL(previewFile);
        });
      } else if (replacing) {
        setVideoPreviewUrl((prev) => {
          if (prev) URL.revokeObjectURL(prev);
          return null;
        });
      }
      if (!autoSmartFillRef.current) {
        return;
      }
      const parsed = parseTitleAndTagsFromFilename(info.filename || info.suggested_title);
      if (parsed.title) {
        if (opts?.forceFreshTitle || !title.trim() || titleWasAutoFilled) {
          setTitle(parsed.title);
          setTitleWasAutoFilled(true);
          setPendingTitleSync(null);
        } else if (replacing && parsed.title !== title.trim()) {
          setPendingTitleSync(parsed.title);
        }
      }
      if (parsed.tags.length > 0 && (opts?.forceFreshTitle || !tags.trim() || tagsWasAutoFilled)) {
        setTags(parsed.tags.join(", "));
        setTagsWasAutoFilled(true);
      }
    },
    [invalidatePreflight, tags, tagsWasAutoFilled, title, titleWasAutoFilled],
  );

  const handleBrowserFiles = useCallback(
    async (
      files: FileList | File[],
      opts?: {
        forcedCoverSlot?: CoverRatioKey;
        target?: "video" | "note" | "article";
        isolated?: boolean;
        sessionSeq?: number;
        fromDirectory?: boolean;
      },
    ) => {
      const list = Array.from(files);
      if (list.length === 0) return;
      const reqSession = opts?.sessionSeq ?? sessionSeqRef.current;
      const hadDirectory = Boolean(opts?.fromDirectory);
      setError(null);
      if (hadDirectory && !autoSmartFillRef.current) {
        setNotice("已关闭「自动识别填写」，未自动识别文件夹内容，请手动选择视频和封面。");
        return;
      }
      setIngesting(true);
      const targetMode = opts?.target ?? (opts?.isolated ? "video" : contentType);
      try {
        const ingested: Array<{ info: MediaFileInfo; file: File }> = [];
        for (const file of list) {
          if (file.name.startsWith(".")) continue;
          const info = await sauApi.intakeMediaFile(file);
          if (sessionSeqRef.current !== reqSession) return;
          ingested.push({ info, file });
        }

        const isVideoMode = !opts?.forcedCoverSlot && targetMode !== "note" && targetMode !== "article";
        const videoEntries = isVideoMode ? ingested.filter((x) => x.info.kind === "video") : [];
        const imageEntries = ingested.filter(
          (x) => opts?.forcedCoverSlot || x.info.kind === "image" || x.file.type.startsWith("image/"),
        );

        const filledSummary: string[] = [];
        const skippedSummary: string[] = [];

        if (isVideoMode && imageEntries.length > 0) {
          if (!autoSmartFillRef.current) {
            skippedSummary.push("已关闭自动识别，封面请点击对应比例槽位选择");
          } else {
            const bySlot: Partial<Record<CoverRatioKey, Array<{ info: MediaFileInfo; file: File; previewUrl: string }>>> = {};
            for (const item of imageEntries) {
              const { ratioKey, previewUrl } = await detectImageRatioFromFile(item.file);
              if (sessionSeqRef.current !== reqSession) {
                URL.revokeObjectURL(previewUrl);
                return;
              }
              const slot: CoverRatioKey = item.info.cover_ratio ?? ratioKey;
              bySlot[slot] = [...(bySlot[slot] ?? []), { ...item, previewUrl }];
            }
            for (const slot of Object.keys(bySlot) as CoverRatioKey[]) {
              const group = bySlot[slot] ?? [];
              if (group.length === 1) {
                const chosen = group[0];
                setCovers((prev) => {
                  const old = prev[slot]?.previewUrl;
                  if (old) URL.revokeObjectURL(old);
                  return { ...prev, [slot]: { path: chosen.info.path, name: chosen.info.filename, previewUrl: chosen.previewUrl } };
                });
                filledSummary.push(`${slot} 封面`);
              } else if (group.length > 1) {
                group.forEach((g) => URL.revokeObjectURL(g.previewUrl));
                skippedSummary.push(`${slot} 封面有 ${group.length} 张`);
              }
            }
          }
        }

        if (isVideoMode && videoEntries.length > 1) {
          setPendingMultiVideo({
            items: videoEntries.map((v) => v.info),
            sourceFiles: videoEntries.map((v) => v.file),
          });
          skippedSummary.push(`发现 ${videoEntries.length} 个视频`);
          if (hadDirectory || skippedSummary.length > 0) {
            setNotice(
              [
                filledSummary.length > 0 ? `已填入：${filledSummary.join("、")}` : "",
                skippedSummary.length > 0 ? `未自动选择：${skippedSummary.join("、")}` : "",
              ]
                .filter(Boolean)
                .join("；"),
            );
          }
          invalidatePreflight();
          return;
        }

        if (isVideoMode && videoEntries.length === 1) {
          const chosen = videoEntries[0];
          applyVideoInfo(chosen.info, chosen.file, { forceFreshTitle: opts?.isolated });
          if (autoSmartFillRef.current) {
            const parsed = parseTitleAndTagsFromFilename(chosen.info.filename || chosen.info.suggested_title);
            filledSummary.unshift(parsed.tags.length > 0 ? `视频（含 ${parsed.tags.length} 个标签）` : "视频");
          }
          if (hadDirectory || skippedSummary.length > 0) {
            setNotice(
              [
                filledSummary.length > 0 ? `已识别填入：${filledSummary.join("、")}` : "",
                skippedSummary.length > 0 ? `存在多个无法确定，已跳过：${skippedSummary.join("、")}` : "",
              ]
                .filter(Boolean)
                .join("；"),
            );
          }
          return;
        }

        if (isVideoMode && videoEntries.length === 0 && (hadDirectory || skippedSummary.length > 0)) {
          setNotice(
            [
              filledSummary.length > 0 ? `已识别填入：${filledSummary.join("、")}` : "",
              skippedSummary.length > 0 ? `已跳过：${skippedSummary.join("、")}` : "",
              hadDirectory && filledSummary.length === 0 ? "文件夹中未找到可识别的视频或唯一封面" : "",
            ]
              .filter(Boolean)
              .join("；"),
          );
          if (filledSummary.length > 0) invalidatePreflight();
          return;
        }

        for (const { info, file } of ingested) {
          if (sessionSeqRef.current !== reqSession) return;
          if (
            targetMode === "article" &&
            (info.kind === "article" || /\.(md|markdown|html|htm|txt)$/i.test(file.name))
          ) {
            const text = info.text_content ?? (await file.text());
            setArticleBody(text);
            setArticleFileName(info.filename);
            if (autoSmartFillRef.current && (opts?.isolated || !title.trim() || titleWasAutoFilled)) {
              setTitle(info.suggested_title);
              setTitleWasAutoFilled(true);
            }
            invalidatePreflight();
          } else if (targetMode === "note" && (info.kind === "image" || file.type.startsWith("image/"))) {
            const previewUrl = URL.createObjectURL(file);
            setNoteImages((prev) => [
              ...prev,
              { path: info.path, name: info.filename, sha256: info.sha256, previewUrl },
            ]);
            invalidatePreflight();
          } else if (opts?.forcedCoverSlot) {
            const { ratioKey, previewUrl } = await detectImageRatioFromFile(file);
            if (sessionSeqRef.current !== reqSession) {
              URL.revokeObjectURL(previewUrl);
              return;
            }
            const targetKey = opts.forcedCoverSlot ?? info.cover_ratio ?? ratioKey;
            setCovers((prev) => {
              const old = prev[targetKey]?.previewUrl;
              if (old) URL.revokeObjectURL(old);
              return {
                ...prev,
                [targetKey]: { path: info.path, name: info.filename, previewUrl },
              };
            });
            invalidatePreflight();
          } else if (info.kind === "article") {
            const text = info.text_content ?? (await file.text());
            setContentType("article");
            setArticleBody(text);
            setArticleFileName(info.filename);
            if (autoSmartFillRef.current && (opts?.isolated || !title.trim() || titleWasAutoFilled)) {
              setTitle(info.suggested_title);
              setTitleWasAutoFilled(true);
            }
            invalidatePreflight();
          } else if (info.kind === "video") {
            applyVideoInfo(info, file, { forceFreshTitle: opts?.isolated });
          }
        }
      } catch (err) {
        if (sessionSeqRef.current === reqSession) {
          setError(err instanceof Error ? err.message : String(err));
        }
      } finally {
        if (sessionSeqRef.current === reqSession) {
          setIngesting(false);
        }
      }
    },
    [applyVideoInfo, contentType, invalidatePreflight, title, titleWasAutoFilled],
  );

  const verifySelectedMediaExists = useCallback(async (): Promise<string[]> => {
    const toCheck: string[] = [];
    const seen = new Set<string>();
    const add = (raw?: string | null) => {
      const s = String(raw ?? "").trim();
      if (!s || seen.has(s)) return;
      seen.add(s);
      toCheck.push(s);
    };
    if (contentType === "video" || contentType === "audio") add(videoPath);
    if (contentType === "image_note") {
      for (const img of noteImages) add(img.path);
    }
    for (const c of Object.values(covers)) add(c?.path);
    for (const id of selectedIds) add(accountOverrides[id]?.coverPath);

    if (toCheck.length === 0) {
      setVideoMissing(false);
      setMissingExtraPaths([]);
      return [];
    }
    const missing: string[] = [];
    await Promise.all(
      toCheck.map(async (p) => {
        try {
          const res = await sauApi.checkMediaExists(p);
          if (!res.exists) missing.push(p);
        } catch {
          missing.push(p);
        }
      }),
    );
    const vp = videoPath.trim();
    const isVideoMissing =
      (contentType === "video" || contentType === "audio") && Boolean(vp) && missing.includes(vp);
    setVideoMissing(isVideoMissing);
    setMissingExtraPaths(missing.filter((p) => p !== vp));
    return missing;
  }, [accountOverrides, contentType, covers, noteImages, selectedIds, videoPath]);

  useEffect(() => {
    const onFocus = () => {
      void verifySelectedMediaExists();
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [verifySelectedMediaExists]);

  const handleNativePaths = useCallback(
    async (
      paths: string[],
      opts?: { isolated?: boolean; sessionSeq?: number; fromDirectory?: boolean },
    ) => {
      if (paths.length === 0) return;
      const reqSession = opts?.sessionSeq ?? sessionSeqRef.current;
      const isIsolated = Boolean(opts?.isolated);
      setIngesting(true);
      setError(null);
      try {
        let targetPaths = paths;
        let hadDirectory = Boolean(opts?.fromDirectory);
        try {
          const expanded = await sauApi.expandLocalPaths(paths);
          if (sessionSeqRef.current !== reqSession) return;
          if (expanded.had_directory) hadDirectory = true;
          if (expanded.files.length > 0 || expanded.had_directory) {
            targetPaths = expanded.files;
          }
        } catch {
          // Proceed with raw paths if expand endpoint fails
        }
        if (hadDirectory && !autoSmartFillRef.current) {
          setNotice("已关闭「自动识别填写」，未自动识别文件夹内容，请手动选择视频和封面。");
          return;
        }
        if (targetPaths.length === 0) {
          setNotice("文件夹中未找到可投稿的视频、图片或文稿文件。");
          return;
        }

        const infos: MediaFileInfo[] = [];
        for (const path of targetPaths) {
          const info = await sauApi.inspectLocalMedia(path);
          if (sessionSeqRef.current !== reqSession) return;
          infos.push(info);
        }
        const videos = infos.filter((i) => i.kind === "video");
        const audios = infos.filter((i) => i.kind === "audio");
        const images = infos.filter((i) => i.kind === "image");
        const articles = infos.filter((i) => i.kind === "article");
        const hasVideoOrArticle = videos.length > 0 || articles.length > 0 || audios.length > 0;
        const treatImagesAsNote = isIsolated ? !hasVideoOrArticle : contentType === "image_note";

        if (treatImagesAsNote) {
          for (const info of images) {
            const previewUrl = (await sauApi.fetchMediaBlobUrl(info.path)) ?? undefined;
            if (sessionSeqRef.current !== reqSession) {
              if (previewUrl) URL.revokeObjectURL(previewUrl);
              return;
            }
            setContentType("image_note");
            setNoteImages((prev) => [
              ...prev,
              { path: info.path, name: info.filename, sha256: info.sha256, previewUrl },
            ]);
          }
          invalidatePreflight();
          return;
        }

        const filledSummary: string[] = [];
        const skippedSummary: string[] = [];

        if (audios.length >= 1 && videos.length === 0) {
          setContentType("audio");
          applyVideoInfo(audios[0], undefined, { forceFreshTitle: isIsolated });
          if (autoSmartFillRef.current) {
            const parsed = parseTitleAndTagsFromFilename(audios[0].filename || audios[0].suggested_title);
            filledSummary.push(parsed.tags.length > 0 ? `音频（含 ${parsed.tags.length} 个标签）` : "音频");
          }
        } else if (videos.length > 1) {
          setPendingMultiVideo({ items: videos, sourceFiles: [] });
          skippedSummary.push(`发现 ${videos.length} 个视频`);
        } else if (videos.length === 1) {
          setContentType("video");
          applyVideoInfo(videos[0], undefined, { forceFreshTitle: isIsolated });
          if (autoSmartFillRef.current) {
            const parsed = parseTitleAndTagsFromFilename(videos[0].filename || videos[0].suggested_title);
            filledSummary.push(parsed.tags.length > 0 ? `视频（含 ${parsed.tags.length} 个标签）` : "视频");
          }
        } else if (articles.length > 0 && !hadDirectory) {
          const art = articles[0];
          setContentType("article");
          setArticleBody(art.text_content ?? "");
          setArticleFileName(art.filename);
          if (autoSmartFillRef.current && (isIsolated || !title.trim() || titleWasAutoFilled)) {
            setTitle(art.suggested_title);
            setTitleWasAutoFilled(true);
          }
        }

        if (images.length > 0) {
          if (!autoSmartFillRef.current) {
            skippedSummary.push("已关闭自动识别，封面请点击对应比例槽位选择");
          } else {
            const bySlot: Partial<Record<CoverRatioKey, MediaFileInfo[]>> = {};
            for (const info of images) {
              const slot: CoverRatioKey = info.cover_ratio ?? "16:9";
              bySlot[slot] = [...(bySlot[slot] ?? []), info];
            }
            for (const slot of Object.keys(bySlot) as CoverRatioKey[]) {
              const group = bySlot[slot] ?? [];
              if (group.length === 1) {
                const chosen = group[0];
                const previewUrl = (await sauApi.fetchMediaBlobUrl(chosen.path)) ?? undefined;
                if (sessionSeqRef.current !== reqSession) {
                  if (previewUrl) URL.revokeObjectURL(previewUrl);
                  return;
                }
                setCovers((prev) => {
                  const old = prev[slot]?.previewUrl;
                  if (old) URL.revokeObjectURL(old);
                  return { ...prev, [slot]: { path: chosen.path, name: chosen.filename, previewUrl } };
                });
                filledSummary.push(`${slot} 封面`);
              } else if (group.length > 1) {
                skippedSummary.push(`${slot} 封面有 ${group.length} 张`);
              }
            }
          }
        }

        if (hadDirectory || skippedSummary.length > 0) {
          const parts: string[] = [];
          if (filledSummary.length > 0) parts.push(`已识别填入：${filledSummary.join("、")}`);
          if (skippedSummary.length > 0) parts.push(`存在多个无法确定，已跳过：${skippedSummary.join("、")}`);
          if (parts.length > 0) setNotice(parts.join("；"));
        }
        invalidatePreflight();
      } catch (err) {
        if (sessionSeqRef.current === reqSession) {
          setError(err instanceof Error ? err.message : String(err));
        }
      } finally {
        if (sessionSeqRef.current === reqSession) {
          setIngesting(false);
        }
      }
    },
    [applyVideoInfo, contentType, invalidatePreflight, title, titleWasAutoFilled],
  );

  const pickZeroCopyMedia = useCallback(
    async (
      opts: {
        multiple?: boolean;
        title: string;
        extensions: string[];
        forcedCoverSlot?: CoverRatioKey;
        target?: "video" | "note" | "article" | "article_asset" | "override_cover";
        overrideAccountId?: string;
        isolated?: boolean;
      },
      fallbackClick?: () => void,
    ) => {
      try {
        const res = await sauApi.pickLocalFiles({
          multiple: opts.multiple ?? false,
          directory: false,
          title: opts.title,
          extensions: opts.extensions,
        });
        if (!res.supported) {
          fallbackClick?.();
          return;
        }
        if (res.cancelled || res.paths.length === 0) return;
        const reqSession = sessionSeqRef.current;
        if (opts.forcedCoverSlot) {
          setIngesting(true);
          setError(null);
          try {
            const info = await sauApi.inspectLocalMedia(res.paths[0]);
            if (sessionSeqRef.current !== reqSession) return;
            const previewUrl = (await sauApi.fetchMediaBlobUrl(info.path)) ?? undefined;
            const slot = opts.forcedCoverSlot;
            setCovers((prev) => {
              const old = prev[slot]?.previewUrl;
              if (old) URL.revokeObjectURL(old);
              return { ...prev, [slot]: { path: info.path, name: info.filename, previewUrl } };
            });
            setMissingExtraPaths((prev) => prev.filter((p) => p !== info.path));
            invalidatePreflight();
          } catch (err) {
            if (sessionSeqRef.current === reqSession) setError(err instanceof Error ? err.message : String(err));
          } finally {
            if (sessionSeqRef.current === reqSession) setIngesting(false);
          }
          return;
        }
        if (opts.target === "override_cover" && opts.overrideAccountId) {
          setIngesting(true);
          setError(null);
          try {
            const info = await sauApi.inspectLocalMedia(res.paths[0]);
            if (sessionSeqRef.current !== reqSession) return;
            const previewUrl = (await sauApi.fetchMediaBlobUrl(info.path)) ?? undefined;
            const targetId = opts.overrideAccountId;
            setAccountOverrides((prev) => ({
              ...prev,
              [targetId]: {
                ...(prev[targetId] ?? {}),
                coverPath: info.path,
                coverName: info.filename,
                coverPreviewUrl: previewUrl,
              },
            }));
            setMissingExtraPaths((prev) => prev.filter((p) => p !== info.path));
            invalidatePreflight();
          } catch (err) {
            if (sessionSeqRef.current === reqSession) setError(err instanceof Error ? err.message : String(err));
          } finally {
            if (sessionSeqRef.current === reqSession) setIngesting(false);
          }
          return;
        }
        if (opts.target === "article_asset") {
          setIngesting(true);
          setError(null);
          try {
            const additions: Array<{ path: string; name: string }> = [];
            const snippets: string[] = [];
            for (const p of res.paths) {
              const info = await sauApi.inspectLocalMedia(p);
              if (sessionSeqRef.current !== reqSession) return;
              additions.push({ path: info.path, name: info.filename });
              snippets.push(`![${info.suggested_title || info.filename}](${info.path})`);
            }
            setArticleAssets((prev) => [...prev, ...additions]);
            setArticleBody((prev) =>
              prev.trim() ? `${prev.trimEnd()}\n\n${snippets.join("\n\n")}\n` : `${snippets.join("\n\n")}\n`,
            );
            invalidatePreflight();
          } catch (err) {
            if (sessionSeqRef.current === reqSession) setError(err instanceof Error ? err.message : String(err));
          } finally {
            if (sessionSeqRef.current === reqSession) setIngesting(false);
          }
          return;
        }
        await handleNativePaths(res.paths, { isolated: opts.isolated, sessionSeq: reqSession });
      } catch {
        fallbackClick?.();
      }
    },
    [handleNativePaths, invalidatePreflight],
  );

  // Native Tauri v2 zero-copy drag-and-drop with P0 multi-video & ratio detection fixes
  useEffect(() => {
    if (typeof window === "undefined" || !("__TAURI_INTERNALS__" in window)) return;
    let disposed = false;
    let unlisten: (() => void) | undefined;
    import("@tauri-apps/api/webview")
      .then(({ getCurrentWebview }) =>
        getCurrentWebview().onDragDropEvent(async (event) => {
          if (disposed) return;
          if (event.payload.type === "over" || event.payload.type === "enter") {
            setIsDragging(true);
          } else if (event.payload.type === "leave") {
            setIsDragging(false);
          } else if (event.payload.type === "drop") {
            setIsDragging(false);
            void handleNativePaths(event.payload.paths);
          }
        }),
      )
      .then((fn) => {
        if (disposed) {
          fn();
        } else {
          unlisten = fn;
        }
      })
      .catch(() => {});
    return () => {
      disposed = true;
      if (unlisten) unlisten();
    };
  }, [handleNativePaths]);

  const selectedPlatforms = useMemo(
    () =>
      Array.from(
        new Set(
          selectedIds
            .map((id) => accounts.find((a) => a.id === id)?.platform)
            .filter((p): p is string => Boolean(p)),
        ),
      ),
    [accounts, selectedIds],
  );
  const hasTencent = selectedPlatforms.includes("tencent");
  const hasYoutube = selectedPlatforms.includes("youtube");
  const supportsChannelParam = selectedPlatforms.some(
    (p) => Boolean(policies[p]?.supports_channel_name),
  );
  const categoryPlatforms = selectedPlatforms.filter((p) => ["bilibili", "dayu", "zhihu"].includes(p));
  const declarationPlatforms = selectedPlatforms.filter((p) =>
    ["zhihu", "dayu", "baijiahao", "wechat"].includes(p),
  );
  const channelPlatforms = selectedPlatforms.filter((p) =>
    Boolean(policies[p]?.supports_channel_name),
  );
  const articlePlatforms = contentType === "article" ? selectedPlatforms : [];
  const needsCategory = categoryPlatforms.length > 0;
  const needsDeclaration = declarationPlatforms.length > 0;
  const paramPlatforms = Array.from(
    new Set([
      ...(hasTencent ? ["tencent"] : []),
      ...categoryPlatforms,
      ...declarationPlatforms,
      ...articlePlatforms,
      ...channelPlatforms,
      ...(hasYoutube ? ["youtube"] : []),
    ]),
  );
  const resolvePlatformCategories = useCallback(
    (p: string) => {
      const serverCats = policies[p]?.categories ?? [];
      if (p === "bilibili" && !serverCats.includes("财经商业")) {
        return BILIBILI_LEAF_CATEGORY_PRESETS;
      }
      return serverCats;
    },
    [policies],
  );
  const categorySuggestions = useMemo(
    () => Array.from(new Set(categoryPlatforms.flatMap((p) => resolvePlatformCategories(p)))),
    [categoryPlatforms, resolvePlatformCategories],
  );
  const allTemplateCategoryPresets = useMemo(
    () =>
      Array.from(
        new Set(["bilibili", "dayu", "zhihu"].flatMap((p) => resolvePlatformCategories(p))),
      ),
    [resolvePlatformCategories],
  );
  const renderParamLabel = (title: string, platforms: string[], htmlFor?: string) => (
    <label
      htmlFor={htmlFor}
      className="mb-1.5 flex flex-wrap items-center gap-1.5 text-xs font-medium text-foreground"
    >
      {platforms.length > 0 && (
        <span className="inline-flex shrink-0 items-center gap-1">
          {platforms.map((p) => (
            <PlatformIcon key={p} platform={p} size="xs" />
          ))}
        </span>
      )}
      <span>{title}</span>
    </label>
  );
  const hasAnyExtraParam =
    hasTencent ||
    hasYoutube ||
    supportsChannelParam ||
    needsCategory ||
    needsDeclaration ||
    contentType === "article";

  const selectedAccounts = useMemo(
    () =>
      selectedIds
        .map((id) => accounts.find((a) => a.id === id))
        .filter((a): a is Account => Boolean(a)),
    [accounts, selectedIds],
  );

  const selectedPlatformCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const acc of selectedAccounts) {
      counts[acc.platform] = (counts[acc.platform] || 0) + 1;
    }
    return counts;
  }, [selectedAccounts]);

  const activeAiProvider = useMemo(
    () => providers.find((p) => p.enabled && p.has_api_key) ?? null,
    [providers],
  );

  const resolveOverrideCoverPath = useCallback(
    (ov: AccountOverride | undefined): string | null => {
      if (!ov) return null;
      if (ov.coverPath?.trim()) return ov.coverPath.trim();
      if (ov.coverSlot && ov.coverSlot !== "auto" && ov.coverSlot !== "custom") {
        return covers[ov.coverSlot]?.path?.trim() || null;
      }
      return null;
    },
    [covers],
  );

  const customizedAccountIds = useMemo(() => {
    const s = new Set<string>();
    for (const id of selectedIds) {
      if (hasAccountOverrideContent(accountOverrides[id])) s.add(id);
    }
    return s;
  }, [accountOverrides, selectedIds]);

  const coverPreviewByPath = useMemo(() => {
    const m: Record<string, string> = {};
    for (const entry of Object.values(covers)) {
      if (entry?.path && entry.previewUrl) m[entry.path] = entry.previewUrl;
    }
    for (const ov of Object.values(accountOverrides)) {
      if (ov.coverPath && ov.coverPreviewUrl) m[ov.coverPath] = ov.coverPreviewUrl;
    }
    return m;
  }, [accountOverrides, covers]);

  const pruneSelectedGroups = useCallback(
    (nextSelectedIds: string[], currentGroupIds: string[], ct: ContentType): string[] => {
      const selectedSet = new Set(nextSelectedIds);
      return currentGroupIds.filter((gid) => {
        const grp = groups.find((g) => g.id === gid);
        if (!grp) return false;
        const excluded = new Set(grp.excluded_platforms ?? []);
        const eligibleIds = accounts
          .filter(
            (a) =>
              (grp.account_ids ?? []).includes(a.id) &&
              !excluded.has(a.platform) &&
              isPlatformSelectable(a.platform, policies) &&
              supportsContentType(a.platform, ct),
          )
          .map((a) => a.id);
        return eligibleIds.length > 0 && eligibleIds.every((id) => selectedSet.has(id));
      });
    },
    [accounts, groups, policies],
  );

  const handleSwitchContentType = (next: ContentType) => {
    const prevType = contentType;
    const droppedIds: string[] = [];
    const droppedNames: string[] = [];
    const kept = selectedIds.filter((id) => {
      const acc = accounts.find((a) => a.id === id);
      if (acc && supportsContentType(acc.platform, next)) return true;
      if (acc) {
        droppedIds.push(id);
        droppedNames.push(`${acc.display_name}（${PLATFORM_LABELS[acc.platform] ?? acc.platform}）`);
      }
      return false;
    });
    setContentType(next);
    setSelectedIds(kept);
    setSelectedGroupIds((prev) => pruneSelectedGroups(kept, prev, next));
    invalidatePreflight();
    setError(null);
    if (droppedNames.length > 0) {
      setDeselectedNotice({ names: droppedNames, ids: droppedIds, prevType });
    } else {
      setDeselectedNotice(null);
    }
  };

  const toggleQuickGroup = (group: AccountGroup) => {
    const excluded = new Set(group.excluded_platforms ?? []);
    const memberIds = new Set(group.account_ids ?? []);
    const eligible = accounts
      .filter(
        (a) =>
          memberIds.has(a.id) &&
          !excluded.has(a.platform) &&
          isPlatformSelectable(a.platform, policies) &&
          supportsContentType(a.platform, contentType),
      )
      .map((a) => a.id);
    if (eligible.length === 0) return;
    const allSelected = eligible.every((id) => selectedIds.includes(id));
    if (allSelected) {
      const nextIds = selectedIds.filter((id) => !eligible.includes(id));
      setSelectedIds(nextIds);
      setSelectedGroupIds((prev) => pruneSelectedGroups(nextIds, prev, contentType));
      if (activeTarget !== "__common__" && !nextIds.includes(activeTarget)) {
        setActiveTarget("__common__");
      }
      setNotice(`已取消勾选「${group.name}」分组（${eligible.length} 个账号）`);
    } else {
      const nextIds = Array.from(new Set([...selectedIds, ...eligible]));
      setSelectedIds(nextIds);
      setSelectedGroupIds((prev) => Array.from(new Set([...prev, group.id])));
      if (!tags.trim() && group.default_tags.length > 0) {
        setTags(group.default_tags.join(", "));
      }
      setNotice(`已加入「${group.name}」分组（当前共 ${nextIds.length} 个账号）`);
    }
    invalidatePreflight();
  };

  const handleSyncAccountScope = (srcId: string, scope: "platform" | "group") => {
    const src = accounts.find((a) => a.id === srcId);
    if (!src) return;
    const srcOv = accountOverrides[srcId] ?? {};
    const srcGroupSet = new Set(src.group_ids ?? []);
    const targets = selectedAccounts.filter((a) => {
      if (a.id === srcId) return false;
      if (scope === "platform") return a.platform === src.platform;
      return (a.group_ids ?? []).some((gid) => srcGroupSet.has(gid));
    });
    if (targets.length === 0) {
      setNotice(scope === "platform" ? "当前没有其他同平台已选账号" : "当前没有其他同分组已选账号");
      return;
    }
    setAccountOverrides((prev) => {
      const next = { ...prev };
      for (const t of targets) {
        const base = next[t.id] ?? {};
        next[t.id] = {
          ...base,
          title: srcOv.title,
          description: srcOv.description,
          tags: srcOv.tags,
          coverSlot: srcOv.coverSlot,
          coverPath: srcOv.coverPath,
          coverName: srcOv.coverName,
          coverPreviewUrl: srcOv.coverPreviewUrl,
          ...(t.platform === src.platform
            ? {
                shortTitle: srcOv.shortTitle,
                category: srcOv.category,
                originality: srcOv.originality,
                creationStatement: srcOv.creationStatement,
                channelName: srcOv.channelName,
              }
            : {}),
        };
      }
      return next;
    });
    invalidatePreflight();
    setNotice(
      `已将「${src.display_name}」的配置一键同步到 ${targets.length} 个${
        scope === "platform" ? `同平台（${PLATFORM_LABELS[src.platform] ?? src.platform}）` : "同分组"
      }账号`,
    );
  };

  const handleOptimizePublish = async (targetAccountId?: string) => {
    if (optimizing) return;
    const targetAcc = targetAccountId ? accounts.find((a) => a.id === targetAccountId) : undefined;
    const targetPlatforms = targetAcc
      ? [targetAcc.platform]
      : Array.from(new Set(selectedAccounts.map((a) => a.platform)));
    if (targetPlatforms.length === 0 && !title.trim() && !description.trim()) {
      setError("请先填写标题或选择目标账号后再使用智能优化");
      return;
    }

    const baseOv = targetAcc ? accountOverrides[targetAcc.id] : undefined;
    const reqTitle = baseOv?.title?.trim() || title.trim();
    const reqShort = baseOv?.shortTitle?.trim() || shortTitle.trim();
    const reqDesc = baseOv?.description?.trim() || description.trim();
    const reqTags = baseOv?.tags?.trim() ? parseTagsInput(baseOv.tags) : parseTagsInput(tags);
    const reqCategory = baseOv?.category?.trim() || category.trim();

    setError(null);
    setOptimizing(true);
    setAiUndoSnapshot({
      title,
      shortTitle,
      description,
      tags,
      category,
      accountOverrides: Object.fromEntries(
        Object.entries(accountOverrides).map(([k, v]) => [k, { ...v }]),
      ),
    });

    try {
      const res = await sauApi.optimizePublish({
        content_type: contentType,
        scope: targetAcc ? "account" : "all",
        mode: "auto",
        polish_common: !targetAcc,
        provider_id: activeAiProvider?.id ?? null,
        title: reqTitle,
        short_title: reqShort,
        description: reqDesc,
        tags: reqTags,
        category: reqCategory,
        platforms: targetPlatforms,
      });

      let appliedCount = 0;
      if (targetAcc) {
        const sug = res.by_platform[targetAcc.platform];
        if (sug) {
          const patch: Partial<AccountOverride> = {};
          if (sug.title != null && sug.title.trim()) patch.title = sug.title.trim();
          if (sug.short_title != null && sug.short_title.trim()) patch.shortTitle = sug.short_title.trim();
          if (sug.description != null && sug.description.trim()) patch.description = sug.description.trim();
          if (sug.tags && sug.tags.length > 0) patch.tags = sug.tags.join(", ");
          if (sug.category != null && sug.category.trim()) patch.category = sug.category.trim();
          if (Object.keys(patch).length > 0) {
            updateAccountOverride(targetAcc.id, patch);
            appliedCount = 1;
          }
        }
      } else {
        if (res.common) {
          if (res.common.title?.trim()) setTitle(res.common.title.trim());
          if (res.common.description?.trim()) setDescription(res.common.description.trim());
          if (res.common.tags && res.common.tags.length > 0) setTags(res.common.tags.join(", "));
        }
        const nextOvPatch: Record<string, Partial<AccountOverride>> = {};
        for (const acc of selectedAccounts) {
          const sug = res.by_platform[acc.platform];
          if (!sug) continue;
          const patch: Partial<AccountOverride> = {};
          if (sug.title != null && sug.title.trim()) patch.title = sug.title.trim();
          if (sug.short_title != null && sug.short_title.trim()) patch.shortTitle = sug.short_title.trim();
          if (sug.description != null && sug.description.trim()) patch.description = sug.description.trim();
          if (sug.tags && sug.tags.length > 0) patch.tags = sug.tags.join(", ");
          if (sug.category != null && sug.category.trim()) patch.category = sug.category.trim();
          if (Object.keys(patch).length > 0) {
            nextOvPatch[acc.id] = patch;
            appliedCount += 1;
          }
        }
        if (Object.keys(nextOvPatch).length > 0) {
          setAccountOverrides((prev) => {
            const next = { ...prev };
            for (const [aid, patch] of Object.entries(nextOvPatch)) {
              next[aid] = { ...(next[aid] ?? {}), ...patch };
            }
            return next;
          });
        }
        invalidatePreflight();
      }

      const engineTag =
        res.used_engine === "ai"
          ? `AI（${res.provider_name || res.model || "模型"}）`
          : "本地规则引擎";
      const fbNote = res.fallback_reason ? ` · ${res.fallback_reason}` : "";
      setNotice(
        appliedCount > 0
          ? `已使用 ${engineTag} 智能优化 ${appliedCount} 个账号文案与限制项${fbNote}`
          : `${engineTag} 检查完成：当前内容已符合所选平台限制${fbNote}`,
      );
    } catch (err) {
      setAiUndoSnapshot(null);
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setOptimizing(false);
    }
  };

  const handleUndoAiOptimize = () => {
    if (!aiUndoSnapshot) return;
    setTitle(aiUndoSnapshot.title);
    setShortTitle(aiUndoSnapshot.shortTitle);
    setDescription(aiUndoSnapshot.description);
    setTags(aiUndoSnapshot.tags);
    setCategory(aiUndoSnapshot.category);
    setAccountOverrides(aiUndoSnapshot.accountOverrides);
    setAiUndoSnapshot(null);
    invalidatePreflight();
    setNotice("已撤销上次智能优化");
  };

  // Reconcile restored draft account targets once account data is available so deleted or disabled accounts never block preflight.
  useEffect(() => {
    if (accounts.length === 0 || selectedIds.length === 0) return;
    const validSet = new Set(
      accounts.filter((a) => isPlatformSelectable(a.platform, policies)).map((a) => a.id),
    );
    const removedIds = selectedIds.filter((id) => !validSet.has(id));
    if (removedIds.length === 0) return;
    const liveIds = selectedIds.filter((id) => validSet.has(id));
    const removedSet = new Set(removedIds);
    setSelectedIds(liveIds);
    setSelectedGroupIds((prev) => pruneSelectedGroups(liveIds, prev, contentType));
    setAccountOverrides((prev) => {
      const next = { ...prev };
      removedSet.forEach((id) => {
        if (next[id]?.coverPreviewUrl) URL.revokeObjectURL(next[id].coverPreviewUrl!);
        delete next[id];
      });
      return next;
    });
    invalidatePreflight();
    setNotice(`已自动移除 ${removedIds.length} 个不可用或风控停用的目标账号，请核对当前所选账号后再检查。`);
  }, [accounts, contentType, invalidatePreflight, policies, pruneSelectedGroups, selectedIds]);

  const applyTemplate = (tpl: PublishTemplate) => {
    const prevSnapshot = {
      name: tpl.name,
      contentType,
      selectedIds: [...selectedIds],
      selectedGroupIds: [...selectedGroupIds],
      category,
      tags,
      originality,
      creationStatement,
      description,
      deliveryMode,
    };
    const hasTargeting = tpl.account_ids.length > 0 || tpl.group_ids.length > 0;
    const prevCount = selectedIds.length;
    setContentType(tpl.content_type);
    const validAccounts = accounts.filter(
      (a) =>
        isPlatformSelectable(a.platform, policies) &&
        supportsContentType(a.platform, tpl.content_type),
    );
    const nextIds = new Set<string>();
    for (const aid of tpl.account_ids) {
      if (validAccounts.some((a) => a.id === aid)) nextIds.add(aid);
    }
    for (const gid of tpl.group_ids) {
      const grp = groups.find((g) => g.id === gid);
      if (!grp) continue;
      const excl = new Set(grp.excluded_platforms ?? []);
      for (const a of validAccounts) {
        if (grp.account_ids.includes(a.id) && !excl.has(a.platform)) nextIds.add(a.id);
      }
    }
    if (hasTargeting) {
      setSelectedIds(Array.from(nextIds));
      setSelectedGroupIds(tpl.group_ids);
    }
    if (tpl.category) setCategory(tpl.category);
    if (tpl.tags.length > 0) setTags(tpl.tags.join(", "));
    if (tpl.originality) setOriginality(tpl.originality);
    if (tpl.creation_statement) setCreationStatement(tpl.creation_statement);
    if (tpl.description_suffix && !description.includes(tpl.description_suffix)) {
      setDescription((prev) => (prev.trim() ? `${prev.trimEnd()}\n\n${tpl.description_suffix}` : tpl.description_suffix));
    }
    // P0-3 safety: NEVER silently flip executionMode (dry_run stays dry_run).
    // Only apply deliveryMode if the template explicitly specifies one (never "keep").
    if (
      executionMode === "live" &&
      (tpl.default_publish_mode === "immediate" ||
        tpl.default_publish_mode === "scheduled")
    ) {
      setDeliveryMode(tpl.default_publish_mode);
    }
    setLastTemplateUndo(prevSnapshot);
    invalidatePreflight();
    const targetDelta = hasTargeting ? `（目标账号：${prevCount} → ${nextIds.size} 个）` : "";
    if (hasTargeting && nextIds.size === 0) {
      setError(`模板「${tpl.name}」指定的目标分组或账号已失效或不支持当前内容形态，已清空已选账号，请重新勾选目标账号。`);
      setNotice(null);
    } else {
      setError(null);
      setNotice(
        `已应用发布模板「${tpl.name}」${targetDelta}${executionMode === "dry_run" ? " · 已保持模拟演练模式" : ""}`,
      );
    }
  };

  const handleUndoTemplate = () => {
    if (!lastTemplateUndo) return;
    setContentType(lastTemplateUndo.contentType);
    setSelectedIds(lastTemplateUndo.selectedIds);
    setSelectedGroupIds(lastTemplateUndo.selectedGroupIds);
    setCategory(lastTemplateUndo.category);
    setTags(lastTemplateUndo.tags);
    setOriginality(lastTemplateUndo.originality);
    setCreationStatement(lastTemplateUndo.creationStatement);
    setDescription(lastTemplateUndo.description);
    setDeliveryMode(lastTemplateUndo.deliveryMode);
    setLastTemplateUndo(null);
    invalidatePreflight();
    setNotice("已撤销上次套用的模板");
  };

  const applyLastSettings = () => {
    const last = loadLastPublishSettings();
    if (!last) {
      setNotice("暂无可沿用的上次投稿设置");
      return;
    }
    const validIds = last.selectedIds.filter((id) => {
      const acc = accounts.find((a) => a.id === id);
      return (
        acc &&
        isPlatformSelectable(acc.platform, policies) &&
        supportsContentType(acc.platform, contentType)
      );
    });
    const hadTargets = last.selectedIds.length > 0 || last.selectedGroupIds.length > 0;
    setSelectedIds(validIds);
    setSelectedGroupIds(pruneSelectedGroups(validIds, last.selectedGroupIds, contentType));
    if (last.category) setCategory(last.category);
    if (last.originality) setOriginality(last.originality);
    if (last.creationStatement) setCreationStatement(last.creationStatement);
    if (last.tags) setTags(last.tags);
    setAiDeclaration(last.aiDeclaration);
    invalidatePreflight();
    if (hadTargets && validIds.length === 0) {
      setError("上次投稿的目标账号均已删除或不支持当前内容形态，已清空已选账号，请重新勾选。");
      setNotice(null);
    } else {
      setError(null);
      setNotice("已沿用上次投稿的账号、分类、标签与声明（未带入旧素材、标题或过期时间）");
    }
  };

  const handleSaveAsTemplate = async () => {
    if (!newTemplateName.trim()) return;
    try {
      const exactGroupIds = pruneSelectedGroups(selectedIds, selectedGroupIds, contentType);
      const groupCoveredIds = new Set<string>();
      for (const gid of exactGroupIds) {
        const grp = groups.find((g) => g.id === gid);
        if (!grp) continue;
        const excl = new Set(grp.excluded_platforms ?? []);
        for (const a of accounts) {
          if (
            (grp.account_ids ?? []).includes(a.id) &&
            !excl.has(a.platform) &&
            isPlatformSelectable(a.platform, policies) &&
            supportsContentType(a.platform, contentType)
          ) {
            groupCoveredIds.add(a.id);
          }
        }
      }
      // Store only independently selected accounts outside exactGroupIds so future group exclusions take effect.
      const standaloneAccountIds = selectedIds.filter((id) => !groupCoveredIds.has(id));
      await sauApi.createTemplate({
        name: newTemplateName.trim(),
        content_type: contentType,
        group_ids: exactGroupIds,
        account_ids: standaloneAccountIds,
        category: category.trim(),
        tags: parseTagsInput(tags),
        description_suffix: newTemplateSuffix.trim(),
        originality,
        creation_statement: creationStatement,
        default_publish_mode: "keep",
        default_schedule_time: "18:00",
      });
      setShowSaveTemplateDialog(false);
      setNewTemplateName("");
      setNewTemplateSuffix("");
      onRefreshTemplates();
      setNotice("已保存为发布模板，下次可一键套用");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSaveLocalDraft = async () => {
    const reqSession = sessionSeqRef.current;
    try {
      setAutosaveState("saving");
      setAutosaveStatus("保存中...");
      const prevAutosaveId = autosaveIdRef.current;
      const isFormal = Boolean(draftId && !draftId.startsWith("autosave_"));
      const nextDraftId = isFormal ? draftId! : undefined;
      const h1Match =
        contentType === "article" ? articleBody.match(/^\s*#\s+(.+)$/m) : null;
      const derivedDraftTitle =
        title.trim() || h1Match?.[1]?.trim() || videoMeta?.filename || "未命名草稿";
      const saved = await sauApi.saveDraft({
        id: nextDraftId,
        title: derivedDraftTitle.slice(0, 120),
        content_type: contentType,
        data: currentDraftData as unknown as Record<string, unknown>,
        is_autosave: false,
        promote_autosave: !isFormal && prevAutosaveId === "autosave_current",
      });
      if (!isFormal && prevAutosaveId && prevAutosaveId !== "autosave_current" && prevAutosaveId !== saved.id) {
        void sauApi.deleteDraft(prevAutosaveId).catch(() => {});
      }
      onRefreshDraftsRef.current();
      if (sessionSeqRef.current !== reqSession) return;
      autosaveIdRef.current = saved.id;
      setDraftId(saved.id);
      saveAutosaveDraft({ ...currentDraftData, draftId: saved.id, updatedAt: new Date().toISOString() });
      setAutosaveState("saved");
      setAutosaveStatus("已存为本地草稿");
      setNotice("已保存到「草稿箱 · 本地草稿」");
    } catch (err) {
      if (sessionSeqRef.current !== reqSession) return;
      setAutosaveState("error");
      setAutosaveStatus("保存失败");
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const updateAccountOverride = (accountId: string, patch: Partial<AccountOverride>) => {
    setAccountOverrides((prev) => ({
      ...prev,
      [accountId]: { ...(prev[accountId] ?? {}), ...patch },
    }));
    invalidatePreflight();
  };

  const resetAccountOverride = (accountId: string) => {
    setAccountOverrides((prev) => {
      const copy = { ...prev };
      const oldUrl = copy[accountId]?.coverPreviewUrl;
      if (oldUrl) URL.revokeObjectURL(oldUrl);
      delete copy[accountId];
      return copy;
    });
    invalidatePreflight();
  };

  const moveNoteImage = (idx: number, dir: -1 | 1) => {
    setNoteImages((prev) => {
      const next = [...prev];
      const target = idx + dir;
      if (target < 0 || target >= next.length) return prev;
      [next[idx], next[target]] = [next[target], next[idx]];
      return next;
    });
    invalidatePreflight();
  };

  const reorderNoteImage = (fromIdx: number, toIdx: number) => {
    if (fromIdx === toIdx || fromIdx < 0 || toIdx < 0) return;
    setNoteImages((prev) => {
      if (fromIdx >= prev.length || toIdx >= prev.length) return prev;
      const next = [...prev];
      const [moved] = next.splice(fromIdx, 1);
      next.splice(toIdx, 0, moved);
      return next;
    });
    invalidatePreflight();
  };

  const insertFocusMarkdown = (before: string, after = "", placeholder = "内容") => {
    const el = focusTextareaRef.current;
    if (!el) {
      setArticleBody((prev) => `${prev}${prev.endsWith("\n") || !prev ? "" : "\n"}${before}${placeholder}${after}`);
      invalidatePreflight();
      return;
    }
    const start = el.selectionStart ?? articleBody.length;
    const end = el.selectionEnd ?? articleBody.length;
    const selected = articleBody.slice(start, end) || placeholder;
    const next = articleBody.slice(0, start) + before + selected + after + articleBody.slice(end);
    setArticleBody(next);
    invalidatePreflight();
    requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(start + before.length, start + before.length + selected.length);
    });
  };

  useEffect(() => {
    if (!articleFocusMode) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setArticleFocusMode(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [articleFocusMode]);

  const removeNoteImage = (idx: number) => {
    setNoteImages((prev) => {
      const target = prev[idx];
      if (target?.previewUrl) URL.revokeObjectURL(target.previewUrl);
      return prev.filter((_, i) => i !== idx);
    });
    invalidatePreflight();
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
      setArticleBody((prev) =>
        prev.trim() ? `${prev.trimEnd()}\n\n${snippets.join("\n\n")}\n` : `${snippets.join("\n\n")}\n`,
      );
      invalidatePreflight();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setIngesting(false);
    }
  };

  const effectiveIsDryRun = executionMode === "dry_run";
  const effectiveScheduleMode: PublishMode =
    deliveryMode === "scheduled" ? "scheduled" : "automatic";

  const parsedCommonTags = useMemo(() => parseTagsInput(tags), [tags]);
  const hasSharedCover = useMemo(
    () => Object.values(covers).some((entry) => Boolean(entry?.path?.trim())),
    [covers],
  );
  const liveValidation = useMemo(
    () =>
      evaluateComposerValidation({
        accounts,
        selectedIds,
        policies,
        contentType,
        title,
        description,
        tags: parsedCommonTags,
        tagOverflowPolicy,
        shortTitle,
        channelName,
        paidPromotion,
        aiDeclaration,
        dryRun: effectiveIsDryRun,
        noteImagesCount: noteImages.length,
        hasSharedCover,
        accountOverrides,
        parseTags: parseTagsInput,
      }),
    [
      accounts,
      selectedIds,
      policies,
      contentType,
      title,
      description,
      parsedCommonTags,
      tagOverflowPolicy,
      shortTitle,
      channelName,
      paidPromotion,
      aiDeclaration,
      effectiveIsDryRun,
      noteImages.length,
      hasSharedCover,
      accountOverrides,
    ],
  );

  const runPreflight = async (targetAccountIds = selectedIds): Promise<PreflightResult | null> => {
    setError(null);
    if (targetAccountIds.length === 0) {
      setError("请先在右侧选择至少一个目标账号");
      return null;
    }
    const missingNow = await verifySelectedMediaExists();
    if (missingNow.length > 0) {
      const names = missingNow
        .slice(0, 3)
        .map((p) => p.split(/[\\/]/).pop() || p)
        .join("、");
      setError(
        `检测到本地素材文件已丢失或被移动（${names}${missingNow.length > 3 ? ` 等 ${missingNow.length} 个` : ""}），请重新选择后再提交。`,
      );
      return null;
    }
    const reqSeq = preflightReqSeqRef.current + 1;
    preflightReqSeqRef.current = reqSeq;
    const snapCoverMap = buildCoverMap();
    const snapDraftData: ComposerDraftData = {
      ...currentDraftData,
      covers: { ...currentDraftData.covers },
      noteImages: currentDraftData.noteImages.map((img) => ({ ...img })),
      articleAssets: currentDraftData.articleAssets.map((a) => ({ ...a })),
      selectedIds: [...targetAccountIds],
      selectedGroupIds: [...selectedGroupIds],
      accountOverrides: Object.fromEntries(
        Object.entries(accountOverrides).map(([k, v]) => [k, { ...v }]),
      ),
    };
    const snapCustomized = new Set(customizedAccountIds);
    const snapCoverPreviews = { ...coverPreviewByPath };
    const snapPublishAction = publishAction;
    const snapScheduleMode = effectiveScheduleMode;
    const snapIsDryRun = effectiveIsDryRun;
    const snapScheduledAt = scheduledAt;

    const tagList = parseTagsInput(snapDraftData.tags);
    const platformScheduledAt: Record<string, string> = {};
    const perAccountOverridesPayload: Record<string, Record<string, unknown>> = {};
    for (const id of targetAccountIds) {
      const ov = snapDraftData.accountOverrides[id];
      if (!ov) continue;
      const entry: Record<string, unknown> = {};
      if (ov.title?.trim()) entry.title = ov.title.trim();
      if (ov.shortTitle?.trim()) entry.short_title = ov.shortTitle.trim();
      if (ov.description?.trim()) entry.description = ov.description.trim();
      if (ov.tags?.trim()) entry.tags = parseTagsInput(ov.tags);
      if (ov.category?.trim()) entry.category = ov.category.trim();
      if (ov.originality) entry.originality = ov.originality;
      if (ov.creationStatement) entry.creation_statement = ov.creationStatement;
      if (ov.channelName?.trim()) entry.channel_name = ov.channelName.trim();
      const resolvedCov = resolveOverrideCoverPath(ov);
      if (resolvedCov) entry.cover_path = resolvedCov;
      if (snapScheduleMode === "scheduled" && ov.scheduledAt) {
        platformScheduledAt[id] = ov.scheduledAt;
        entry.scheduled_at = ov.scheduledAt;
      }
      if (Object.keys(entry).length > 0) perAccountOverridesPayload[id] = entry;
    }
    setChecking(true);
    try {
      const res = await sauApi.validateBatch({
        content_type: snapDraftData.contentType,
        video_path: snapDraftData.contentType === "video" ? snapDraftData.videoPath.trim() : "",
        media_paths: snapDraftData.contentType === "image_note" ? snapDraftData.noteImages.map((i) => i.path) : [],
        content_body: snapDraftData.contentType === "article" ? snapDraftData.articleBody : "",
        title: snapDraftData.title.trim(),
        short_title: snapDraftData.shortTitle.trim() || null,
        category: snapDraftData.category.trim() || null,
        originality: snapDraftData.originality || null,
        creation_statement: snapDraftData.creationStatement || null,
        description: snapDraftData.description.trim(),
        tags: tagList,
        tag_overflow_policy: snapDraftData.tagOverflowPolicy ?? tagOverflowPolicy,
        cover_map: snapCoverMap,
        publish_mode: snapScheduleMode,
        save_draft: false,
        ai_declaration: snapDraftData.aiDeclaration,
        channel_name: snapDraftData.channelName.trim() || null,
        paid_promotion: snapDraftData.paidPromotion,
        scheduled_at: snapScheduleMode === "scheduled" ? snapScheduledAt : null,
        platform_scheduled_at: platformScheduledAt,
        per_account_overrides: perAccountOverridesPayload,
        dry_run: snapIsDryRun,
        allow_high_risk_auto_publish: false,
        account_ids: targetAccountIds,
      });
      // Drop stale response if user edited form while validateBatch was in flight.
      if (preflightReqSeqRef.current !== reqSeq) {
        return null;
      }
      setPreflight(res);
      setValidatedSnapshot({
        draftData: snapDraftData,
        coverMap: snapCoverMap,
        publishAction: snapPublishAction,
        effectiveScheduleMode: snapScheduleMode,
        effectiveIsDryRun: snapIsDryRun,
        scheduledAt: snapScheduledAt,
        selectedIds: [...targetAccountIds],
        selectedGroupIds: [...selectedGroupIds],
        accountOverrides: snapDraftData.accountOverrides,
        customizedAccountIds: snapCustomized,
        coverPreviewByPath: snapCoverPreviews,
      });
      return res;
    } catch (err) {
      if (preflightReqSeqRef.current === reqSeq) {
        setError(err instanceof Error ? err.message : String(err));
      }
      return null;
    } finally {
      if (preflightReqSeqRef.current === reqSeq) {
        setChecking(false);
      }
    }
  };

  const handleOpenConfirm = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (contentType === "video" && !videoPath.trim()) {
      return setError("请先拖入或选择视频文件");
    }
    if (contentType === "audio" && !videoPath.trim()) {
      return setError("请先拖入或选择音频文件");
    }
    if (contentType === "image_note" && noteImages.length === 0) {
      return setError("请至少拖入或添加 1 张图片");
    }
    if (contentType === "article" && !articleBody.trim()) {
      return setError("请输入文章正文或导入 Markdown / HTML 文件");
    }
    if (selectedIds.length === 0) {
      return setError("请至少选择一个支持当前形态的目标账号");
    }
    if (deliveryMode === "scheduled" && !scheduledAt) {
      return setError("请选择定时发布时间，或切换到「立即发布」");
    }
    const res = await runPreflight(selectedIds);
    if (res) {
      setShowConfirmDialog(true);
    }
  };

  const handleFinalSubmit = async (accountIdsToSubmit: string[]) => {
    if (accountIdsToSubmit.length === 0) return;
    const submitSession = sessionSeqRef.current;
    const submitDraftId = draftId;
    const submitAutosaveId = autosaveIdRef.current;
    setError(null);
    // Always submit the exact immutable validated snapshot shown in the confirmation dialog.
    const snap = validatedSnapshot;
    const d = snap ? snap.draftData : currentDraftData;
    const sCoverMap = snap ? snap.coverMap : buildCoverMap();
    const sMode = snap ? snap.effectiveScheduleMode : effectiveScheduleMode;
    const sIsDry = snap ? snap.effectiveIsDryRun : effectiveIsDryRun;
    const sScheduledAt = snap ? snap.scheduledAt : scheduledAt;
    const sGroupIds = snap ? snap.selectedGroupIds : selectedGroupIds;
    const sAllSelectedIds = snap ? snap.selectedIds : selectedIds;
    const sOverrides = snap ? snap.accountOverrides : accountOverrides;
    const commonTags = parseTagsInput(d.tags);

    const composerSnapshot: Record<string, unknown> = {
      ...d,
      draftId: null,
      selectedIds: accountIdsToSubmit,
      accountOverrides: Object.fromEntries(
        accountIdsToSubmit
          .filter((id) => sOverrides[id])
          .map((id) => [
            id,
            {
              title: sOverrides[id].title,
              shortTitle: sOverrides[id].shortTitle,
              description: sOverrides[id].description,
              tags: sOverrides[id].tags,
              category: sOverrides[id].category,
              originality: sOverrides[id].originality,
              creationStatement: sOverrides[id].creationStatement,
              channelName: sOverrides[id].channelName,
              coverSlot: sOverrides[id].coverSlot,
              coverPath: sOverrides[id].coverPath,
              coverName: sOverrides[id].coverName,
              scheduledAt: sOverrides[id].scheduledAt,
            },
          ]),
      ),
    };

    const bodyPayload: Record<string, unknown> = {
      title_hint: d.title.trim(),
      content_type: d.contentType,
      cover_map: sCoverMap,
      scheduled_at: sMode === "scheduled" ? sScheduledAt : null,
      ai_declaration: d.aiDeclaration,
      dry_run: sIsDry,
      allow_high_risk_auto_publish: false,
      tag_overflow_policy: d.tagOverflowPolicy ?? tagOverflowPolicy,
      group_ids: sGroupIds,
      composer_snapshot: composerSnapshot,
      jobs: accountIdsToSubmit.map((account_id) => {
        const acc = accounts.find((a) => a.id === account_id);
        const ov = sOverrides[account_id] ?? {};
        const accTags = ov.tags?.trim() ? parseTagsInput(ov.tags) : commonTags;
        const accTitle = ov.title?.trim() || d.title.trim();
        const accShortTitle = ov.shortTitle?.trim() || d.shortTitle.trim() || null;
        const accDesc = ov.description?.trim() || d.description.trim();
        const accCategory = ov.category?.trim() || d.category.trim() || null;
        const accOriginality = ov.originality || d.originality || null;
        const accStatement = ov.creationStatement || d.creationStatement || null;
        const accChannel = ov.channelName?.trim() || d.channelName.trim() || null;
        const accCoverPath =
          ov.coverPath?.trim() ||
          (ov.coverSlot && ov.coverSlot !== "auto" && ov.coverSlot !== "custom"
            ? sCoverMap[ov.coverSlot] || null
            : null);
        const accSchedule =
          sMode === "scheduled" ? (ov.scheduledAt ?? sScheduledAt) : null;
        const accStrategy =
          sMode === "scheduled" && acc
            ? policies[acc.platform]?.supports_platform_schedule
              ? "platform"
              : "local"
            : null;
        return {
          account_id,
          payload: {
            title: accTitle,
            short_title: accShortTitle,
            description: accDesc,
            digest: d.contentType === "article" ? accDesc || null : null,
            author: d.articleAuthor.trim() || null,
            cover_path: accCoverPath,
            cover_index: d.coverIndex ? Number(d.coverIndex) : null,
            article_assets: d.contentType === "article" ? d.articleAssets.map((a) => a.path) : [],
            category: accCategory,
            originality: accOriginality,
            repost_source: d.repostSource.trim() || null,
            creation_statement: accStatement,
            channel_name: accChannel,
            paid_promotion: d.paidPromotion,
            save_draft: false,
            tags: accTags,
            ai_declaration: d.aiDeclaration,
            dry_run: sIsDry,
            publish_mode: sMode,
            schedule_strategy: accStrategy,
            content_type: d.contentType,
            scheduled_at: accSchedule,
          },
        };
      }),
    };

    setSubmitting(true);
    try {
      if (d.contentType === "video" || d.contentType === "audio") {
        const cleanPath = d.videoPath.trim();
        const info = await sauApi.inspectLocalMedia(cleanPath);
        if (sessionSeqRef.current !== submitSession) return;
        if (d.videoSha.trim() && info.sha256 !== d.videoSha.trim()) {
          setVideoSha(info.sha256);
          setVideoMeta(info);
          invalidatePreflight();
          setShowConfirmDialog(false);
          setError("视频文件内容已发生变化，已更新文件指纹并重置检查状态，请重新点击检查确认后再提交");
          return;
        }
        const realSha = info.sha256;
        if (!d.videoSha.trim()) {
          setVideoSha(realSha);
          setVideoMeta(info);
        }
        bodyPayload.video_path = cleanPath;
        bodyPayload.video_sha256 = realSha;
      } else if (d.contentType === "image_note") {
        bodyPayload.media_paths = d.noteImages.map((i) => i.path);
        bodyPayload.content_body = d.description.trim();
      } else {
        bodyPayload.content_body = d.articleBody;
        bodyPayload.article_theme = d.articleTheme;
      }

      const created = await sauApi.createBatch(bodyPayload);
      const stillSameSession = sessionSeqRef.current === submitSession;
      if (stillSameSession) {
        // Stop any pending debounced autosave from the stale pre-submit state before updating draft/UI.
        suppressSeqRef.current += 1;
        sessionSeqRef.current += 1;
        suppressAutosaveRef.current = true;
        pendingAutosaveRef.current = null;
      }
      saveLastPublishSettings({
        selectedIds: accountIdsToSubmit,
        selectedGroupIds: sGroupIds,
        category: d.category,
        originality: d.originality,
        creationStatement: d.creationStatement,
        tags: d.tags,
        aiDeclaration: d.aiDeclaration,
      });

      // Dry-run never publishes externally, so preserve saved local drafts and autosave.
      if (!bodyPayload.dry_run) {
        const remainingIds = sAllSelectedIds.filter((id) => !accountIdsToSubmit.includes(id));
        if (remainingIds.length > 0) {
          const remainingOverrides = Object.fromEntries(
            remainingIds
              .filter((id) => sOverrides[id])
              .map((id) => [
                id,
                {
                  title: sOverrides[id].title,
                  shortTitle: sOverrides[id].shortTitle,
                  description: sOverrides[id].description,
                  tags: sOverrides[id].tags,
                  category: sOverrides[id].category,
                  originality: sOverrides[id].originality,
                  creationStatement: sOverrides[id].creationStatement,
                  channelName: sOverrides[id].channelName,
                  coverSlot: sOverrides[id].coverSlot,
                  coverPath: sOverrides[id].coverPath,
                  coverName: sOverrides[id].coverName,
                  scheduledAt: sOverrides[id].scheduledAt,
                },
              ]),
          );
          const isFormalDraft = Boolean(submitDraftId && !submitDraftId.startsWith("autosave_"));
          const remainingDraftBase: ComposerDraftData = {
            ...d,
            draftId: isFormalDraft ? submitDraftId : null,
            selectedIds: remainingIds,
            accountOverrides: remainingOverrides,
            updatedAt: new Date().toISOString(),
          };
          const savedRem = await sauApi
            .saveDraft({
              id: isFormalDraft ? submitDraftId! : undefined,
              title: `${d.title.trim() || d.videoFilename || "未命名草稿"}（剩余 ${remainingIds.length} 个账号待发）`,
              content_type: d.contentType,
              data: remainingDraftBase as unknown as Record<string, unknown>,
              is_autosave: false,
              promote_autosave: submitAutosaveId === "autosave_current",
            })
            .catch(() => null);
          const authoritativeId = savedRem?.id ?? (isFormalDraft ? submitDraftId : null);
          if (authoritativeId) {
            if (stillSameSession) {
              autosaveIdRef.current = authoritativeId;
              setDraftId(authoritativeId);
              saveAutosaveDraft({ ...remainingDraftBase, draftId: authoritativeId });
            }
            if (submitDraftId && submitDraftId !== authoritativeId) {
              void sauApi.deleteDraft(submitDraftId).catch(() => {});
            }
            if (
              submitAutosaveId &&
              submitAutosaveId !== "autosave_current" &&
              submitAutosaveId !== authoritativeId
            ) {
              void sauApi.deleteDraft(submitAutosaveId).catch(() => {});
            }
            if (savedRem && submitAutosaveId === "autosave_current") {
              void sauApi.deleteDraft("autosave_current").catch(() => {});
            }
          } else if (stillSameSession) {
            saveAutosaveDraft(remainingDraftBase);
          }
          if (stillSameSession) {
            setSelectedIds(remainingIds);
            setAccountOverrides(remainingOverrides);
            setSelectedGroupIds([]);
            setNotice(`已提交 ${accountIdsToSubmit.length} 个账号，剩余 ${remainingIds.length} 个未提交账号已保留在草稿箱。`);
          }
        } else {
          if (stillSameSession) {
            clearAutosaveDraft();
          }
          if (submitDraftId) {
            void sauApi.deleteDraft(submitDraftId).catch(() => {});
          }
          if (submitAutosaveId && submitAutosaveId !== submitDraftId) {
            void sauApi.deleteDraft(submitAutosaveId).catch(() => {});
          }
        }
      }
      onRefreshDraftsRef.current();
      if (stillSameSession) {
        setShowConfirmDialog(false);
        onSubmitted(created);
      }
    } catch (err) {
      if (sessionSeqRef.current === submitSession) {
        setError(err instanceof Error ? err.message : String(err));
        setShowConfirmDialog(false);
      }
    } finally {
      setSubmitting(false);
    }
  };

  const primaryButtonText = useMemo(() => {
    const n = selectedIds.length;
    if (submitting) return "正在提交...";
    if (checking) return "正在检查...";
    if (executionMode === "dry_run") return n > 0 ? `模拟检查 ${n} 个账号` : "开始模拟投稿";
    if (deliveryMode === "scheduled") return n > 0 ? `确认定时排期（${n} 个账号）` : "确认定时排期";
    return n > 0 ? `确认发布到 ${n} 个账号` : "立即发布";
  }, [checking, deliveryMode, executionMode, selectedIds.length, submitting]);

  // Keyboard ArrowUp/ArrowDown switcher across common draft + selected accounts
  const filteredRailAccounts = useMemo(() => {
    const q = railSearch.trim().toLowerCase();
    return selectedAccounts.filter((acc) => {
      if (railFilter === "customized" && !customizedAccountIds.has(acc.id)) return false;
      if (railFilter === "issues" && !(liveValidation.perAccount[acc.id]?.all.length > 0)) return false;
      if (!q) return true;
      const pLabel = PLATFORM_LABELS[acc.platform] ?? acc.platform;
      return `${acc.display_name} ${pLabel} ${acc.platform}`.toLowerCase().includes(q);
    });
  }, [customizedAccountIds, liveValidation.perAccount, railFilter, railSearch, selectedAccounts]);

  const stepActiveAccount = useCallback(
    (delta: -1 | 1) => {
      const ids = ["__common__", ...filteredRailAccounts.map((a) => a.id)];
      if (ids.length <= 1) return;
      const curIdx = Math.max(0, ids.indexOf(activeTarget));
      const nextIdx = (curIdx + delta + ids.length) % ids.length;
      setActiveTarget(ids[nextIdx]);
    },
    [activeTarget, filteredRailAccounts],
  );

  const jumpToNextIssue = useCallback(() => {
    const issueAccounts = selectedAccounts.filter(
      (a) => (liveValidation.perAccount[a.id]?.all.length ?? 0) > 0,
    );
    if (issueAccounts.length === 0) return;
    const curIdx = issueAccounts.findIndex((a) => a.id === activeTarget);
    const next = issueAccounts[(curIdx + 1) % issueAccounts.length];
    setActiveTarget(next.id);
  }, [activeTarget, liveValidation.perAccount, selectedAccounts]);

  useEffect(() => {
    if (activeTarget !== "__common__" && !selectedIds.includes(activeTarget)) {
      setActiveTarget("__common__");
    }
  }, [activeTarget, selectedIds]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (showAccountPicker || showAiConfigDialog || showConfirmDialog || showAddAccount || articleFocusMode) return;
      const tag = (e.target as HTMLElement | null)?.tagName?.toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        stepActiveAccount(1);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        stepActiveAccount(-1);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [articleFocusMode, showAccountPicker, showAddAccount, showAiConfigDialog, showConfirmDialog, stepActiveAccount]);

  const initialCoverImageForTool =
    covers["16:9"]?.previewUrl ?? covers["4:3"]?.previewUrl ?? covers["3:4"]?.previewUrl ?? null;

  return (
    <form onSubmit={handleOpenConfirm} className="space-y-4 pb-20">
      {/* Header + Content type switcher + Template shortcuts */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">新建投稿</h1>
          <p className="mt-1 text-xs text-muted-foreground">
            顶部广角选号 · 左侧切换账号（支持 ↑ ↓）· 中间逐号精修与一键优化 · 右侧实时拟真预览。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {autosaveStatus && (
            <button
              type="button"
              onClick={autosaveState === "error" ? () => void handleSaveLocalDraft() : undefined}
              className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs ${
                autosaveState === "error"
                  ? "border-rose-300 bg-rose-50 text-rose-700 hover:bg-rose-100 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-300"
                  : "border-border bg-card text-muted-foreground"
              }`}
            >
              {autosaveState === "saving" ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Clock className="h-3 w-3" />
              )}
              {autosaveState === "error" ? "保存失败（点此重试）" : autosaveStatus}
            </button>
          )}
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => {
              resetComposerBlank();
              setNotice("已新建空白稿件（已有草稿已保留在草稿箱）");
            }}
          >
            <Plus className="h-3.5 w-3.5" />
            新建空白稿
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={handleSaveLocalDraft}>
            <Save className="h-3.5 w-3.5" />
            存为草稿
          </Button>
          <TabsBar
            layoutId="composer-content-type"
            value={contentType}
            onChange={(v) => handleSwitchContentType(v as ContentType)}
            options={[
              { value: "video", label: "视频" },
              { value: "image_note", label: "图文" },
              { value: "article", label: "文章" },
              { value: "audio", label: "音频" },
            ]}
          />
        </div>
      </div>

      {/* Template & reuse bar */}
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-card px-3.5 py-2.5 text-xs">
        <span className="inline-flex items-center gap-1 font-medium text-muted-foreground">
          <Sparkles className="h-3.5 w-3.5" />
          快捷配置
        </span>
        <Button type="button" variant="secondary" size="sm" onClick={applyLastSettings}>
          <History className="h-3.5 w-3.5" />
          沿用上次设置
        </Button>
        {templates.map((tpl) => (
          <button
            key={tpl.id}
            type="button"
            onClick={() => applyTemplate(tpl)}
            className="rounded-md border border-border bg-surface-subtle px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:border-foreground/30"
          >
            {tpl.name}
          </button>
        ))}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={optimizing}
            onClick={() => void handleOptimizePublish()}
            title={
              activeAiProvider
                ? `使用 ${activeAiProvider.name}（${activeAiProvider.model}）智能优化通用与各平台文案`
                : "未配置 AI Key，将使用本地规则引擎智能精简合规；点右侧齿轮可配置 DeepSeek"
            }
          >
            {optimizing ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Sparkles className="h-3.5 w-3.5 text-[var(--brand)]" />
            )}
            一键智能优化
          </Button>
          <button
            type="button"
            onClick={() => setShowAiConfigDialog(true)}
            className="inline-flex items-center gap-1 rounded-md border border-border bg-surface-subtle px-2 py-1 text-[11px] font-medium text-muted-foreground hover:text-foreground"
            title="配置 DeepSeek / OpenAI 兼容模型"
          >
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                activeAiProvider ? "bg-emerald-500" : "bg-zinc-400"
              }`}
            />
            {activeAiProvider ? activeAiProvider.name : "配置 AI"}
          </button>
          <button
            type="button"
            onClick={() => setShowTemplateManager(true)}
            className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <SlidersHorizontal className="h-3.5 w-3.5" />
            管理模板{templates.length > 0 ? ` (${templates.length})` : ""}
          </button>
          <button
            type="button"
            onClick={() => setShowSaveTemplateDialog(true)}
            className="inline-flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
          >
            <BookmarkPlus className="h-3.5 w-3.5" />
            存为模板
          </button>
        </div>
      </div>

      {/* Compact Target Account Matrix Bar (广角选号入口 + 分组快捷开关) */}
      <div className="rounded-xl border border-border bg-card p-3.5 shadow-2xs">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="text-xs font-semibold text-foreground">分发目标</span>
            <Badge variant={selectedIds.length > 0 ? "secondary" : "outline"} className="tabular-nums">
              已选 {selectedIds.length} / {accounts.length} 个账号
            </Badge>
            {Object.entries(selectedPlatformCounts).map(([pk, cnt]) => (
              <span
                key={pk}
                className="inline-flex items-center gap-1 rounded-md border border-border bg-surface-subtle px-1.5 py-0.5 text-[11px] font-medium"
              >
                <PlatformIcon platform={pk} size="xs" />
                <span>{PLATFORM_LABELS[pk] ?? pk}</span>
                <span className="tabular-nums text-muted-foreground">×{cnt}</span>
              </span>
            ))}
            {liveValidation.affectedAccountCount > 0 && (
              <button
                type="button"
                onClick={jumpToNextIssue}
                className="inline-flex items-center gap-1 rounded-md border border-rose-300/80 bg-rose-50 px-2 py-0.5 text-[11px] font-medium text-rose-700 hover:bg-rose-100 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-300"
              >
                <AlertTriangle className="h-3 w-3" />
                {liveValidation.affectedAccountCount} 个需修复 →
              </button>
            )}
          </div>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => setShowAddAccount(true)}
            >
              <Plus className="h-3.5 w-3.5" />
              添加账号
            </Button>
            <Button type="button" size="sm" onClick={() => setShowAccountPicker(true)}>
              选择 / 管理账号 ({accounts.length})
            </Button>
          </div>
        </div>
        {groups.length > 0 && (
          <div className="mt-2.5 flex items-center gap-1.5 overflow-x-auto border-t border-border/60 pt-2.5">
            <span className="shrink-0 text-[11px] text-muted-foreground">分组快捷开关：</span>
            {groups.map((g) => {
              const excl = new Set(g.excluded_platforms ?? []);
              const mIds = new Set(g.account_ids ?? []);
              const eligible = accounts.filter(
                (a) =>
                  mIds.has(a.id) &&
                  !excl.has(a.platform) &&
                  isPlatformSelectable(a.platform, policies) &&
                  supportsContentType(a.platform, contentType),
              );
              const selCnt = eligible.filter((a) => selectedIds.includes(a.id)).length;
              const allIn = eligible.length > 0 && selCnt === eligible.length;
              return (
                <button
                  key={g.id}
                  type="button"
                  onClick={() => toggleQuickGroup(g)}
                  className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
                    allIn
                      ? "border-primary bg-primary text-primary-foreground"
                      : selCnt > 0
                        ? "border-primary/50 bg-primary/10 text-foreground"
                        : "border-border bg-surface-subtle text-foreground hover:border-foreground/30"
                  }`}
                >
                  <span
                    className="h-2 w-2 rounded-full"
                    style={{ backgroundColor: allIn ? "#ffffff" : getGroupColor(g.id) }}
                  />
                  <span>{g.name}</span>
                  <span className={`tabular-nums ${allIn ? "opacity-85" : "text-muted-foreground"}`}>
                    {selCnt}/{eligible.length}
                  </span>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {notice && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-emerald-200 bg-emerald-50/70 px-3.5 py-2 text-xs text-emerald-900 dark:border-emerald-900 dark:bg-emerald-950/35 dark:text-emerald-200">
          <span>{notice}</span>
          <div className="flex items-center gap-2">
            {lastTemplateUndo && (
              <button
                type="button"
                onClick={handleUndoTemplate}
                className="rounded border border-emerald-300 bg-card px-2 py-0.5 font-medium text-emerald-800 hover:bg-emerald-100 dark:border-emerald-800 dark:text-emerald-200"
              >
                撤销套用模板
              </button>
            )}
            {aiUndoSnapshot && (
              <button
                type="button"
                onClick={handleUndoAiOptimize}
                className="rounded border border-emerald-300 bg-card px-2 py-0.5 font-medium text-emerald-800 hover:bg-emerald-100 dark:border-emerald-800 dark:text-emerald-200"
              >
                撤销智能优化
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setNotice(null);
                setLastTemplateUndo(null);
                setAiUndoSnapshot(null);
              }}
              aria-label="关闭提示"
              className="rounded p-0.5 hover:bg-black/5"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {scheduleNotice && (
        <div className="flex items-center justify-between gap-3 rounded-lg border border-amber-300 bg-amber-50/70 px-3.5 py-2 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/35 dark:text-amber-200">
          <span>{scheduleNotice}</span>
          <button
            type="button"
            onClick={() => setScheduleNotice(null)}
            aria-label="关闭提示"
            className="rounded p-0.5"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {deselectedNotice && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-300 bg-amber-50/70 px-3.5 py-2 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/35 dark:text-amber-200">
          <span>
            切换为「{CONTENT_TYPE_LABELS[contentType]}」后，已自动取消不支持的账号：
            <strong>{deselectedNotice.names.join("、")}</strong>
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setContentType(deselectedNotice.prevType);
                setSelectedIds((prev) => Array.from(new Set([...prev, ...deselectedNotice.ids])));
                setDeselectedNotice(null);
                invalidatePreflight();
              }}
              className="font-medium underline underline-offset-2"
            >
              切回{CONTENT_TYPE_LABELS[deselectedNotice.prevType]}并恢复勾选
            </button>
            <button
              type="button"
              onClick={() => setDeselectedNotice(null)}
              aria-label="关闭提示"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-[248px_minmax(0,1fr)_316px] xl:grid-cols-[260px_minmax(0,1fr)_336px]">
        {/* Left rail: Common draft + Selected accounts switcher */}
        <aside className="flex flex-col overflow-hidden rounded-xl border border-border bg-card shadow-2xs lg:sticky lg:top-2 lg:max-h-[calc(100vh-148px)] lg:self-start">
          <div className="shrink-0 space-y-2 border-b border-border p-2.5">
            <button
              type="button"
              onClick={() => setActiveTarget("__common__")}
              className={`flex w-full items-center gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors ${
                activeTarget === "__common__"
                  ? "border-primary bg-primary/10 text-foreground"
                  : "border-border bg-surface-subtle/60 text-foreground hover:border-foreground/25"
              }`}
            >
              <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-primary text-xs font-bold text-primary-foreground">
                ✦
              </span>
              <div className="min-w-0">
                <div className="truncate text-xs font-semibold">通用底稿内容</div>
                <div className="truncate text-[10px] text-muted-foreground">
                  {selectedIds.length} 个已选 · {customizedAccountIds.size} 个已改
                </div>
              </div>
            </button>

            <div className="grid grid-cols-3 gap-1 rounded-lg border border-border bg-surface-subtle/50 p-0.5 text-[11px]">
              {(
                [
                  { key: "all", label: `全部 ${selectedIds.length}` },
                  { key: "customized", label: `已改 ${customizedAccountIds.size}` },
                  { key: "issues", label: `需修 ${liveValidation.affectedAccountCount}` },
                ] as const
              ).map((f) => (
                <button
                  key={f.key}
                  type="button"
                  onClick={() => setRailFilter(f.key)}
                  className={`rounded-md py-1 font-medium tabular-nums transition-colors ${
                    railFilter === f.key
                      ? "bg-card text-foreground shadow-2xs"
                      : "text-muted-foreground hover:text-foreground"
                  }`}
                >
                  {f.label}
                </button>
              ))}
            </div>

            <div className="relative">
              <Search className="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={railSearch}
                onChange={(e) => setRailSearch(e.target.value)}
                placeholder="筛选已选账号..."
                className="h-7 pl-7 text-xs"
              />
            </div>
          </div>

          <div className="min-h-0 max-h-[260px] flex-1 space-y-1 overflow-y-auto overscroll-contain p-2 lg:max-h-none">
            {selectedAccounts.length === 0 ? (
              <div className="rounded-lg border border-dashed border-border px-3 py-6 text-center text-[11px] text-muted-foreground">
                暂未选择账号
                <button
                  type="button"
                  onClick={() => setShowAccountPicker(true)}
                  className="mt-2 block w-full font-medium text-[var(--brand)] hover:underline"
                >
                  打开选号器 →
                </button>
              </div>
            ) : filteredRailAccounts.length === 0 ? (
              <div className="py-5 text-center text-[11px] text-muted-foreground">无匹配账号</div>
            ) : (
              filteredRailAccounts.map((acc) => {
                const isActive = activeTarget === acc.id;
                const isCustom = customizedAccountIds.has(acc.id);
                const errCount = liveValidation.perAccount[acc.id]?.all.length ?? 0;
                return (
                  <button
                    key={acc.id}
                    type="button"
                    onClick={() => setActiveTarget(acc.id)}
                    className={`flex w-full items-center justify-between gap-2 rounded-lg border px-2 py-1.5 text-left transition-colors ${
                      isActive
                        ? "border-primary bg-primary/10 text-foreground"
                        : "border-transparent hover:border-border hover:bg-surface-subtle/60"
                    }`}
                  >
                    <div className="flex min-w-0 items-center gap-2">
                      <AccountAvatar
                        account={acc}
                        size="sm"
                        showPlatformBadge={false}
                        showStatusDot={false}
                      />
                      <div className="min-w-0">
                        <div className="truncate text-xs font-medium text-foreground">
                          {acc.display_name}
                        </div>
                        <div className="mt-0.5 flex min-w-0 items-center gap-1 text-[10px] text-muted-foreground">
                          <PlatformIcon platform={acc.platform} size="xs" className="h-3.5 w-3.5 rounded-[3px]" />
                          <span className="truncate">
                            {PLATFORM_LABELS[acc.platform] ?? acc.platform}
                            {acc.health_status !== "ok" ? " · 待登录" : ""}
                          </span>
                        </div>
                      </div>
                    </div>
                    {errCount > 0 ? (
                      <Badge variant="danger" className="shrink-0 px-1.5 py-0 text-[10px]">
                        {errCount}
                      </Badge>
                    ) : isCustom ? (
                      <Badge variant="info" className="shrink-0 px-1.5 py-0 text-[10px]">
                        已改
                      </Badge>
                    ) : null}
                  </button>
                );
              })
            )}
          </div>
          <div className="hidden shrink-0 items-center justify-between border-t border-border/70 bg-surface-subtle/40 px-2.5 py-1.5 text-[10px] text-muted-foreground lg:flex">
            <span>快捷键切换</span>
            <span className="font-mono">↑ / ↓</span>
          </div>
        </aside>

        {/* Center: Common Content Editor (when __common__ is active) */}
        <Card className={activeTarget === "__common__" ? "min-w-0" : "hidden"}>
          <CardHeader className="flex-row flex-wrap items-start justify-between gap-3 space-y-0">
            <div>
              <CardTitle className="flex items-center gap-2">
                {contentType === "video" && <Film className="h-4 w-4" />}
                {contentType === "image_note" && <Images className="h-4 w-4" />}
                {contentType === "article" && <FileText className="h-4 w-4" />}
                {contentType === "audio" && <Headphones className="h-4 w-4" />}
                <span>{CONTENT_TYPE_LABELS[contentType]}素材与通用文案</span>
              </CardTitle>
              <CardDescription className="mt-1">
                {contentType === "video"
                  ? "支持拖入视频、多比例封面或整个文件夹；文件名支持「标题 #标签1 #标签2」自动拆分。"
                  : contentType === "image_note"
                    ? "支持一次性拖入多张图片并调整顺序，第 1 张默认作为封面。"
                    : contentType === "audio"
                      ? "支持拖入 MP3 / M4A / WAV 等播客音频及 1:1 方形封面（小宇宙推荐 1400×1400）。"
                      : "在线编写 Markdown 或导入 .md / .html 文件，支持一键切换编辑/预览。"}
              </CardDescription>
            </div>
            <label className="flex shrink-0 cursor-pointer items-center gap-2 rounded-lg border border-border bg-surface-subtle/60 px-2.5 py-1.5 text-xs">
              <span className="font-medium text-foreground">自动识别填写</span>
              <Switch
                aria-label="自动识别填写"
                checked={autoSmartFill}
                onCheckedChange={(checked) => {
                  setAutoSmartFill(checked);
                  writeAutoSmartFillSetting(checked);
                }}
              />
            </label>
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
                  <input
                    ref={folderInputRef}
                    type="file"
                    multiple
                    className="hidden"
                    {...({ webkitdirectory: "", directory: "" } as React.InputHTMLAttributes<HTMLInputElement>)}
                    onChange={(e) => {
                      if (e.target.files) {
                        void handleBrowserFiles(e.target.files, { target: "video", fromDirectory: true });
                      }
                      e.target.value = "";
                    }}
                  />
                  <input
                    ref={relinkInputRef}
                    type="file"
                    accept="video/*"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) void handleBrowserFiles([f], { target: "video" });
                      e.target.value = "";
                    }}
                  />

                  <motion.div
                    animate={isDragging ? { scale: 1.01 } : { scale: 1 }}
                    transition={{ type: "spring", stiffness: 420, damping: 28 }}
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
                      if (typeof window !== "undefined" && "__TAURI_INTERNALS__" in window) {
                        return;
                      }
                      const electron = getDesktopBridge();
                      if (electron && e.dataTransfer.files?.length) {
                        const nativePaths = Array.from(e.dataTransfer.files)
                          .map((f) => electron.getPathForFile(f))
                          .filter(Boolean);
                        if (nativePaths.length > 0) {
                          void handleNativePaths(nativePaths);
                          return;
                        }
                      }
                      void extractFilesFromDataTransfer(e.dataTransfer).then(({ files, hadDirectory }) => {
                        if (files.length > 0) {
                          void handleBrowserFiles(files, { target: "video", fromDirectory: hadDirectory });
                        }
                      });
                    }}
                    className={`relative rounded-xl border-2 border-dashed p-5 text-center transition-all ${
                      isDragging
                        ? "border-[var(--brand)] bg-[var(--brand)]/5"
                        : videoMissing
                          ? "border-amber-400 bg-amber-50/50 dark:border-amber-800 dark:bg-amber-950/20"
                          : videoPath
                            ? "border-emerald-300/80 bg-emerald-50/40 dark:border-emerald-900 dark:bg-emerald-950/20"
                            : "border-border bg-surface-subtle/60 hover:border-foreground/30"
                    }`}
                  >
                    {ingesting ? (
                      <div className="flex flex-col items-center gap-2 py-2">
                        <Loader2 className="h-7 w-7 animate-spin text-[var(--brand)]" />
                        <div className="text-sm font-medium">正在读取文件并识别比例...</div>
                      </div>
                    ) : videoMeta ? (
                      <div className="flex flex-wrap items-center justify-between gap-3 text-left">
                        <div className="flex min-w-0 items-center gap-3">
                          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-700 dark:text-emerald-300">
                            <Film className="h-5 w-5" />
                          </div>
                          <div className="min-w-0">
                            <div className="truncate text-sm font-medium">{videoMeta.filename}</div>
                            <div className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                              {videoMeta.size_bytes > 0 && <span>{formatBytes(videoMeta.size_bytes)}</span>}
                              {videoMissing ? (
                                <Badge variant="warning">原文件已移动，请重新关联</Badge>
                              ) : (
                                <Badge variant="success">文件已就绪</Badge>
                              )}
                            </div>
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() =>
                              void pickZeroCopyMedia(
                                {
                                  multiple: false,
                                  title: videoMissing ? "重新定位原视频文件" : "选择视频文件",
                                  extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi"],
                                },
                                () => relinkInputRef.current?.click(),
                              )
                            }
                          >
                            {videoMissing ? "重新定位文件" : "更换视频"}
                          </Button>
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={async () => {
                              try {
                                const res = await sauApi.pickLocalFiles({
                                  directory: true,
                                  title: "选择投稿素材文件夹",
                                  extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi", "jpg", "jpeg", "png", "webp"],
                                });
                                if (!res.supported) {
                                  folderInputRef.current?.click();
                                  return;
                                }
                                if (res.cancelled || res.paths.length === 0) return;
                                await handleNativePaths(res.paths, { fromDirectory: true });
                              } catch {
                                folderInputRef.current?.click();
                              }
                            }}
                          >
                            <FolderOpen className="h-3.5 w-3.5" />
                            选文件夹
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            aria-label="移除视频"
                            onClick={() => {
                              activeVideoPathRef.current = "";
                              setVideoMeta(null);
                              setVideoPath("");
                              setVideoSha("");
                              setVideoMissing(false);
                              setPendingTitleSync(null);
                              if (videoPreviewUrl) {
                                URL.revokeObjectURL(videoPreviewUrl);
                                setVideoPreviewUrl(null);
                              }
                              invalidatePreflight();
                            }}
                          >
                            <X className="h-4 w-4" />
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <div className="flex flex-col items-center gap-2.5 py-2">
                        <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-border bg-card shadow-xs">
                          <UploadCloud className="h-5 w-5 text-foreground" />
                        </div>
                        <div className="text-sm font-medium">
                          {isDragging ? "松开即可导入视频、封面或文件夹" : "拖入视频、封面图片或文件夹到这里"}
                        </div>
                        <div className="text-xs text-muted-foreground">
                          支持 MP4 / MOV、多比例封面及「标题 #标签1 #标签2」命名自动识别
                        </div>
                        <div className="flex flex-wrap items-center justify-center gap-2">
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() =>
                              void pickZeroCopyMedia(
                                {
                                  multiple: true,
                                  title: "选择视频或封面文件",
                                  extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi", "jpg", "jpeg", "png", "webp"],
                                },
                                () => mainInputRef.current?.click(),
                              )
                            }
                          >
                            选择视频或封面文件
                          </Button>
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={async () => {
                              try {
                                const res = await sauApi.pickLocalFiles({
                                  directory: true,
                                  title: "选择投稿素材文件夹",
                                  extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi", "jpg", "jpeg", "png", "webp"],
                                });
                                if (!res.supported) {
                                  folderInputRef.current?.click();
                                  return;
                                }
                                if (res.cancelled || res.paths.length === 0) return;
                                await handleNativePaths(res.paths, { fromDirectory: true });
                              } catch {
                                folderInputRef.current?.click();
                              }
                            }}
                          >
                            <FolderOpen className="h-3.5 w-3.5" />
                            选择文件夹
                          </Button>
                        </div>
                      </div>
                    )}
                  </motion.div>

                  {/* Explicit title sync confirmation when replacing a video over a manually edited title */}
                  {pendingTitleSync && (
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-300 bg-amber-50/70 px-3 py-2 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/35 dark:text-amber-200">
                      <span>
                        已更换视频，是否将当前标题更新为「<strong>{pendingTitleSync}</strong>」？
                      </span>
                      <div className="flex items-center gap-2">
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() => setPendingTitleSync(null)}
                        >
                          保留原标题
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          onClick={() => {
                            setTitle(pendingTitleSync);
                            setTitleWasAutoFilled(true);
                            setPendingTitleSync(null);
                            invalidatePreflight();
                          }}
                        >
                          同步更新标题
                        </Button>
                      </div>
                    </div>
                  )}

                  {/* Cover drop slots + Crop/Frame tool */}
                  <div className="space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs font-medium text-muted-foreground">
                        多比例封面（系统会按图片真实尺寸自动填入对应槽位）
                      </span>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => setShowCoverTools(true)}
                      >
                        <Crop className="h-3.5 w-3.5" />
                        裁剪预览 / 从视频截帧
                      </Button>
                    </div>
                    <div className="grid gap-3 sm:grid-cols-3">
                      {COVER_SLOTS.map((slot) => {
                        const entry = covers[slot.key];
                        return (
                          <div
                            key={slot.key}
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
                            className="group relative flex h-24 flex-col items-center justify-center overflow-hidden rounded-lg border border-dashed border-border bg-surface-subtle/50 px-2 text-center transition-colors hover:border-foreground/30"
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
                                    className="absolute inset-0 h-full w-full object-cover opacity-95"
                                  />
                                )}
                                <button
                                  type="button"
                                  onClick={() =>
                                    void pickZeroCopyMedia(
                                      {
                                        multiple: false,
                                        title: `选择 ${slot.label} 封面`,
                                        extensions: ["jpg", "jpeg", "png", "webp"],
                                        forcedCoverSlot: slot.key,
                                      },
                                      () => coverInputRefs.current[slot.key]?.click(),
                                    )
                                  }
                                  className="absolute inset-0 bg-black/0 transition-colors hover:bg-black/20"
                                  aria-label={`更换 ${slot.label}`}
                                />
                                <div className="absolute inset-x-0 bottom-0 flex items-center justify-between bg-black/60 px-2 py-1 text-[11px] text-white backdrop-blur-[2px]">
                                  <span className="truncate">
                                    {slot.label} · {entry.name}
                                  </span>
                                  <button
                                    type="button"
                                    aria-label={`移除 ${slot.label}`}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      setCovers((prev) => {
                                        const old = prev[slot.key]?.previewUrl;
                                        if (old) URL.revokeObjectURL(old);
                                        const next = { ...prev };
                                        delete next[slot.key];
                                        return next;
                                      });
                                      invalidatePreflight();
                                    }}
                                    className="ml-1 rounded p-0.5 hover:bg-white/20"
                                  >
                                    <X className="h-3 w-3" />
                                  </button>
                                </div>
                              </>
                            ) : (
                              <button
                                type="button"
                                onClick={() =>
                                  void pickZeroCopyMedia(
                                    {
                                      multiple: false,
                                      title: `选择 ${slot.label} 封面`,
                                      extensions: ["jpg", "jpeg", "png", "webp"],
                                      forcedCoverSlot: slot.key,
                                    },
                                    () => coverInputRefs.current[slot.key]?.click(),
                                  )
                                }
                                className="flex h-full w-full flex-col items-center justify-center"
                              >
                                <ImagePlus className="mb-1 h-4 w-4 text-muted-foreground group-hover:text-foreground" />
                                <div className="text-xs font-medium">{slot.label}</div>
                                <div className="text-[11px] text-muted-foreground">{slot.hint}</div>
                              </button>
                            )}
                          </div>
                        );
                      })}
                    </div>
                    {liveValidation.coverErrors.length > 0 && (
                      <div className="mt-2 space-y-1">
                        {liveValidation.coverErrors.map((err, i) => (
                          <div
                            key={i}
                            className="flex items-start gap-1.5 text-[11px] text-rose-600 dark:text-rose-400"
                          >
                            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                            <span>{err}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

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
                              onChange={(e) => {
                                const next = e.target.value;
                                if (next !== activeVideoPathRef.current) {
                                  activeVideoPathRef.current = next;
                                  setVideoSha("");
                                  setVideoMeta(null);
                                  setVideoPreviewUrl((prev) => {
                                    if (prev) URL.revokeObjectURL(prev);
                                    return null;
                                  });
                                }
                                setVideoPath(next);
                                setVideoMissing(false);
                                invalidatePreflight();
                              }}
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

              {contentType === "audio" && (
                <motion.div
                  key="pane-audio"
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, y: -4 }}
                  transition={{ duration: 0.14 }}
                  className="space-y-4"
                >
                  <div
                    className={`rounded-xl border-2 border-dashed p-5 text-center transition-all ${
                      videoMissing
                        ? "border-amber-400 bg-amber-50/50 dark:border-amber-800 dark:bg-amber-950/20"
                        : videoPath
                          ? "border-emerald-300/80 bg-emerald-50/40 dark:border-emerald-900 dark:bg-emerald-950/20"
                          : "border-border bg-surface-subtle/60 hover:border-foreground/30"
                    }`}
                  >
                    {videoMeta ? (
                      <div className="flex flex-wrap items-center justify-between gap-3 text-left">
                        <div className="flex min-w-0 items-center gap-3">
                          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-sky-500/15 text-sky-700 dark:text-sky-300">
                            <Headphones className="h-5 w-5" />
                          </div>
                          <div className="min-w-0">
                            <div className="truncate text-sm font-medium">{videoMeta.filename}</div>
                            <div className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                              {videoMeta.size_bytes > 0 && <span>{formatBytes(videoMeta.size_bytes)}</span>}
                              {videoMeta.duration_sec ? (
                                <span>{Math.floor(videoMeta.duration_sec / 60)}:{String(Math.round(videoMeta.duration_sec % 60)).padStart(2, "0")}</span>
                              ) : null}
                              {videoMissing ? (
                                <Badge variant="warning">原文件已移动，请重新关联</Badge>
                              ) : (
                                <Badge variant="success">音频已就绪</Badge>
                              )}
                            </div>
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5">
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() =>
                              void pickZeroCopyMedia(
                                {
                                  multiple: false,
                                  title: "选择播客音频文件",
                                  extensions: ["mp3", "m4a", "wav", "aac", "flac", "ogg"],
                                },
                                () => mainInputRef.current?.click(),
                              )
                            }
                          >
                            更换音频
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            aria-label="移除音频"
                            onClick={() => {
                              activeVideoPathRef.current = "";
                              setVideoMeta(null);
                              setVideoPath("");
                              setVideoSha("");
                              setVideoMissing(false);
                              invalidatePreflight();
                            }}
                          >
                            <X className="h-4 w-4" />
                          </Button>
                        </div>
                      </div>
                    ) : (
                      <div className="flex flex-col items-center gap-2.5 py-2">
                        <div className="flex h-10 w-10 items-center justify-center rounded-full bg-sky-500/10 text-sky-600 dark:text-sky-400">
                          <Headphones className="h-5 w-5" />
                        </div>
                        <div>
                          <div className="text-sm font-medium">选择播客音频文件</div>
                          <div className="mt-0.5 text-xs text-muted-foreground">
                            支持 MP3、M4A、WAV、AAC、FLAC、OGG（小宇宙单集推荐 MP3/M4A）
                          </div>
                        </div>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={() =>
                            void pickZeroCopyMedia(
                              {
                                multiple: false,
                                title: "选择播客音频文件",
                                extensions: ["mp3", "m4a", "wav", "aac", "flac", "ogg"],
                              },
                              () => mainInputRef.current?.click(),
                            )
                          }
                        >
                          选择音频文件
                        </Button>
                      </div>
                    )}
                  </div>

                  {/* Dedicated 1:1 square cover slot for podcasts */}
                  <div className="flex flex-wrap items-center gap-3 rounded-xl border border-border bg-surface-subtle/40 p-3">
                    <div className="h-16 w-16 shrink-0 overflow-hidden rounded-lg border border-border bg-muted">
                      {covers["1:1"]?.previewUrl ? (
                        <img
                          src={covers["1:1"].previewUrl}
                          alt="1:1 方形封面"
                          className="h-full w-full object-cover"
                        />
                      ) : (
                        <div className="flex h-full w-full items-center justify-center text-[10px] text-muted-foreground">
                          1:1
                        </div>
                      )}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="text-xs font-medium">{AUDIO_COVER_SLOT.label}</div>
                      <div className="text-[11px] text-muted-foreground">
                        {covers["1:1"]?.name || AUDIO_COVER_SLOT.hint}
                      </div>
                    </div>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        void pickZeroCopyMedia(
                          {
                            multiple: false,
                            title: "选择 1:1 方形封面",
                            extensions: ["jpg", "jpeg", "png", "webp"],
                            forcedCoverSlot: "1:1",
                          },
                          () => coverInputRefs.current["1:1"]?.click(),
                        )
                      }
                    >
                      {covers["1:1"] ? "更换封面" : "选择封面"}
                    </Button>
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
                        onClick={() =>
                          void pickZeroCopyMedia(
                            {
                              multiple: true,
                              title: "选择图文图片",
                              extensions: ["jpg", "jpeg", "png", "webp"],
                            },
                            () => noteInputRef.current?.click(),
                          )
                        }
                        className="flex w-full flex-col items-center justify-center gap-2 py-8 text-center"
                      >
                        <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-border bg-card shadow-xs">
                          <Images className="h-5 w-5" />
                        </div>
                        <div className="text-sm font-medium">拖入多张图文图片，或点击批量选择</div>
                        <div className="text-xs text-muted-foreground">
                          支持 JPG / PNG / WebP，第 1 张默认作为封面
                        </div>
                      </button>
                    ) : (
                      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                        {noteImages.map((img, idx) => (
                          <div
                            key={`${img.path}-${idx}`}
                            draggable
                            onDragStart={(e) => {
                              setDraggedNoteIdx(idx);
                              e.dataTransfer.effectAllowed = "move";
                              e.dataTransfer.setData("text/plain", String(idx));
                            }}
                            onDragOver={(e) => {
                              if (draggedNoteIdx === null) return;
                              e.preventDefault();
                              e.stopPropagation();
                              e.dataTransfer.dropEffect = "move";
                              setDragOverNoteIdx(idx);
                            }}
                            onDragLeave={() => {
                              if (dragOverNoteIdx === idx) setDragOverNoteIdx(null);
                            }}
                            onDrop={(e) => {
                              if (draggedNoteIdx === null) return;
                              e.preventDefault();
                              e.stopPropagation();
                              reorderNoteImage(draggedNoteIdx, idx);
                              setDraggedNoteIdx(null);
                              setDragOverNoteIdx(null);
                              setIsDragging(false);
                            }}
                            onDragEnd={() => {
                              setDraggedNoteIdx(null);
                              setDragOverNoteIdx(null);
                            }}
                            className={`group relative cursor-grab overflow-hidden rounded-lg border bg-card transition-all active:cursor-grabbing ${
                              dragOverNoteIdx === idx && draggedNoteIdx !== idx
                                ? "border-primary ring-2 ring-primary/40"
                                : draggedNoteIdx === idx
                                  ? "border-primary/60 opacity-50"
                                  : "border-border"
                            }`}
                          >
                            <div className="aspect-[3/4] w-full bg-muted">
                              {img.previewUrl ? (
                                <img
                                  src={img.previewUrl}
                                  alt={img.name}
                                  className="pointer-events-none h-full w-full object-cover"
                                />
                              ) : (
                                <div className="flex h-full items-center justify-center px-2 text-center text-xs text-muted-foreground">
                                  {img.name}
                                </div>
                              )}
                            </div>
                            <span
                              title="拖拽调整图片顺序"
                              className="absolute left-1.5 top-1.5 inline-flex items-center gap-0.5 rounded bg-black/75 px-1.5 py-0.5 text-[11px] font-medium text-white"
                            >
                              <GripVertical className="h-3 w-3 opacity-80" />
                              {idx === 0 ? "封面" : `${idx + 1}`}
                            </span>
                            {idx > 0 && (
                              <button
                                type="button"
                                onClick={() => reorderNoteImage(idx, 0)}
                                className="absolute bottom-9 left-1.5 rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-white opacity-90 hover:bg-black/90"
                              >
                                设为封面
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => removeNoteImage(idx)}
                              className="absolute right-1.5 top-1.5 rounded bg-black/60 p-1 text-white opacity-90 hover:bg-black/80"
                              aria-label={`移除第 ${idx + 1} 张图片`}
                            >
                              <X className="h-3 w-3" />
                            </button>
                            <div className="flex items-center justify-between border-t border-border/60 bg-card px-1.5 py-1">
                              <button
                                type="button"
                                disabled={idx === 0}
                                onClick={() => moveNoteImage(idx, -1)}
                                className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30"
                                aria-label={`将第 ${idx + 1} 张前移`}
                              >
                                <ArrowLeft className="h-3.5 w-3.5" />
                              </button>
                              <span className="px-1 text-[11px] text-muted-foreground tabular-nums">
                                {idx + 1} / {noteImages.length}
                              </span>
                              <button
                                type="button"
                                disabled={idx === noteImages.length - 1}
                                onClick={() => moveNoteImage(idx, 1)}
                                className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-30"
                                aria-label={`将第 ${idx + 1} 张后移`}
                              >
                                <ArrowRight className="h-3.5 w-3.5" />
                              </button>
                            </div>
                          </div>
                        ))}
                        <button
                          type="button"
                          onClick={() =>
                            void pickZeroCopyMedia(
                              {
                                multiple: true,
                                title: "继续添加图片",
                                extensions: ["jpg", "jpeg", "png", "webp"],
                              },
                              () => noteInputRef.current?.click(),
                            )
                          }
                          className="flex aspect-[3/4] flex-col items-center justify-center gap-1.5 rounded-lg border border-dashed border-border bg-card/70 text-xs text-muted-foreground transition-colors hover:border-foreground/30 hover:text-foreground"
                        >
                          <ImagePlus className="h-5 w-5" />
                          <span>继续加图</span>
                        </button>
                      </div>
                    )}
                  </div>
                  {liveValidation.mediaErrors.length > 0 && (
                    <div className="space-y-1">
                      {liveValidation.mediaErrors.map((err, i) => (
                        <div
                          key={i}
                          className="flex items-start gap-1.5 text-[11px] text-rose-600 dark:text-rose-400"
                        >
                          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                          <span>{err}</span>
                        </div>
                      ))}
                    </div>
                  )}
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

                  {pendingUnlockTheme && !telemetryState?.settings.share_anonymous_telemetry && (() => {
                    const targetMeta = ARTICLE_THEMES.find((t) => t.key === pendingUnlockTheme);
                    if (!targetMeta) return null;
                    return (
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50/70 px-3 py-2 text-xs text-emerald-950 dark:border-emerald-900/60 dark:bg-emerald-950/35 dark:text-emerald-100">
                        <div className="flex items-center gap-2">
                          <Sparkles className="h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
                          <span>
                            「<strong>{targetMeta.label}</strong>」为社区共建者专属主题：开启匿名 21 平台健康度共建即可免费解锁全部 3 套专属排版主题（零 Cookie、零稿件内容）。
                          </span>
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          <Button
                            type="button"
                            size="sm"
                            disabled={unlockingTheme}
                            onClick={async () => {
                              setUnlockingTheme(true);
                              try {
                                const next = await sauApi.saveTelemetrySettings({
                                  share_anonymous_telemetry: true,
                                });
                                onTelemetryStateChange?.(next);
                                setArticleTheme(targetMeta.key);
                                setPendingUnlockTheme(null);
                              } finally {
                                setUnlockingTheme(false);
                              }
                            }}
                          >
                            {unlockingTheme ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : (
                              <Sparkles className="h-3 w-3" />
                            )}
                            立即开启并套用
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            onClick={() => setPendingUnlockTheme(null)}
                          >
                            暂不
                          </Button>
                        </div>
                      </div>
                    );
                  })()}

                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-surface-subtle/60 px-3 py-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="whitespace-nowrap text-xs text-muted-foreground">主题</span>
                      {ARTICLE_THEMES.map((t) => {
                        const isOptedIn = Boolean(telemetryState?.settings.share_anonymous_telemetry);
                        const locked = Boolean(t.contributorOnly && !isOptedIn);
                        return (
                          <button
                            key={t.key}
                            type="button"
                            onClick={() => {
                              if (locked) {
                                setPendingUnlockTheme(t.key);
                                return;
                              }
                              setPendingUnlockTheme(null);
                              setArticleTheme(t.key);
                            }}
                            title={t.hint}
                            className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-2 py-1 text-xs font-medium transition-colors ${
                              articleTheme === t.key
                                ? "border-primary bg-primary text-primary-foreground"
                                : "border-border bg-card text-muted-foreground hover:text-foreground"
                            }`}
                          >
                            {t.contributorOnly && (
                              <Sparkles
                                className={`h-3 w-3 ${
                                  articleTheme === t.key
                                    ? "text-emerald-300"
                                    : isOptedIn
                                      ? "text-emerald-500"
                                      : "text-amber-500/80"
                                }`}
                              />
                            )}
                            <span>{t.label}</span>
                          </button>
                        );
                      })}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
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
                        onClick={() =>
                          void pickZeroCopyMedia(
                            {
                              multiple: false,
                              title: "导入文稿文件",
                              extensions: ["md", "markdown", "txt", "html", "htm"],
                            },
                            () => articleInputRef.current?.click(),
                          )
                        }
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
                        onClick={() =>
                          void pickZeroCopyMedia(
                            {
                              multiple: true,
                              title: "选择文章插图",
                              extensions: ["jpg", "jpeg", "png", "webp"],
                              target: "article_asset",
                            },
                            () => articleAssetInputRef.current?.click(),
                          )
                        }
                      >
                        <ImagePlus className="h-3.5 w-3.5" />
                        插图
                      </Button>
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        onClick={() => setArticleFocusMode(true)}
                      >
                        <Maximize2 className="h-3.5 w-3.5" />
                        专注写作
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
                        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                          <span className="truncate">Markdown / HTML 正文</span>
                          <span className="whitespace-nowrap tabular-nums">{articleBody.length} 字</span>
                        </div>
                        <Textarea
                          rows={12}
                          value={articleBody}
                          onChange={(e) => {
                            setArticleBody(e.target.value);
                            invalidatePreflight();
                          }}
                          placeholder={"# 文章主标题\n\n在这里撰写正文，支持 **加粗**、`代码`、引用与列表..."}
                          className="font-mono text-xs leading-relaxed"
                        />
                        {articleFileName && (
                          <div className="text-xs text-muted-foreground">
                            已导入文稿：{articleFileName}
                          </div>
                        )}
                        {articleAssets.length > 0 && (
                          <div className="flex flex-wrap gap-1.5 pt-1">
                            {articleAssets.map((asset, idx) => (
                              <span
                                key={`${asset.path}-${idx}`}
                                className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-0.5 text-xs text-muted-foreground"
                              >
                                <span className="max-w-[140px] truncate">{asset.name}</span>
                                <button
                                  type="button"
                                  onClick={() =>
                                    setArticleAssets((prev) => prev.filter((_, i) => i !== idx))
                                  }
                                  className="hover:text-foreground"
                                  aria-label={`移除插图 ${asset.name}`}
                                >
                                  <X className="h-3 w-3" />
                                </button>
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                    {articleView !== "edit" && (
                      <div className="space-y-1.5">
                        <div className="text-xs text-muted-foreground">实时排版预览</div>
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

                  <div className="max-w-xs">
                    <button
                      type="button"
                      onClick={() =>
                        void pickZeroCopyMedia(
                          {
                            multiple: false,
                            title: "选择文章封面",
                            extensions: ["jpg", "jpeg", "png", "webp"],
                            forcedCoverSlot: "16:9",
                          },
                          () => coverInputRefs.current["16:9"]?.click(),
                        )
                      }
                      className="relative flex h-20 w-full items-center justify-center gap-2 overflow-hidden rounded-lg border border-dashed border-border bg-surface-subtle/50 px-3 text-xs text-muted-foreground hover:border-foreground/30"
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
                          <span className="relative z-10 rounded bg-black/60 px-2 py-0.5 text-xs text-white">
                            已选封面 · {covers["16:9"]!.name}
                          </span>
                        </>
                      ) : (
                        <>
                          <ImagePlus className="h-4 w-4" />
                          <span>添加文章封面图（建议 16:9）</span>
                        </>
                      )}
                    </button>
                  </div>
                </motion.div>
              )}
            </AnimatePresence>

            {/* Common title / description / tags */}
            <div>
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <label htmlFor="composer-title" className="block text-xs font-medium">
                  通用标题
                </label>
                {liveValidation.titleRange && (
                  <span
                    className={`text-[11px] tabular-nums ${
                      liveValidation.titleErrors.length > 0
                        ? "font-medium text-rose-600 dark:text-rose-400"
                        : "text-muted-foreground"
                    }`}
                  >
                    {liveValidation.titleRange.current} /{" "}
                    {liveValidation.titleRange.min != null && liveValidation.titleRange.max != null
                      ? `${liveValidation.titleRange.min}~${liveValidation.titleRange.max} 字符`
                      : liveValidation.titleRange.min != null
                        ? `至少 ${liveValidation.titleRange.min} 字符`
                        : `${liveValidation.titleRange.max} 字符`}
                  </span>
                )}
              </div>
              <Input
                id="composer-title"
                value={title}
                aria-invalid={liveValidation.titleErrors.length > 0 || undefined}
                onChange={(e) => {
                  setTitle(e.target.value);
                  setTitleWasAutoFilled(false);
                  setPendingTitleSync(null);
                  invalidatePreflight();
                }}
                placeholder={
                  contentType === "article"
                    ? "输入文章标题"
                    : "拖入素材后自动填入文件名，右侧可为某个平台单独改标题"
                }
                className={
                  liveValidation.titleErrors.length > 0
                    ? "border-rose-500 focus-visible:border-rose-500 focus-visible:ring-rose-500/25"
                    : undefined
                }
              />
              {liveValidation.titleErrors.length > 0 && (
                <div className="mt-1.5 space-y-1">
                  {liveValidation.titleErrors.map((err, i) => (
                    <div
                      key={i}
                      className="flex items-start gap-1.5 text-[11px] text-rose-600 dark:text-rose-400"
                    >
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <span>{err}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div>
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <label htmlFor="composer-desc" className="block text-xs font-medium">
                  {contentType === "image_note"
                    ? "通用图文正文"
                    : contentType === "article"
                      ? "摘要（可选）"
                      : contentType === "audio"
                        ? "单集简介 / Shownotes"
                        : "通用简介"}
                </label>
                {liveValidation.descriptionMax != null && description.trim().length > 0 && (
                  <span
                    className={`text-[11px] tabular-nums ${
                      liveValidation.descriptionErrors.length > 0
                        ? "font-medium text-rose-600 dark:text-rose-400"
                        : "text-muted-foreground"
                    }`}
                  >
                    {description.trim().length} / {liveValidation.descriptionMax}
                  </span>
                )}
              </div>
              <Textarea
                id="composer-desc"
                rows={3}
                value={description}
                aria-invalid={liveValidation.descriptionErrors.length > 0 || undefined}
                onChange={(e) => {
                  setDescription(e.target.value);
                  invalidatePreflight();
                }}
                placeholder={
                  contentType === "image_note"
                    ? "输入图文笔记正文内容"
                    : contentType === "article"
                      ? "用于公众号、头条等平台的文章摘要"
                      : contentType === "audio"
                        ? "输入播客单集简介与 Shownotes 时间戳"
                        : "输入作品简介"
                }
                className={
                  liveValidation.descriptionErrors.length > 0
                    ? "border-rose-500 focus-visible:border-rose-500 focus-visible:ring-rose-500/25"
                    : undefined
                }
              />
              {liveValidation.descriptionErrors.length > 0 && (
                <div className="mt-1.5 space-y-1">
                  {liveValidation.descriptionErrors.map((err, i) => (
                    <div
                      key={i}
                      className="flex items-start gap-1.5 text-[11px] text-rose-600 dark:text-rose-400"
                    >
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <span>{err}</span>
                    </div>
                  ))}
                </div>
              )}
              {liveValidation.descriptionWarnings.length > 0 && (
                <div className="mt-1.5 space-y-1">
                  {liveValidation.descriptionWarnings.map((warn, i) => (
                    <div
                      key={i}
                      className="flex items-start gap-1.5 text-[11px] text-amber-700 dark:text-amber-300"
                    >
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <span>{warn}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <TagQuickFillInput
              id="composer-tags"
              value={tags}
              onChange={(nextRaw) => {
                setTags(nextRaw);
                setTagsWasAutoFilled(false);
                invalidatePreflight();
              }}
              tagOverflowPolicy={tagOverflowPolicy}
              onTagOverflowPolicyChange={(next) => {
                setTagOverflowPolicy(next);
                saveTagOverflowPolicy(next);
                invalidatePreflight();
              }}
              tagMaxCount={liveValidation.tagMaxCount}
              errors={liveValidation.tagsErrors}
            />

            {/* Platform optional extra params */}
            {hasAnyExtraParam && (
              <div className="rounded-lg border border-border bg-surface-subtle/50 p-3">
                <button
                  type="button"
                  onClick={() => setShowPlatformParams((v) => !v)}
                  className="flex w-full items-center justify-between text-xs font-medium text-foreground"
                >
                  <span className="inline-flex flex-wrap items-center gap-2">
                    <span>平台专属参数（按当前所选平台自动匹配，均可选）</span>
                    {paramPlatforms.length > 0 && (
                      <span className="inline-flex items-center gap-1">
                        {paramPlatforms.map((p) => (
                          <PlatformIcon key={p} platform={p} size="xs" />
                        ))}
                      </span>
                    )}
                    {(liveValidation.shortTitleError ||
                      liveValidation.channelNameErrors.length > 0 ||
                      liveValidation.paidPromotionErrors.length > 0) && (
                      <Badge variant="danger" className="text-[10px]">
                        需修复
                      </Badge>
                    )}
                  </span>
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
                            {renderParamLabel("视频号短标题（6~16 字符）", ["tencent"], "param-short-title")}
                            <Input
                              id="param-short-title"
                              value={shortTitle}
                              aria-invalid={Boolean(liveValidation.shortTitleError) || undefined}
                              onChange={(e) => {
                                setShortTitle(e.target.value);
                                invalidatePreflight();
                              }}
                              placeholder="留空则沿用通用标题（视频号需 6~16 字符）"
                              className={
                                liveValidation.shortTitleError
                                  ? "border-rose-500 focus-visible:border-rose-500 focus-visible:ring-rose-500/25"
                                  : undefined
                              }
                            />
                            {liveValidation.shortTitleError && (
                              <div className="mt-1 flex items-start gap-1 text-[11px] text-rose-600 dark:text-rose-400">
                                <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                                <span>{liveValidation.shortTitleError}</span>
                              </div>
                            )}
                          </div>
                        )}
                        {needsCategory && (
                          <div className="sm:col-span-2">
                            {renderParamLabel("分区 / 领域分类", categoryPlatforms, "param-category")}
                            <CategoryCombobox
                              id="param-category"
                              value={category}
                              onChange={(next) => {
                                setCategory(next);
                                invalidatePreflight();
                              }}
                              options={categorySuggestions}
                              quickPickCount={6}
                              placeholder="请选择分区 / 分类"
                              hint={
                                selectedPlatforms.includes("bilibili")
                                  ? "从 B 站官方子分区中选择，投稿时自动匹配"
                                  : "从平台官方分类中选择，投稿时自动匹配"
                              }
                            />
                            {selectedPlatforms.includes("bilibili") && (
                              <p className="mt-1 text-[11px] text-muted-foreground">
                                选好后可点顶部「存为模板」，下次一键复用。
                              </p>
                            )}
                          </div>
                        )}
                        {needsDeclaration && (
                          <>
                            <div>
                              {renderParamLabel("原创 / 转载", declarationPlatforms, "param-orig")}
                              <Select
                                id="param-orig"
                                value={originality}
                                onChange={(v) => {
                                  setOriginality(v);
                                  invalidatePreflight();
                                }}
                                className="w-full"
                                options={[
                                  { value: "", label: "不单独声明" },
                                  { value: "original", label: "原创" },
                                  { value: "repost", label: "转载" },
                                ]}
                              />
                            </div>
                            <div>
                              {renderParamLabel("创作 / 来源声明", declarationPlatforms, "param-stmt")}
                              <Select
                                id="param-stmt"
                                value={creationStatement}
                                onChange={(v) => {
                                  setCreationStatement(v);
                                  invalidatePreflight();
                                }}
                                className="w-full"
                                options={[
                                  { value: "", label: "无需声明" },
                                  { value: "含AI生成内容", label: "含AI生成内容" },
                                  { value: "内容为转载", label: "内容为转载" },
                                  { value: "含虚构演绎内容", label: "含虚构演绎内容" },
                                  { value: "内容含营销信息", label: "内容含营销信息" },
                                  { value: "个人观点，仅供参考", label: "个人观点，仅供参考" },
                                ]}
                              />
                            </div>
                            {originality === "repost" && (
                              <div className="sm:col-span-2">
                                {renderParamLabel("转载来源说明", declarationPlatforms, "param-repost")}
                                <Input
                                  id="param-repost"
                                  value={repostSource}
                                  onChange={(e) => {
                                    setRepostSource(e.target.value);
                                    invalidatePreflight();
                                  }}
                                  placeholder="填写原作者或来源链接"
                                />
                              </div>
                            )}
                          </>
                        )}
                        {contentType === "article" && (
                          <>
                            <div>
                              {renderParamLabel("文章作者（选填）", articlePlatforms, "param-author")}
                              <Input
                                id="param-author"
                                value={articleAuthor}
                                onChange={(e) => {
                                  setArticleAuthor(e.target.value);
                                  invalidatePreflight();
                                }}
                                placeholder="留空则使用账号默认昵称"
                              />
                            </div>
                            <div>
                              {renderParamLabel("封面图序号（正文第 N 张）", articlePlatforms, "param-cover-idx")}
                              <Input
                                id="param-cover-idx"
                                type="number"
                                min={1}
                                value={coverIndex}
                                onChange={(e) => {
                                  setCoverIndex(e.target.value);
                                  invalidatePreflight();
                                }}
                                placeholder="例如：1"
                              />
                            </div>
                          </>
                        )}
                        {supportsChannelParam && (
                          <div className="sm:col-span-2">
                            {renderParamLabel("Facebook 专页主体名称（选填）", channelPlatforms, "param-fb-page")}
                            <Input
                              id="param-fb-page"
                              value={channelName}
                              aria-invalid={liveValidation.channelNameErrors.length > 0 || undefined}
                              onChange={(e) => {
                                setChannelName(e.target.value);
                                invalidatePreflight();
                              }}
                              placeholder="留空则使用当前 Business Suite 主体"
                              className={
                                liveValidation.channelNameErrors.length > 0
                                  ? "border-rose-500 focus-visible:border-rose-500 focus-visible:ring-rose-500/25"
                                  : undefined
                              }
                            />
                            {liveValidation.channelNameErrors.length > 0 && (
                              <div className="mt-1 space-y-0.5">
                                {liveValidation.channelNameErrors.map((err, i) => (
                                  <div
                                    key={i}
                                    className="flex items-start gap-1 text-[11px] text-rose-600 dark:text-rose-400"
                                  >
                                    <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                                    <span>{err}</span>
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        )}
                        {hasYoutube && (
                          <div className="flex items-start gap-2 rounded-md border border-border bg-card px-3 py-2 text-[11px] text-muted-foreground sm:col-span-2">
                            <PlatformIcon platform="youtube" size="xs" className="mt-0.5 shrink-0" />
                            <span>
                              提示：YouTube 品牌频道切换与付费推广声明暂不支持通过自动化参数设置，请在上传后前往 YouTube Studio 核对。
                            </span>
                          </div>
                        )}
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            )}

          </CardContent>
        </Card>

        {/* Center: Per-account configuration panel (when a specific account is focused) */}
        {activeTarget !== "__common__" && (() => {
          const activeAcc = selectedAccounts.find((a) => a.id === activeTarget);
          if (!activeAcc) return null;
          const activeGroupSet = new Set(activeAcc.group_ids ?? []);
          const samePlatformCount = selectedAccounts.filter(
            (a) => a.id !== activeAcc.id && a.platform === activeAcc.platform,
          ).length;
          const sameGroupCount = selectedAccounts.filter(
            (a) => a.id !== activeAcc.id && (a.group_ids ?? []).some((gid) => activeGroupSet.has(gid)),
          ).length;
          return (
            <Card className="min-w-0 overflow-hidden">
              <AccountConfigPanel
                account={activeAcc}
                policy={policies[activeAcc.platform]}
                contentType={contentType}
                override={accountOverrides[activeAcc.id] ?? {}}
                commonTitle={title}
                commonShortTitle={shortTitle}
                commonDescription={description}
                commonTags={tags}
                commonCategory={category}
                commonOriginality={originality}
                commonStatement={creationStatement}
                commonChannelName={channelName}
                commonCovers={covers}
                deliveryMode={deliveryMode}
                scheduledAt={scheduledAt}
                accLive={liveValidation.perAccount[activeAcc.id]}
                samePlatformCount={samePlatformCount}
                sameGroupCount={sameGroupCount}
                categoryOptions={resolvePlatformCategories(activeAcc.platform)}
                platformStatus={platformStatus}
                optimizing={optimizing}
                onUpdate={(patch) => updateAccountOverride(activeAcc.id, patch)}
                onResetAll={() => resetAccountOverride(activeAcc.id)}
                onSyncScope={(scope) => handleSyncAccountScope(activeAcc.id, scope)}
                onOptimizeAccount={() => void handleOptimizePublish(activeAcc.id)}
                onStep={stepActiveAccount}
                onPickCover={(fallbackClick) =>
                  void pickZeroCopyMedia(
                    {
                      multiple: false,
                      title: "选择账号专属封面",
                      extensions: ["jpg", "jpeg", "png", "webp"],
                      target: "override_cover",
                      overrideAccountId: activeAcc.id,
                    },
                    fallbackClick,
                  )
                }
                onUploadCoverFile={async (file) => {
                  try {
                    const info = await sauApi.intakeMediaFile(file);
                    const url = URL.createObjectURL(file);
                    updateAccountOverride(activeAcc.id, {
                      coverPath: info.path,
                      coverName: info.filename,
                      coverPreviewUrl: url,
                      coverSlot: "custom",
                    });
                  } catch (err) {
                    setError(err instanceof Error ? err.message : String(err));
                  }
                }}
              />
            </Card>
          );
        })()}

        {/* Right sticky column: Live Platform Preview + Diff Radar + Publish Mode */}
        <div className="space-y-4 lg:sticky lg:top-2 lg:self-start">
          <Card>
            <CardContent className="p-3.5">
              <PlatformPreviewPanel
                activeTarget={activeTarget}
                selectedAccounts={selectedAccounts}
                policies={policies}
                contentType={contentType}
                title={title}
                shortTitle={shortTitle}
                description={description}
                tags={tags}
                tagOverflowPolicy={tagOverflowPolicy}
                category={category}
                articleBody={articleBody}
                articleTheme={articleTheme}
                noteImages={noteImages}
                covers={covers}
                coverPreviewByPath={coverPreviewByPath}
                accountOverrides={accountOverrides}
                perAccountValidation={liveValidation.perAccount}
                executionMode={executionMode}
                aiDeclaration={aiDeclaration}
                onSelectAccount={(id) => setActiveTarget(id)}
              />
            </CardContent>
          </Card>

          {/* Compact sticky orthogonal publish mode selector */}
          <Card>
            <CardContent className="space-y-3 pt-4">
              {devDryRunEnabled && (
                <div className="space-y-1.5">
                  <div className="text-xs font-medium">执行模式（调试）</div>
                  <div className="grid grid-cols-2 gap-1.5">
                    <button
                      type="button"
                      onClick={() => {
                        setExecutionMode("live");
                        invalidatePreflight();
                      }}
                      className={`rounded-lg border px-2.5 py-2 text-left transition-colors ${
                        executionMode === "live"
                          ? "border-primary bg-primary text-primary-foreground shadow-2xs"
                          : "border-border bg-card text-foreground hover:border-foreground/30"
                      }`}
                    >
                      <div className="text-xs font-semibold">正式投稿</div>
                      <div className={`mt-0.5 text-[10px] ${executionMode === "live" ? "opacity-85" : "text-muted-foreground"}`}>
                        真实提交到平台
                      </div>
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setExecutionMode("dry_run");
                        invalidatePreflight();
                      }}
                      className={`rounded-lg border px-2.5 py-2 text-left transition-colors ${
                        executionMode === "dry_run"
                          ? "border-sky-600 bg-sky-600 text-white shadow-2xs"
                          : "border-border bg-card text-foreground hover:border-foreground/30"
                      }`}
                    >
                      <div className="text-xs font-semibold">模拟演练</div>
                      <div className={`mt-0.5 text-[10px] ${executionMode === "dry_run" ? "opacity-90" : "text-muted-foreground"}`}>
                        不发送到平台
                      </div>
                    </button>
                  </div>
                </div>
              )}

              <div className="space-y-1.5">
                <div className="text-xs font-medium">发布方式</div>
                <div className="grid grid-cols-2 gap-1.5">
                  {([
                    { value: "immediate", label: "立即发布" },
                    { value: "scheduled", label: "定时发布" },
                  ] as Array<{ value: DeliveryMode; label: string }>).map((opt) => {
                    const active = deliveryMode === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => {
                          setDeliveryMode(opt.value);
                          if (opt.value === "scheduled" && !scheduledAt) {
                            setScheduledAt(readDefaultScheduleIso());
                          }
                          invalidatePreflight();
                        }}
                        className={`rounded-lg border px-2 py-2 text-center text-xs font-medium transition-colors ${
                          active
                            ? "border-primary bg-primary/10 text-foreground ring-1 ring-primary/30"
                            : "border-border bg-card text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              {deliveryMode === "scheduled" && (
                <div className="pt-1">
                  <SchedulePicker
                    mode="scheduled"
                    hideModeTabs
                    onModeChange={() => {}}
                    scheduledAt={scheduledAt}
                    onScheduledAtChange={(iso) => {
                      setScheduledAt(iso);
                      invalidatePreflight();
                    }}
                    selectedPlatforms={selectedPlatforms}
                    policies={policies}
                  />
                </div>
              )}

              <div className="border-t border-border/60 pt-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <div className="text-xs font-medium">AI 生成内容声明</div>
                    <div className="text-[11px] text-muted-foreground">
                      {aiDeclaration
                        ? "已开启（抖音/快手/大鱼/知乎视频/雪球文章支持自动标记）"
                        : "当前未开启"}
                    </div>
                  </div>
                  <Switch
                    aria-label="AI 生成内容声明"
                    checked={aiDeclaration}
                    onCheckedChange={(v) => {
                      setAiDeclaration(v);
                      invalidatePreflight();
                    }}
                  />
                </div>
                {liveValidation.aiDeclarationErrors.length > 0 && (
                  <div className="mt-2 space-y-1">
                    {liveValidation.aiDeclarationErrors.map((err, i) => (
                      <div
                        key={i}
                        className="flex items-start gap-1.5 text-[11px] text-rose-600 dark:text-rose-400"
                      >
                        <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                        <span>{err}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </CardContent>
          </Card>

          {/* Inline preflight summary */}
          {preflight && (
            <Card>
              <CardContent className="space-y-2 pt-4 text-xs">
                <div className="flex items-center gap-1.5 font-medium">
                  {preflight.ok ? (
                    <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                  ) : (
                    <AlertTriangle className="h-4 w-4 text-rose-600" />
                  )}
                  <span>
                    {preflight.ok
                      ? "检查通过（请留意优化建议）"
                      : "存在需修复项，请修正后再发布"}
                  </span>
                </div>
                {preflight.accounts.map((item) => (
                  <div key={item.account_id} className="space-y-0.5 border-t border-border/60 pt-1.5">
                    <div className="font-medium">
                      {item.display_name}（{PLATFORM_LABELS[item.platform] ?? item.platform}）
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
              </CardContent>
            </Card>
          )}

          {missingExtraPaths.length > 0 && (
            <div className="rounded-lg border border-amber-300/70 bg-amber-50/70 px-3 py-2 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/35 dark:text-amber-200">
              检测到 {missingExtraPaths.length} 个已选素材文件已丢失或移动（
              {missingExtraPaths
                .slice(0, 2)
                .map((p) => p.split(/[\\/]/).pop() || p)
                .join("、")}
              {missingExtraPaths.length > 2 ? " 等" : ""}），请重新选择后再发布。
            </div>
          )}

          {error && (
            <div className="rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:bg-rose-950/50 dark:text-rose-300">
              {error}
            </div>
          )}

          {platformStatus?.enabled && (() => {
            const flagged = selectedPlatforms
              .map((p) => platformStatus.platforms?.[p])
              .filter(
                (entry): entry is NonNullable<typeof entry> =>
                  Boolean(entry && (entry.status === "outage" || entry.status === "degraded")),
              );
            if (flagged.length === 0) return null;
            const statusUrl = buildStatusPageUrl(
              platformStatus.status_page_url || DEFAULT_STATUS_PAGE_URL,
              platformStatus.client_version ?? telemetryState?.app_version,
            );
            return (
              <div className="flex flex-wrap items-start justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2.5 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
                <div className="space-y-1">
                  <div className="flex items-center gap-1.5 font-medium">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                    <span>社区状态提醒：所选平台近期出现波动或异常（不阻断发布）</span>
                  </div>
                  <div className="flex flex-wrap gap-2 text-[11px]">
                    {flagged.map((entry) => (
                      <span key={entry.platform} className="inline-flex items-center gap-1">
                        <span>{entry.display_name}</span>
                        <PlatformStatusBadge entry={entry} />
                      </span>
                    ))}
                  </div>
                </div>
                <a
                  href={statusUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex shrink-0 items-center gap-1 text-[11px] font-medium underline-offset-2 hover:underline"
                >
                  查看状态页
                  <ExternalLink className="h-3 w-3" />
                </a>
              </div>
            );
          })()}
        </div>
      </div>

      {/* Sticky bottom action bar (always visible on 960×640 and taller forms) */}
      <div className="sticky bottom-0 z-30 -mx-2 rounded-xl border border-border bg-card/95 px-4 py-3 shadow-lg backdrop-blur-md">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span className="font-medium text-foreground">
              已选 {selectedIds.length} 个账号
            </span>
            <span>·</span>
            <span>
              {executionMode === "dry_run"
                ? `模拟演练 · ${deliveryMode === "scheduled" ? "定时发布" : "立即发布"}`
                : deliveryMode === "scheduled"
                  ? "定时发布"
                  : "立即发布"}
            </span>
            {liveValidation.affectedAccountCount > 0 ? (
              <>
                <span>·</span>
                <button
                  type="button"
                  onClick={jumpToNextIssue}
                  title={liveValidation.allErrors.join("；")}
                  className="inline-flex max-w-[360px] items-center gap-1 truncate text-rose-600 hover:underline dark:text-rose-400"
                >
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                  <span className="truncate">
                    有 {liveValidation.affectedAccountCount} 个账号需修复
                    {liveValidation.allErrors[0] ? ` · ${liveValidation.allErrors[0]}` : ""}
                  </span>
                </button>
              </>
            ) : (
              preflight && (
                <>
                  <span>·</span>
                  <span className={preflight.ok ? "text-emerald-600 dark:text-emerald-400" : "text-rose-600 dark:text-rose-400"}>
                    {preflight.ok ? "检查通过" : "有需修复项"}
                  </span>
                </>
              )
            )}
          </div>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={checking || submitting || ingesting}
              onClick={() => void runPreflight(selectedIds)}
            >
              {checking ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <ShieldCheck className="h-3.5 w-3.5" />
              )}
              发布前检查
            </Button>
            <Button type="submit" size="sm" disabled={submitting || checking || ingesting}>
              <Send className="h-3.5 w-3.5" />
              {primaryButtonText}
            </Button>
          </div>
        </div>
      </div>

      {/* Multi-video selection dialog (P0 fix) */}
      <Dialog
        open={pendingMultiVideo !== null}
        onClose={() => setPendingMultiVideo(null)}
        title={`检测到 ${pendingMultiVideo?.items.length ?? 0} 个视频`}
        description="为避免标题与视频文件错配，单篇投稿不会自动覆盖。请选择留一个视频，或直接转到批量投稿。"
        maxWidthClass="max-w-lg"
      >
        <div className="space-y-2.5">
          {pendingMultiVideo?.items.map((item, idx) => (
            <div
              key={`${item.path}-${idx}`}
              className="flex items-center justify-between gap-3 rounded-lg border border-border bg-surface-subtle/50 px-3 py-2 text-xs"
            >
              <div className="min-w-0">
                <div className="truncate font-medium">{item.filename}</div>
                <div className="text-[11px] text-muted-foreground">{formatBytes(item.size_bytes)}</div>
              </div>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  const sourceFile = pendingMultiVideo.sourceFiles[idx];
                  applyVideoInfo(item, sourceFile);
                  setPendingMultiVideo(null);
                }}
              >
                仅用这个
              </Button>
            </div>
          ))}
          <div className="flex flex-wrap justify-end gap-2 pt-2">
            <Button type="button" variant="ghost" onClick={() => setPendingMultiVideo(null)}>
              取消
            </Button>
            <Button
              type="button"
              onClick={() => {
                const items = pendingMultiVideo?.items ?? [];
                setPendingMultiVideo(null);
                onSendToBatch(items);
              }}
            >
              <Layers className="h-3.5 w-3.5" />
              分成 {pendingMultiVideo?.items.length ?? 0} 篇去批量投稿
            </Button>
          </div>
        </div>
      </Dialog>

      {/* In-place add & login account dialog */}
      {articleFocusMode && (
        <div
          className="fixed inset-0 z-50 flex flex-col bg-background"
          role="dialog"
          aria-modal="true"
          aria-label="文章专注写作模式"
        >
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border bg-card px-5 py-3">
            <div className="flex min-w-0 flex-1 items-center gap-3">
              <FileText className="h-4 w-4 shrink-0 text-muted-foreground" />
              <Input
                value={title}
                onChange={(e) => {
                  setTitle(e.target.value);
                  invalidatePreflight();
                }}
                placeholder="输入文章标题..."
                className="max-w-md border-transparent bg-transparent text-base font-semibold shadow-none focus-visible:border-border"
              />
              <span className="hidden whitespace-nowrap text-xs text-muted-foreground tabular-nums sm:inline">
                {articleBody.length} 字 · 约 {Math.max(1, Math.ceil(articleBody.length / 400))} 分钟阅读
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <div className="hidden items-center gap-1 md:flex">
                {ARTICLE_THEMES.map((t) => {
                  const isOptedIn = Boolean(telemetryState?.settings.share_anonymous_telemetry);
                  const locked = Boolean(t.contributorOnly && !isOptedIn);
                  return (
                    <button
                      key={`focus-${t.key}`}
                      type="button"
                      title={t.hint}
                      onClick={() => {
                        if (locked) {
                          setPendingUnlockTheme(t.key);
                          setArticleFocusMode(false);
                          return;
                        }
                        setArticleTheme(t.key);
                      }}
                      className={`inline-flex items-center gap-1 rounded border px-2 py-1 text-xs ${
                        articleTheme === t.key
                          ? "border-primary bg-primary text-primary-foreground"
                          : "border-border bg-background text-muted-foreground hover:text-foreground"
                      }`}
                    >
                      {t.contributorOnly && (
                        <Sparkles
                          className={`h-3 w-3 ${
                            articleTheme === t.key
                              ? "text-emerald-300"
                              : isOptedIn
                                ? "text-emerald-500"
                                : "text-amber-500/80"
                          }`}
                        />
                      )}
                      <span>{t.label}</span>
                    </button>
                  );
                })}
              </div>
              <TabsBar
                layoutId="article-focus-view-mode"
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
                onClick={() => setArticleFocusMode(false)}
              >
                <Minimize2 className="h-3.5 w-3.5" />
                退出专注 (Esc)
              </Button>
            </div>
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-1.5 border-b border-border/70 bg-surface-subtle/50 px-5 py-2 text-xs">
            <Button type="button" variant="ghost" size="sm" onClick={() => insertFocusMarkdown("\n## ", "\n", "小节标题")}>
              H2
            </Button>
            <Button type="button" variant="ghost" size="sm" onClick={() => insertFocusMarkdown("**", "**", "加粗文字")}>
              加粗
            </Button>
            <Button type="button" variant="ghost" size="sm" onClick={() => insertFocusMarkdown("\n> ", "\n", "引用内容")}>
              引用
            </Button>
            <Button type="button" variant="ghost" size="sm" onClick={() => insertFocusMarkdown("\n```\n", "\n```\n", "代码块")}>
              代码
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() =>
                void pickZeroCopyMedia(
                  {
                    multiple: true,
                    title: "选择文章插图",
                    extensions: ["jpg", "jpeg", "png", "webp"],
                    target: "article_asset",
                  },
                  () => articleAssetInputRef.current?.click(),
                )
              }
            >
              <ImagePlus className="h-3.5 w-3.5" />
              插图
            </Button>
          </div>

          <div className={`grid min-h-0 flex-1 gap-6 overflow-hidden p-5 ${articleView === "split" ? "grid-cols-1 grid-rows-[minmax(0,1fr)_minmax(0,1fr)] md:grid-cols-2 md:grid-rows-[minmax(0,1fr)]" : "mx-auto w-full max-w-4xl grid-cols-1 grid-rows-[minmax(0,1fr)]"}`}>
            {articleView !== "preview" && (
              <Textarea
                ref={focusTextareaRef}
                value={articleBody}
                onChange={(e) => {
                  setArticleBody(e.target.value);
                  invalidatePreflight();
                }}
                placeholder={"# 文章主标题\n\n沉浸式写作区域，支持 Markdown 与快捷工具栏..."}
                className="h-full min-h-0 resize-none rounded-xl border-border bg-card p-5 font-mono text-sm leading-7"
              />
            )}
            {articleView !== "edit" && (
              <div className="h-full min-h-0 overflow-y-auto overscroll-contain rounded-xl border border-border bg-card p-6">
                <MarkdownPreview
                  content={articleBody || "（正文预览区）"}
                  theme={articleTheme}
                  title={title || undefined}
                />
              </div>
            )}
          </div>
        </div>
      )}

      <AccountPickerDialog
        open={showAccountPicker}
        onClose={() => setShowAccountPicker(false)}
        accounts={accounts}
        groups={groups}
        policies={policies}
        contentType={contentType}
        selectedIds={selectedIds}
        supportsContentType={supportsContentType}
        onOpenAddAccount={() => setShowAddAccount(true)}
        onCommit={(nextIds) => {
          setSelectedIds(nextIds);
          setSelectedGroupIds((prev) => pruneSelectedGroups(nextIds, prev, contentType));
          if (activeTarget !== "__common__" && !nextIds.includes(activeTarget)) {
            setActiveTarget("__common__");
          }
          invalidatePreflight();
        }}
      />

      <Dialog
        open={showAiConfigDialog}
        onClose={() => setShowAiConfigDialog(false)}
        title="配置 AI 智能优化模型（OpenAI 兼容协议）"
        description="默认适配 DeepSeek，也支持任意兼容 /chat/completions 的 Base URL 与 API Key；未配置时自动使用本地规则引擎精简。"
        maxWidthClass="max-w-xl"
      >
        <AiProviderConfigCard
          compact
          providers={providers}
          onSaved={() => {
            onRefreshProviders?.();
            setNotice("已保存 AI 模型配置");
          }}
        />
      </Dialog>

      <AddAccountDialog
        open={showAddAccount}
        onClose={() => setShowAddAccount(false)}
        groups={groups}
        onCreated={(created, loginMessage) => {
          onRefreshAccounts();
          if (supportsContentType(created.platform, contentType)) {
            setSelectedIds((prev) => Array.from(new Set([...prev, created.id])));
          }
          invalidatePreflight();
          setNotice(
            loginMessage
              ? `已添加并勾选「${created.display_name}」：${loginMessage}`
              : `已添加并勾选「${created.display_name}」`,
          );
        }}
      />

      {/* Multi-ratio cover crop & video frame capture */}
      <CoverToolsDialog
        open={showCoverTools}
        onClose={() => setShowCoverTools(false)}
        videoPreviewUrl={videoPreviewUrl}
        videoPath={videoPath || null}
        initialImageUrl={initialCoverImageForTool}
        onApplyCovers={(updates) => {
          setCovers((prev) => {
            const next = { ...prev };
            for (const [k, val] of Object.entries(updates)) {
              const slot = k as CoverRatioKey;
              if (!val) continue;
              const old = next[slot]?.previewUrl;
              if (old) URL.revokeObjectURL(old);
              next[slot] = { path: val.info.path, name: val.info.filename, previewUrl: val.previewUrl };
            }
            return next;
          });
          invalidatePreflight();
          setNotice("已生成并填入多比例封面");
        }}
      />

      {/* Pre-submit final confirmation checklist */}
      <SubmitConfirmDialog
        open={showConfirmDialog}
        onClose={() => {
          if (!submitting) setShowConfirmDialog(false);
        }}
        preflight={preflight}
        publishAction={validatedSnapshot?.publishAction ?? publishAction}
        executionMode={validatedSnapshot?.draftData.executionMode ?? executionMode}
        deliveryMode={validatedSnapshot?.draftData.deliveryMode ?? deliveryMode}
        workTitle={validatedSnapshot?.draftData.title ?? title}
        customizedAccountIds={validatedSnapshot?.customizedAccountIds ?? customizedAccountIds}
        coverPreviewByPath={validatedSnapshot?.coverPreviewByPath ?? coverPreviewByPath}
        accounts={accounts}
        submitting={submitting}
        onConfirmSubmit={(ids) => void handleFinalSubmit(ids)}
        onLoginAccount={async (accountId) => {
          const originSession = sessionSeqRef.current;
          const originPreflightSeq = preflightReqSeqRef.current;
          const targetIds = validatedSnapshot?.selectedIds ?? selectedIds;
          const res = await sauApi.loginAccount(accountId);
          onRefreshAccounts();
          if (
            sessionSeqRef.current !== originSession ||
            preflightReqSeqRef.current !== originPreflightSeq
          ) {
            return;
          }
          setNotice(res.message);
          await runPreflight(targetIds);
        }}
      />

      {/* Save as publish template dialog */}
      <Dialog
        open={showSaveTemplateDialog}
        onClose={() => setShowSaveTemplateDialog(false)}
        title="保存为发布模板"
        description="保存当前账号、分组、分类、标签与声明偏好（不会保存具体视频或标题）。"
      >
        <div className="space-y-3">
          <div>
            <label htmlFor="tpl-name" className="mb-1 block text-xs font-medium">
              模板名称
            </label>
            <Input
              id="tpl-name"
              value={newTemplateName}
              onChange={(e) => setNewTemplateName(e.target.value)}
              placeholder="例如：财经短视频 / AI 热点"
            />
          </div>
          <div>
            <label htmlFor="tpl-suffix" className="mb-1 block text-xs font-medium">
              常用简介尾注（可选）
            </label>
            <Textarea
              id="tpl-suffix"
              rows={2}
              value={newTemplateSuffix}
              onChange={(e) => setNewTemplateSuffix(e.target.value)}
              placeholder="例如：感谢关注，每周更新..."
            />
          </div>
          <div className="flex justify-end gap-2 pt-1">
            <Button type="button" variant="outline" onClick={() => setShowSaveTemplateDialog(false)}>
              取消
            </Button>
            <Button type="button" disabled={!newTemplateName.trim()} onClick={() => void handleSaveAsTemplate()}>
              保存模板
            </Button>
          </div>
        </div>
      </Dialog>

      <PublishTemplatesDialog
        open={showTemplateManager}
        onClose={() => setShowTemplateManager(false)}
        templates={templates}
        groups={groups}
        defaultContentType={contentType}
        categoryPresets={allTemplateCategoryPresets}
        onRefreshTemplates={onRefreshTemplates}
        onApply={(tpl) => applyTemplate(tpl)}
        applyLabel="一键套用"
        onSaveCurrentAsTemplate={() => setShowSaveTemplateDialog(true)}
      />
    </form>
  );
}
