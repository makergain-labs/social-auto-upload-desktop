import type { ArticleTheme } from "@/components/MarkdownPreview";
import type {
  AccountOverride,
  ComposerDraftData,
  CoverRatioKey,
  DeliveryMode,
  UnifiedPublishAction,
} from "@/components/composer/draftStorage";
import {
  PLATFORM_CATALOG,
  type ContentType,
  type LocalDraft,
  type MediaFileInfo,
  type PublishBatch,
} from "@/lib/api";

export const COVER_SLOTS: Array<{ key: CoverRatioKey; label: string; hint: string }> = [
  { key: "16:9", label: "16:9 横版", hint: "B 站 / YouTube / 爱奇艺" },
  { key: "4:3", label: "4:3 横版", hint: "抖音横版 / B 站" },
  { key: "3:4", label: "3:4 竖版", hint: "抖音 / 视频号 / 快手" },
  { key: "1:1", label: "1:1 方形", hint: "小宇宙播客单集封面" },
];

export const AUDIO_COVER_SLOT: { key: CoverRatioKey; label: string; hint: string } = {
  key: "1:1",
  label: "1:1 方形封面",
  hint: "小宇宙推荐 1400×1400",
};

export const PLATFORM_SUPPORTED_MAP: Record<string, ContentType[]> = Object.fromEntries(
  PLATFORM_CATALOG.map((p) => [p.key, p.supportedContentTypes]),
);

export function supportsContentType(platform: string, ct: ContentType): boolean {
  const list = PLATFORM_SUPPORTED_MAP[platform];
  return list ? list.includes(ct) : ct === "video";
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function detectImageRatioFromFile(
  file: File,
): Promise<{ ratioKey: CoverRatioKey; previewUrl: string }> {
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

export interface GalleryImage {
  path: string;
  name: string;
  sha256: string;
  previewUrl?: string;
}

export interface PendingMultiVideo {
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

export function buildReuseDraftFromBatch(batch: PublishBatch): {
  data: Partial<ComposerDraftData>;
  notice: string;
} {
  const snap = batch.composer_snapshot as Partial<ComposerDraftData> | undefined;
  const ct = (snap?.contentType ?? batch.content_type ?? "video") as ContentType;

  if (
    snap &&
    Object.keys(snap).length > 0 &&
    (snap.videoPath || snap.articleBody || (snap.noteImages?.length ?? 0) > 0 || snap.title)
  ) {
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
    const jSched =
      typeof jp.scheduled_at === "string" && jp.scheduled_at.trim()
        ? jp.scheduled_at.trim()
        : undefined;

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
