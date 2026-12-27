import type { ContentType } from "@/lib/api";
import type { ArticleTheme } from "@/components/MarkdownPreview";

export type CoverRatioKey = "16:9" | "4:3" | "3:4" | "1:1";
export type ExecutionMode = "dry_run" | "live";
/** "manual": fill everything in, save it to the platform's drafts, the user clicks publish. */
export type DeliveryMode = "immediate" | "scheduled" | "manual";
export type UnifiedPublishAction = "dry_run" | DeliveryMode;
export type TagOverflowPolicy = "strict" | "auto_fit";

export function normalizeDeliveryMode(mode?: string): DeliveryMode {
  return mode === "scheduled" || mode === "manual" ? mode : "immediate";
}

export function deriveOrthogonalModes(action?: UnifiedPublishAction | string): {
  executionMode: ExecutionMode;
  deliveryMode: DeliveryMode;
} {
  if (action === "dry_run") return { executionMode: "dry_run", deliveryMode: "immediate" };
  return { executionMode: "live", deliveryMode: normalizeDeliveryMode(action) };
}

export function deriveUnifiedAction(
  executionMode: ExecutionMode,
  deliveryMode: DeliveryMode,
): UnifiedPublishAction {
  if (executionMode === "dry_run") return "dry_run";
  return deliveryMode;
}

export type AccountCoverChoice = "auto" | CoverRatioKey | "custom";

export interface AccountOverride {
  title?: string;
  shortTitle?: string;
  description?: string;
  tags?: string;
  category?: string;
  originality?: string;
  creationStatement?: string;
  channelName?: string;
  coverSlot?: AccountCoverChoice;
  coverPath?: string;
  coverName?: string;
  coverPreviewUrl?: string;
  scheduledAt?: string;
}

export interface ComposerDraftData {
  draftId?: string | null;
  contentType: ContentType;
  videoPath: string;
  videoSha: string;
  videoFilename?: string;
  videoSizeBytes?: number;
  covers: Partial<Record<CoverRatioKey, { path: string; name: string }>>;
  noteImages: Array<{ path: string; name: string; sha256: string }>;
  articleBody: string;
  articleTheme: ArticleTheme;
  articleFileName: string | null;
  articleAssets: Array<{ path: string; name: string }>;
  title: string;
  titleWasAutoFilled: boolean;
  shortTitle: string;
  description: string;
  tags: string;
  tagOverflowPolicy?: TagOverflowPolicy;
  category: string;
  originality: string;
  repostSource: string;
  creationStatement: string;
  articleAuthor: string;
  coverIndex: string;
  channelName: string;
  paidPromotion: boolean;
  aiDeclaration: boolean;
  executionMode?: ExecutionMode;
  deliveryMode?: DeliveryMode;
  publishAction: UnifiedPublishAction;
  scheduledAt: string | null;
  selectedIds: string[];
  selectedGroupIds: string[];
  accountOverrides: Record<string, AccountOverride>;
  updatedAt: string;
}

export interface LastPublishSettings {
  selectedIds: string[];
  selectedGroupIds: string[];
  category: string;
  originality: string;
  creationStatement: string;
  tags: string;
  aiDeclaration: boolean;
}

export const AUTOSAVE_STORAGE_KEY = "sadou_composer_autosave_v2";
const LEGACY_AUTOSAVE_STORAGE_KEY = "sau_desktop_composer_autosave_v2";
export const LAST_SETTINGS_STORAGE_KEY = "sadou_last_publish_settings_v1";
const LEGACY_LAST_SETTINGS_STORAGE_KEY = "sau_desktop_last_publish_settings_v1";
export const TAG_OVERFLOW_POLICY_STORAGE_KEY = "sadou_tag_overflow_policy_v1";

export function readTagOverflowPolicy(): TagOverflowPolicy {
  try {
    return localStorage.getItem(TAG_OVERFLOW_POLICY_STORAGE_KEY) === "auto_fit"
      ? "auto_fit"
      : "strict";
  } catch {
    return "strict";
  }
}

export function saveTagOverflowPolicy(policy: TagOverflowPolicy): void {
  try {
    localStorage.setItem(TAG_OVERFLOW_POLICY_STORAGE_KEY, policy);
  } catch {
    // ignore
  }
}

const COMPOSER_MORE_STORAGE_KEY = "sadou_composer_more_open_v1";

export function readComposerMoreOpen(): boolean {
  try {
    return localStorage.getItem(COMPOSER_MORE_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

export function saveComposerMoreOpen(open: boolean): void {
  try {
    localStorage.setItem(COMPOSER_MORE_STORAGE_KEY, open ? "1" : "0");
  } catch {
    // ignore
  }
}

/**
 * Split tags by English/Chinese comma, enumeration comma (、), semicolon, or newline and deduplicate.
 */
export function parseTagsInput(raw: string, options?: { splitSpaces?: boolean }): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  const sep = options?.splitSpaces ? /[,，、;；\n\r\s]+/ : /[,，、;；\n\r]+/;
  for (const part of (raw || "").split(sep)) {
    const clean = part.trim().replace(/^#+/, "").trim();
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      out.push(clean);
    }
  }
  return out;
}

export function loadAutosaveDraft(): ComposerDraftData | null {
  try {
    const raw =
      localStorage.getItem(AUTOSAVE_STORAGE_KEY) ??
      localStorage.getItem(LEGACY_AUTOSAVE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as ComposerDraftData;
    if (!parsed || typeof parsed !== "object") return null;
    return parsed;
  } catch {
    return null;
  }
}

export function saveAutosaveDraft(data: ComposerDraftData): void {
  try {
    localStorage.setItem(AUTOSAVE_STORAGE_KEY, JSON.stringify(data));
  } catch {
    // ignore storage quota errors
  }
}

export function clearAutosaveDraft(): void {
  try {
    localStorage.removeItem(AUTOSAVE_STORAGE_KEY);
    localStorage.removeItem(LEGACY_AUTOSAVE_STORAGE_KEY);
  } catch {
    // ignore
  }
}

export function clearAutosaveDraftIfMatches(draftId: string): void {
  try {
    const saved = loadAutosaveDraft();
    if (!saved) return;
    if (saved.draftId === draftId || (draftId === "autosave_current" && !saved.draftId)) {
      localStorage.removeItem(AUTOSAVE_STORAGE_KEY);
    localStorage.removeItem(LEGACY_AUTOSAVE_STORAGE_KEY);
    }
  } catch {
    // ignore
  }
}

export function saveLastPublishSettings(settings: LastPublishSettings): void {
  try {
    localStorage.setItem(LAST_SETTINGS_STORAGE_KEY, JSON.stringify(settings));
  } catch {
    // ignore
  }
}

export function loadLastPublishSettings(): LastPublishSettings | null {
  try {
    const raw =
      localStorage.getItem(LAST_SETTINGS_STORAGE_KEY) ??
      localStorage.getItem(LEGACY_LAST_SETTINGS_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as LastPublishSettings;
    if (!parsed || typeof parsed !== "object") return null;
    return parsed;
  } catch {
    return null;
  }
}

export function hasAccountOverrideContent(ov: AccountOverride | undefined): boolean {
  if (!ov) return false;
  return Boolean(
    (ov.title && ov.title.trim()) ||
      (ov.shortTitle && ov.shortTitle.trim()) ||
      (ov.description && ov.description.trim()) ||
      (ov.tags && ov.tags.trim()) ||
      (ov.category && ov.category.trim()) ||
      (ov.originality && ov.originality.trim()) ||
      (ov.creationStatement && ov.creationStatement.trim()) ||
      (ov.channelName && ov.channelName.trim()) ||
      (ov.coverSlot && ov.coverSlot !== "auto") ||
      (ov.coverPath && ov.coverPath.trim()) ||
      ov.scheduledAt,
  );
}

export function hasMeaningfulDraft(data: Partial<ComposerDraftData>): boolean {
  return Boolean(
    data.title?.trim() ||
      data.description?.trim() ||
      data.videoPath?.trim() ||
      (data.noteImages && data.noteImages.length > 0) ||
      data.articleBody?.trim(),
  );
}
