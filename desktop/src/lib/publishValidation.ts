import type { Account, ContentType, PlatformPolicyItem } from "@/lib/api";

export const TENCENT_SHORT_TITLE_ALLOWED =
  /^[℃\u4E00-\u9FA5A-Za-z0-9《》"“”:：+?？%\s]+$/;

export const URL_PATTERN = /https?:\/\/\S+|www\.\S+/i;

export interface ComposerAccountOverrideLike {
  title?: string;
  shortTitle?: string;
  description?: string;
  tags?: string;
  channelName?: string;
  coverSlot?: string;
  coverPath?: string;
}

export interface PerAccountLiveValidation {
  title: string[];
  description: string[];
  tags: string[];
  all: string[];
}

export interface ComposerValidationResult {
  titleErrors: string[];
  descriptionErrors: string[];
  descriptionWarnings: string[];
  tagsErrors: string[];
  shortTitleError: string | null;
  channelNameErrors: string[];
  paidPromotionErrors: string[];
  aiDeclarationErrors: string[];
  mediaErrors: string[];
  coverErrors: string[];
  perAccount: Record<string, PerAccountLiveValidation>;
  affectedAccountCount: number;
  allErrors: string[];
  titleRange: { current: number; min: number | null; max: number | null } | null;
  descriptionMax: number | null;
  tagMaxCount: number | null;
}

export interface TagFitSkippedItem {
  tag: string;
  reason: "too_long" | "over_limit";
  detail: string;
}

export interface TagFitResolution {
  applied: string[];
  skipped: TagFitSkippedItem[];
  changed: boolean;
}

export function resolveTagsForPlatformClient(
  platform: string,
  policy: PlatformPolicyItem | undefined,
  tags: string[],
  tagOverflowPolicy: "strict" | "auto_fit" = "strict",
): TagFitResolution {
  const seen = new Set<string>();
  const clean: string[] = [];
  for (const raw of tags) {
    const item = String(raw ?? "").trim().replace(/^#+/, "").trim();
    if (!item || seen.has(item)) continue;
    seen.add(item);
    clean.push(item);
  }
  if (tagOverflowPolicy !== "auto_fit") {
    return { applied: clean, skipped: [], changed: false };
  }
  const plat = platform.trim().toLowerCase();
  const maxChars = policy?.tag_max_chars ?? null;
  let maxCount = policy?.tag_max_count ?? null;
  if (maxCount == null && plat === "threads") {
    maxCount = 1;
  }
  const applied: string[] = [];
  const skipped: TagFitSkippedItem[] = [];
  for (const tag of clean) {
    if (maxChars != null && Array.from(tag).length > maxChars) {
      skipped.push({ tag, reason: "too_long", detail: `超过 ${maxChars} 字` });
      continue;
    }
    if (maxCount != null && applied.length >= maxCount) {
      skipped.push({ tag, reason: "over_limit", detail: `超出上限 ${maxCount} 个` });
      continue;
    }
    applied.push(tag);
  }
  return { applied, skipped, changed: skipped.length > 0 };
}

export interface ComposerValidationInput {
  accounts: Account[];
  selectedIds: string[];
  policies: Record<string, PlatformPolicyItem>;
  contentType: ContentType;
  title: string;
  description: string;
  tags: string[];
  tagOverflowPolicy?: "strict" | "auto_fit";
  shortTitle: string;
  channelName: string;
  paidPromotion: boolean;
  aiDeclaration: boolean;
  dryRun: boolean;
  noteImagesCount: number;
  hasSharedCover: boolean;
  accountOverrides: Record<string, ComposerAccountOverrideLike>;
  parseTags: (raw: string) => string[];
}

export function normalizePlatformTitle(platform: string, title: string): string {
  const text = String(title ?? "").trim();
  if (platform.trim().toLowerCase() === "tencent") {
    return text
      .replace(/「/g, "“")
      .replace(/」/g, "”")
      .replace(/『/g, "“")
      .replace(/』/g, "”")
      .replace(/\u200b/g, "")
      .trim();
  }
  return text;
}

export function validateTencentShortTitle(shortTitle: string): string | null {
  const raw = String(shortTitle ?? "").trim();
  if (!raw) return null;
  const cleaned = raw
    .replace(/「/g, "“")
    .replace(/」/g, "”")
    .replace(/『/g, "“")
    .replace(/』/g, "”")
    .replace(/,/g, " ")
    .replace(/，/g, " ")
    .replace(/\u200b/g, "")
    .replace(/\s+/g, " ")
    .trim();
  if (!cleaned) return null;
  if (cleaned.length < 6 || cleaned.length > 16) {
    return `视频号短标题需为 6~16 个字符（当前 ${cleaned.length} 字符）`;
  }
  if (!TENCENT_SHORT_TITLE_ALLOWED.test(cleaned)) {
    return "视频号短标题包含不支持的特殊符号";
  }
  return null;
}

export function computeXBodyLength(
  title: string,
  description: string,
  tags: string[],
): number {
  const cleanTitle = title.trim();
  const cleanDesc = description.trim();
  let xBody: string;
  if (cleanDesc && cleanTitle && cleanDesc.includes(cleanTitle)) {
    xBody = cleanDesc;
  } else if (cleanDesc && cleanTitle) {
    xBody = `${cleanTitle}\n\n${cleanDesc}`;
  } else {
    xBody = cleanDesc || cleanTitle;
  }
  for (const tag of tags) {
    const bare = tag.replace(/^#+/, "");
    const tok = `#${bare}`;
    if (tok !== "#" && !xBody.toLowerCase().includes(tok.toLowerCase())) {
      xBody = xBody ? `${xBody} ${tok}`.trim() : tok;
    }
  }
  return xBody.length;
}

function pushUnique(target: string[], msg: string): void {
  if (!target.includes(msg)) {
    target.push(msg);
  }
}

export function evaluateComposerValidation(
  input: ComposerValidationInput,
): ComposerValidationResult {
  const {
    accounts,
    selectedIds,
    policies,
    contentType,
    title,
    description,
    tags,
    tagOverflowPolicy = "strict",
    shortTitle,
    channelName,
    paidPromotion,
    aiDeclaration,
    dryRun,
    noteImagesCount,
    hasSharedCover,
    accountOverrides,
    parseTags,
  } = input;

  const titleErrors: string[] = [];
  const descriptionErrors: string[] = [];
  const descriptionWarnings: string[] = [];
  const tagsErrors: string[] = [];
  let shortTitleError: string | null = null;
  const channelNameErrors: string[] = [];
  const paidPromotionErrors: string[] = [];
  const aiDeclarationErrors: string[] = [];
  const mediaErrors: string[] = [];
  const coverErrors: string[] = [];
  const perAccount: Record<string, PerAccountLiveValidation> = {};
  const allErrors: string[] = [];

  const accountById = new Map(accounts.map((a) => [a.id, a]));
  const cleanShortTitle = shortTitle.trim();
  const cleanChannel = channelName.trim();

  let titleMin: number | null = null;
  let titleMax: number | null = null;
  let descriptionMax: number | null = null;
  let tagMaxCount: number | null = null;
  let affectedAccountCount = 0;

  for (const id of selectedIds) {
    const acc = accountById.get(id);
    if (!acc) continue;
    const platform = acc.platform.trim().toLowerCase();
    const pol = policies[acc.platform] ?? policies[platform];
    const label = pol?.label ?? acc.platform;
    const ov = accountOverrides[id] ?? {};

    const hasTitleOv = Boolean(ov.title?.trim());
    const hasDescOv = Boolean(ov.description?.trim());
    const hasTagsOv = Boolean(ov.tags?.trim());

    const rawTitle = hasTitleOv ? ov.title! : title;
    const rawDesc = hasDescOv ? ov.description! : description;
    const effTags = hasTagsOv ? parseTags(ov.tags!) : tags;

    const cleanTitle = normalizePlatformTitle(platform, rawTitle);
    const cleanDesc = rawDesc.trim();

    if (pol) {
      if (!hasTitleOv) {
        if (pol.title_min_chars != null) {
          titleMin =
            titleMin == null ? pol.title_min_chars : Math.max(titleMin, pol.title_min_chars);
        }
        if (pol.title_max_chars != null) {
          titleMax =
            titleMax == null ? pol.title_max_chars : Math.min(titleMax, pol.title_max_chars);
        }
      }
      if (!hasDescOv && pol.description_max_chars != null) {
        descriptionMax =
          descriptionMax == null
            ? pol.description_max_chars
            : Math.min(descriptionMax, pol.description_max_chars);
      }
      if (!hasTagsOv && pol.tag_max_count != null) {
        tagMaxCount =
          tagMaxCount == null ? pol.tag_max_count : Math.min(tagMaxCount, pol.tag_max_count);
      }
    }

    const accValidation: PerAccountLiveValidation = {
      title: [],
      description: [],
      tags: [],
      all: [],
    };

    const addAccError = (field: "title" | "description" | "tags" | "other", msg: string) => {
      if (field !== "other") {
        pushUnique(accValidation[field], msg);
      }
      pushUnique(accValidation.all, msg);
      pushUnique(allErrors, msg);
    };

    // Title rules
    if (pol?.title_max_chars != null && cleanTitle.length > pol.title_max_chars) {
      const msg = `${label} 标题过长（${cleanTitle.length}/${pol.title_max_chars} 字符）`;
      addAccError("title", msg);
      if (!hasTitleOv) pushUnique(titleErrors, msg);
    }
    if (platform === "tencent" && cleanTitle.length > 0) {
      if (pol?.title_min_chars != null && cleanTitle.length < pol.title_min_chars) {
        const msg = `视频号短标题至少 ${pol.title_min_chars} 个字符（当前 ${cleanTitle.length} 字符）`;
        addAccError("title", msg);
        if (!hasTitleOv) pushUnique(titleErrors, msg);
      }
      if (!TENCENT_SHORT_TITLE_ALLOWED.test(cleanTitle)) {
        const msg = "视频号短标题包含不支持的特殊符号";
        addAccError("title", msg);
        if (!hasTitleOv) pushUnique(titleErrors, msg);
      }
    }
    if (
      platform === "dayu" &&
      cleanTitle.length > 0 &&
      pol?.title_min_chars != null &&
      cleanTitle.length < pol.title_min_chars
    ) {
      const msg = `大鱼号标题至少需要 ${pol.title_min_chars} 个字符（当前 ${cleanTitle.length} 字符）`;
      addAccError("title", msg);
      if (!hasTitleOv) pushUnique(titleErrors, msg);
    }
    if (
      platform === "baijiahao" &&
      cleanTitle.length > 0 &&
      pol?.title_min_chars != null &&
      cleanTitle.length < pol.title_min_chars
    ) {
      const msg = `百家号标题至少需要 ${pol.title_min_chars} 个字符（当前 ${cleanTitle.length} 个）`;
      addAccError("title", msg);
      if (!hasTitleOv) pushUnique(titleErrors, msg);
    }

    // Optional Tencent short title field (per-account override supported)
    const effShortTitle = ov.shortTitle?.trim() || cleanShortTitle;
    if (platform === "tencent" && effShortTitle) {
      const stErr = validateTencentShortTitle(effShortTitle);
      if (stErr) {
        if (!ov.shortTitle?.trim()) shortTitleError = stErr;
        addAccError("other", stErr);
      }
    }

    // Description rules
    if (pol?.description_max_chars != null && cleanDesc.length > pol.description_max_chars) {
      const msg = `${label} 简介过长（${cleanDesc.length}/${pol.description_max_chars} 字符）`;
      addAccError("description", msg);
      if (!hasDescOv) pushUnique(descriptionErrors, msg);
    }
    const tagFit = resolveTagsForPlatformClient(
      platform,
      pol,
      effTags,
      tagOverflowPolicy,
    );
    const effectiveTagsForChecks =
      tagOverflowPolicy === "auto_fit" ? tagFit.applied : effTags;

    if (platform === "x") {
      const xLen = computeXBodyLength(cleanTitle, cleanDesc, effectiveTagsForChecks);
      if (xLen > 280) {
        const msg = `X / Twitter 合成正文（含标题、简介与话题标签）超过 280 字符上限（当前 ${xLen}/280 字符）`;
        addAccError("description", msg);
        if (!hasDescOv) pushUnique(descriptionErrors, msg);
      }
    }
    if (pol?.disallow_bare_urls_in_desc && URL_PATTERN.test(cleanDesc)) {
      const warn = `${label} 简介包含裸外链网址，可能影响审核或分发`;
      if (!hasDescOv) pushUnique(descriptionWarnings, warn);
    }

    // Tags rules
    if (tagOverflowPolicy !== "auto_fit") {
      if (pol?.tag_max_count != null && effTags.length > pol.tag_max_count) {
        const msg = `${label} 标签数量超过上限（${effTags.length}/${pol.tag_max_count}）`;
        addAccError("tags", msg);
        if (!hasTagsOv) pushUnique(tagsErrors, msg);
      }
      if (pol?.tag_max_chars != null) {
        for (const tag of effTags) {
          if (Array.from(tag).length > pol.tag_max_chars) {
            const msg = `${label} 单个标签「${tag}」超过 ${pol.tag_max_chars} 字符`;
            addAccError("tags", msg);
            if (!hasTagsOv) pushUnique(tagsErrors, msg);
          }
        }
      }
    }

    // Media rules
    if (contentType === "image_note" && platform === "x" && noteImagesCount > 4) {
      const msg = `X / Twitter 图文最多支持 4 张图片（当前 ${noteImagesCount} 张）`;
      addAccError("other", msg);
      pushUnique(mediaErrors, msg);
    }

    // Cover rules
    if (
      contentType === "video" &&
      !dryRun &&
      platform === "dayu" &&
      !hasSharedCover &&
      !ov.coverPath?.trim()
    ) {
      const msg = "大鱼号正式发布视频必须提供封面图";
      addAccError("other", msg);
      pushUnique(coverErrors, msg);
    }

    // AI declaration rules
    if (
      aiDeclaration &&
      !dryRun &&
      pol &&
      !(pol.ai_declaration_content_types ?? []).includes(contentType)
    ) {
      const msg = `${label} 暂不支持自动传递「AI 生成内容声明」，正式发布时将暂停该账号`;
      addAccError("other", msg);
      pushUnique(aiDeclarationErrors, msg);
    }

    // Channel name rules
    const effChannel = ov.channelName?.trim() || cleanChannel;
    if (effChannel && !dryRun && pol && !pol.supports_channel_name) {
      const msg = `${label} 暂不支持通过参数指定品牌频道/主页「${effChannel}」`;
      addAccError("other", msg);
      if (!ov.channelName?.trim()) pushUnique(channelNameErrors, msg);
    }

    // Paid promotion rules
    if (paidPromotion && !dryRun && pol && !pol.supports_paid_promotion) {
      const msg = `${label} 暂不支持自动开启「付费推广声明」，为避免违规已阻止提交`;
      addAccError("other", msg);
      pushUnique(paidPromotionErrors, msg);
    }

    perAccount[id] = accValidation;
    if (accValidation.all.length > 0) {
      affectedAccountCount += 1;
    }
  }

  const titleRange =
    titleMin != null || titleMax != null
      ? { current: title.trim().length, min: titleMin, max: titleMax }
      : null;

  return {
    titleErrors,
    descriptionErrors,
    descriptionWarnings,
    tagsErrors,
    shortTitleError,
    channelNameErrors,
    paidPromotionErrors,
    aiDeclarationErrors,
    mediaErrors,
    coverErrors,
    perAccount,
    affectedAccountCount,
    allErrors,
    titleRange,
    descriptionMax,
    tagMaxCount,
  };
}
