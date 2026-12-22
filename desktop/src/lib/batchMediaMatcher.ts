/**
 * Pure, DOM-free directory-aware batch media matcher.
 * Shared by native path ingestion, browser file/folder ingestion, and bulk cover matching
 * so every import entry point produces identical, deterministic results.
 */
import {
  classifyCoverRatio,
  detectFilenameRatioHint,
  naturalComparePaths,
  parseFilenameParts,
} from "./mediaSmartFill";

export type CoverRatioSlot = "16:9" | "4:3" | "3:4";

export interface BatchVideoInput {
  id: string;
  dir: string;
  folderName: string;
  sortKey: string;
  filename: string;
  suggestedTitle: string;
}

export interface BatchImageInput {
  id: string;
  dir: string;
  filename: string;
  path: string;
  width?: number;
  height?: number;
  coverRatio?: CoverRatioSlot;
  previewUrl?: string;
}

export interface BatchCaptionInput {
  id: string;
  dir: string;
  filename: string;
  text: string;
}

export interface CoverCandidateRef {
  path: string;
  name: string;
  previewUrl?: string;
  ratio: CoverRatioSlot | null;
}

export interface MatchedBatchVideoResult {
  videoId: string;
  title: string;
  rawTitleWithPrefix: string;
  strippedPrefix: string;
  titleSource: "filename" | "folder" | "none";
  tags: string[];
  tagsSource: "filename" | "folder" | "none";
  description: string;
  coverMap: Partial<Record<CoverRatioSlot, string>>;
  coverNameMap: Partial<Record<CoverRatioSlot, string>>;
  coverPreviewMap: Partial<Record<CoverRatioSlot, string>>;
  primaryCoverPath: string;
  primaryCoverName: string;
  primaryCoverPreviewUrl?: string;
  coverSlotConflicts: Partial<Record<CoverRatioSlot, CoverCandidateRef[]>>;
  coverRatioHints: string[];
}

export interface BatchMatchOutput {
  orderedResults: MatchedBatchVideoResult[];
  strippedPrefixCount: number;
  matchedCoverCount: number;
  matchedCaptionCount: number;
  slotConflictRowCount: number;
  ambiguousImageNames: string[];
}

export interface BulkCoverRowRef {
  rowId: string;
  filename: string;
  title: string;
}

export interface BulkCoverMatchOutput {
  assignments: Array<{ rowId: string; ratio: CoverRatioSlot; image: BatchImageInput }>;
  unmatchedNames: string[];
  ambiguousNames: string[];
}

const GENERIC_VIDEO_STEMS = new Set([
  "成片",
  "最终版",
  "终版",
  "视频",
  "导出",
  "主视频",
  "正片",
  "video",
  "final",
  "export",
  "output",
  "master",
]);

const GENERIC_FOLDER_NAMES = new Set([
  "downloads",
  "desktop",
  "documents",
  "movies",
  "videos",
  "桌面",
  "下载",
  "待投稿",
  "本周投稿",
  "导出",
  "视频",
  "素材",
  "成片",
]);

const EXPLICIT_COVER_KEYWORDS =
  /(cover|封面|thumb|thumbnail|横版|竖版|16x9|16-9|16_9|4x3|4-3|4_3|3x4|3-4|3_4|9x16)/i;

const IGNORED_IMAGE_STEMS =
  /(^|[-_.\s(（])(logo|qrcode|qr|watermark|avatar|二维码|水印|头像)($|[-_.\s)）])/i;

const EXPLICIT_CAPTION_STEMS = new Set([
  "简介",
  "文案",
  "介绍",
  "说明",
  "description",
  "desc",
  "caption",
  "intro",
]);

const IGNORED_CAPTION_STEMS =
  /^(readme|脚本|口播稿|剪辑备注|备注|script|notes|note|todo|changelog)$/i;

const SEPARATOR_RE = /^[-_.\s(（]/;
const SLOT_PRIORITY: CoverRatioSlot[] = ["16:9", "4:3", "3:4"];

function stripBomAndTrim(text: string): string {
  return String(text || "").replace(/^\uFEFF/, "").trim();
}

function isPrefixMatch(candidateStem: string, targetStem: string): boolean {
  if (!candidateStem || !targetStem) return false;
  if (!candidateStem.startsWith(targetStem)) return false;
  if (candidateStem.length === targetStem.length) return false;
  return SEPARATOR_RE.test(candidateStem.slice(targetStem.length, targetStem.length + 1));
}

interface MatchScore {
  tier: number; // smaller is better (1=rawStem exact, 2=noTagsStem exact, 3=cleanStem exact, 4=prefix+sep)
  length: number; // longer matched stem wins within the same tier
}

function scoreStemMatch(
  candidateStem: string,
  target: { rawStem: string; noTagsStem: string; cleanStem: string },
  allowPrefix: boolean,
): MatchScore | null {
  if (!candidateStem) return null;
  if (target.rawStem && candidateStem === target.rawStem) {
    return { tier: 1, length: target.rawStem.length };
  }
  if (target.noTagsStem && candidateStem === target.noTagsStem) {
    return { tier: 2, length: target.noTagsStem.length };
  }
  if (target.cleanStem && candidateStem === target.cleanStem) {
    return { tier: 3, length: target.cleanStem.length };
  }
  if (!allowPrefix) return null;

  let bestLen = 0;
  for (const s of [target.rawStem, target.noTagsStem, target.cleanStem]) {
    if (s && isPrefixMatch(candidateStem, s) && s.length > bestLen) {
      bestLen = s.length;
    }
  }
  if (bestLen > 0) {
    return { tier: 4, length: bestLen };
  }
  return null;
}

function compareScores(a: MatchScore, b: MatchScore): number {
  if (a.tier !== b.tier) return a.tier - b.tier;
  return b.length - a.length;
}

function findUniqueWinner<T>(
  candidateStem: string,
  targets: Array<{ item: T; rawStem: string; noTagsStem: string; cleanStem: string }>,
  allowPrefix: boolean,
): { kind: "unique"; item: T } | { kind: "ambiguous" } | { kind: "none" } {
  let bestScore: MatchScore | null = null;
  let winners: T[] = [];

  for (const t of targets) {
    const score = scoreStemMatch(candidateStem, t, allowPrefix);
    if (!score) continue;
    if (!bestScore) {
      bestScore = score;
      winners = [t.item];
      continue;
    }
    const cmp = compareScores(score, bestScore);
    if (cmp < 0) {
      bestScore = score;
      winners = [t.item];
    } else if (cmp === 0) {
      winners.push(t.item);
    }
  }

  if (winners.length === 1) return { kind: "unique", item: winners[0] };
  if (winners.length > 1) return { kind: "ambiguous" };
  return { kind: "none" };
}

function buildSlottedCovers(assignedImages: BatchImageInput[]): {
  coverMap: Partial<Record<CoverRatioSlot, string>>;
  coverNameMap: Partial<Record<CoverRatioSlot, string>>;
  coverPreviewMap: Partial<Record<CoverRatioSlot, string>>;
  primaryCoverPath: string;
  primaryCoverName: string;
  primaryCoverPreviewUrl?: string;
  coverSlotConflicts: Partial<Record<CoverRatioSlot, CoverCandidateRef[]>>;
  coverRatioHints: string[];
  matchedCount: number;
} {
  const coverMap: Partial<Record<CoverRatioSlot, string>> = {};
  const coverNameMap: Partial<Record<CoverRatioSlot, string>> = {};
  const coverPreviewMap: Partial<Record<CoverRatioSlot, string>> = {};
  const coverSlotConflicts: Partial<Record<CoverRatioSlot, CoverCandidateRef[]>> = {};
  const coverRatioHints: string[] = [];

  const buckets: Partial<Record<CoverRatioSlot, Array<{ img: BatchImageInput; slot: CoverRatioSlot | null }>>> = {};

  for (const img of assignedImages) {
    const detectedRatio = img.coverRatio ?? classifyCoverRatio(img.width, img.height);
    const filenameHint = detectFilenameRatioHint(img.filename);

    if (detectedRatio !== null) {
      if (filenameHint && filenameHint !== detectedRatio) {
        coverRatioHints.push(
          `「${img.filename}」文件名标注为 ${filenameHint}，实际尺寸为 ${detectedRatio}，已按实际尺寸归类`,
        );
      }
      buckets[detectedRatio] = [...(buckets[detectedRatio] ?? []), { img, slot: detectedRatio }];
    } else {
      // Unknown dimensions: never silently commit as a confirmed 16:9 cover.
      // Surface as a manual candidate in the hinted slot (or 16:9) so the user confirms it.
      const fallbackBucket: CoverRatioSlot = filenameHint ?? "16:9";
      coverRatioHints.push(`「${img.filename}」无法读取尺寸，已放入 ${fallbackBucket} 候选列表待确认`);
      coverSlotConflicts[fallbackBucket] = [
        ...(coverSlotConflicts[fallbackBucket] ?? []),
        { path: img.path, name: img.filename, previewUrl: img.previewUrl, ratio: null },
      ];
    }
  }

  let matchedCount = 0;
  for (const slot of SLOT_PRIORITY) {
    const bucket = buckets[slot];
    if (!bucket || bucket.length === 0) continue;
    const existingUnknown = coverSlotConflicts[slot] ?? [];

    if (bucket.length === 1 && existingUnknown.length === 0) {
      const chosen = bucket[0].img;
      coverMap[slot] = chosen.path;
      coverNameMap[slot] = chosen.filename;
      if (chosen.previewUrl) coverPreviewMap[slot] = chosen.previewUrl;
      matchedCount += 1;
    } else {
      const refs: CoverCandidateRef[] = [
        ...bucket.map(({ img }) => ({
          path: img.path,
          name: img.filename,
          previewUrl: img.previewUrl,
          ratio: slot,
        })),
        ...existingUnknown,
      ];
      coverSlotConflicts[slot] = refs;
    }
  }

  let primaryCoverPath = "";
  let primaryCoverName = "";
  let primaryCoverPreviewUrl: string | undefined;
  for (const slot of SLOT_PRIORITY) {
    if (coverMap[slot]) {
      primaryCoverPath = coverMap[slot]!;
      primaryCoverName = coverNameMap[slot] || primaryCoverPath.split(/[\\/]/).pop() || "";
      primaryCoverPreviewUrl = coverPreviewMap[slot];
      break;
    }
  }

  return {
    coverMap,
    coverNameMap,
    coverPreviewMap,
    primaryCoverPath,
    primaryCoverName,
    primaryCoverPreviewUrl,
    coverSlotConflicts,
    coverRatioHints,
    matchedCount,
  };
}

export function matchBatchMedia({
  videos,
  images,
  captions,
  autoSmartFill,
}: {
  videos: BatchVideoInput[];
  images: BatchImageInput[];
  captions: BatchCaptionInput[];
  autoSmartFill: boolean;
}): BatchMatchOutput {
  const orderedVideos = [...videos].sort((a, b) => naturalComparePaths(a.sortKey, b.sortKey));

  if (!autoSmartFill) {
    return {
      orderedResults: orderedVideos.map((v) => ({
        videoId: v.id,
        title: "",
        rawTitleWithPrefix: "",
        strippedPrefix: "",
        titleSource: "none",
        tags: [],
        tagsSource: "none",
        description: "",
        coverMap: {},
        coverNameMap: {},
        coverPreviewMap: {},
        primaryCoverPath: "",
        primaryCoverName: "",
        coverSlotConflicts: {},
        coverRatioHints: [],
      })),
      strippedPrefixCount: 0,
      matchedCoverCount: 0,
      matchedCaptionCount: 0,
      slotConflictRowCount: 0,
      ambiguousImageNames: [],
    };
  }

  // Group assets strictly by normalized immediate directory.
  const videosByDir = new Map<string, BatchVideoInput[]>();
  const imagesByDir = new Map<string, BatchImageInput[]>();
  const captionsByDir = new Map<string, BatchCaptionInput[]>();

  for (const v of orderedVideos) {
    videosByDir.set(v.dir, [...(videosByDir.get(v.dir) ?? []), v]);
  }
  for (const img of images) {
    imagesByDir.set(img.dir, [...(imagesByDir.get(img.dir) ?? []), img]);
  }
  for (const cap of captions) {
    const cleaned = stripBomAndTrim(cap.text);
    if (!cleaned) continue;
    captionsByDir.set(cap.dir, [...(captionsByDir.get(cap.dir) ?? []), { ...cap, text: cleaned }]);
  }

  const resultsById = new Map<string, MatchedBatchVideoResult>();
  const ambiguousImageNames: string[] = [];
  let strippedPrefixCount = 0;
  let matchedCoverCount = 0;
  let matchedCaptionCount = 0;
  let slotConflictRowCount = 0;

  for (const [dir, dirVideos] of videosByDir.entries()) {
    const dirImages = imagesByDir.get(dir) ?? [];
    const dirCaptions = captionsByDir.get(dir) ?? [];
    const isSingleVideoDir = dirVideos.length === 1;

    const preparedVideos = dirVideos.map((v) => {
      const parts = parseFilenameParts(v.filename || v.suggestedTitle);
      return {
        item: v,
        parts,
        rawStem: parts.rawStem.toLowerCase(),
        noTagsStem: parts.noTagsStem.toLowerCase(),
        cleanStem: parts.cleanStem.toLowerCase(),
      };
    });

    // Assign images to videos within this directory
    const imagesByVideoId = new Map<string, BatchImageInput[]>();
    if (isSingleVideoDir) {
      const pv = preparedVideos[0];
      const tier1: BatchImageInput[] = [];
      const tier2: BatchImageInput[] = [];

      for (const img of dirImages) {
        const imgStem = parseFilenameParts(img.filename).rawStem.toLowerCase();
        const stemMatched = scoreStemMatch(imgStem, pv, true) !== null;
        const isIgnored = IGNORED_IMAGE_STEMS.test(imgStem);
        const exactVideoStem =
          imgStem === pv.rawStem || imgStem === pv.noTagsStem || imgStem === pv.cleanStem;

        if (exactVideoStem || (!isIgnored && (stemMatched || EXPLICIT_COVER_KEYWORDS.test(imgStem)))) {
          tier1.push(img);
        } else if (!isIgnored) {
          tier2.push(img);
        }
      }

      if (tier1.length === 0) {
        imagesByVideoId.set(pv.item.id, tier2);
      } else {
        // Always keep explicit/stem-matched images (tier1), and allow non-ignored tier2 images
        // to fill aspect-ratio slots that tier1 did not cover (e.g. "方横.png" for 4:3 alongside
        // "横版A.jpg" / "竖版.jpg"), without introducing conflicts into already-covered slots.
        const claimedSlots = new Set<CoverRatioSlot>();
        for (const img of tier1) {
          const r = img.coverRatio ?? classifyCoverRatio(img.width, img.height);
          if (r) claimedSlots.add(r);
        }
        const extraFromTier2 = tier2.filter((img) => {
          const r = img.coverRatio ?? classifyCoverRatio(img.width, img.height);
          return r !== null && !claimedSlots.has(r);
        });
        imagesByVideoId.set(pv.item.id, [...tier1, ...extraFromTier2]);
      }
    } else {
      for (const img of dirImages) {
        const imgStem = parseFilenameParts(img.filename).rawStem.toLowerCase();
        const winner = findUniqueWinner(imgStem, preparedVideos, true);
        if (winner.kind === "unique") {
          imagesByVideoId.set(winner.item.id, [
            ...(imagesByVideoId.get(winner.item.id) ?? []),
            img,
          ]);
        } else if (winner.kind === "ambiguous") {
          ambiguousImageNames.push(img.filename);
        }
      }
    }

    // Assign captions to videos within this directory
    const captionByVideoId = new Map<string, string>();
    if (isSingleVideoDir) {
      const pv = preparedVideos[0];
      const tier1: BatchCaptionInput[] = [];
      const tier2: BatchCaptionInput[] = [];
      const tier3: BatchCaptionInput[] = [];

      for (const cap of dirCaptions) {
        const capStem = parseFilenameParts(cap.filename).rawStem.toLowerCase();
        const exactMatch = scoreStemMatch(capStem, pv, false) !== null;
        if (exactMatch) {
          tier1.push(cap);
        } else if (IGNORED_CAPTION_STEMS.test(capStem)) {
          continue;
        } else if (EXPLICIT_CAPTION_STEMS.has(capStem)) {
          tier2.push(cap);
        } else {
          tier3.push(cap);
        }
      }

      const winningTier = tier1.length > 0 ? tier1 : tier2.length > 0 ? tier2 : tier3;
      if (winningTier.length === 1) {
        captionByVideoId.set(pv.item.id, winningTier[0].text);
      }
    } else {
      const candidatesByVideo = new Map<string, BatchCaptionInput[]>();
      for (const cap of dirCaptions) {
        const capStem = parseFilenameParts(cap.filename).rawStem.toLowerCase();
        const winner = findUniqueWinner(capStem, preparedVideos, false);
        if (winner.kind === "unique") {
          candidatesByVideo.set(winner.item.id, [
            ...(candidatesByVideo.get(winner.item.id) ?? []),
            cap,
          ]);
        }
      }
      for (const [vid, caps] of candidatesByVideo.entries()) {
        if (caps.length === 1) {
          captionByVideoId.set(vid, caps[0].text);
        }
      }
    }

    // Resolve title, tags, covers, and caption for each video in this directory
    for (const pv of preparedVideos) {
      const v = pv.item;
      const folderParts = v.folderName.trim() ? parseFilenameParts(v.folderName.trim()) : null;
      const usableFolder =
        isSingleVideoDir &&
        folderParts !== null &&
        folderParts.cleanStem.trim() !== "" &&
        !GENERIC_FOLDER_NAMES.has(folderParts.cleanStem.toLowerCase());

      const isGenericVideo = GENERIC_VIDEO_STEMS.has(pv.cleanStem);

      let title = pv.parts.title;
      let rawTitleWithPrefix = pv.parts.rawTitleWithPrefix;
      let strippedPrefix = pv.parts.strippedPrefix;
      let titleSource: "filename" | "folder" | "none" = "filename";

      if (isGenericVideo && usableFolder && folderParts?.title) {
        title = folderParts.title;
        rawTitleWithPrefix = folderParts.rawTitleWithPrefix;
        strippedPrefix = folderParts.strippedPrefix;
        titleSource = "folder";
      }

      if (strippedPrefix) {
        strippedPrefixCount += 1;
      }

      let tags = pv.parts.tags;
      let tagsSource: "filename" | "folder" | "none" = tags.length > 0 ? "filename" : "none";
      if (
        tags.length === 0 &&
        usableFolder &&
        folderParts &&
        folderParts.tags.length > 0 &&
        (isGenericVideo || pv.cleanStem === folderParts.cleanStem.toLowerCase())
      ) {
        tags = folderParts.tags;
        tagsSource = "folder";
      }

      const slotted = buildSlottedCovers(imagesByVideoId.get(v.id) ?? []);
      matchedCoverCount += slotted.matchedCount;
      if (Object.keys(slotted.coverSlotConflicts).length > 0) {
        slotConflictRowCount += 1;
      }

      const description = captionByVideoId.get(v.id) ?? "";
      if (description) matchedCaptionCount += 1;

      resultsById.set(v.id, {
        videoId: v.id,
        title,
        rawTitleWithPrefix,
        strippedPrefix,
        titleSource,
        tags,
        tagsSource,
        description,
        coverMap: slotted.coverMap,
        coverNameMap: slotted.coverNameMap,
        coverPreviewMap: slotted.coverPreviewMap,
        primaryCoverPath: slotted.primaryCoverPath,
        primaryCoverName: slotted.primaryCoverName,
        primaryCoverPreviewUrl: slotted.primaryCoverPreviewUrl,
        coverSlotConflicts: slotted.coverSlotConflicts,
        coverRatioHints: slotted.coverRatioHints,
      });
    }
  }

  return {
    orderedResults: orderedVideos.map((v) => resultsById.get(v.id)!),
    strippedPrefixCount,
    matchedCoverCount,
    matchedCaptionCount,
    slotConflictRowCount,
    ambiguousImageNames,
  };
}

/**
 * Strict bulk cover matcher for the toolbar "批量匹配封面图" action.
 * Never falls back to overwriting all selected rows when an image has no unique match.
 */
export function matchBulkCoversToRows(
  images: BatchImageInput[],
  rows: BulkCoverRowRef[],
): BulkCoverMatchOutput {
  const targets = rows.map((r) => {
    const fnParts = parseFilenameParts(r.filename);
    const titleLower = r.title.trim().toLowerCase();
    return {
      item: r,
      rawStem: fnParts.rawStem.toLowerCase(),
      noTagsStem: fnParts.noTagsStem.toLowerCase(),
      cleanStem: fnParts.cleanStem.toLowerCase() || titleLower,
    };
  });

  const assignments: Array<{ rowId: string; ratio: CoverRatioSlot; image: BatchImageInput }> = [];
  const unmatchedNames: string[] = [];
  const ambiguousNames: string[] = [];

  for (const img of images) {
    const imgStem = parseFilenameParts(img.filename).rawStem.toLowerCase();
    const winner = findUniqueWinner(imgStem, targets, true);

    if (winner.kind === "none") {
      unmatchedNames.push(img.filename);
      continue;
    }
    if (winner.kind === "ambiguous") {
      ambiguousNames.push(img.filename);
      continue;
    }

    const ratio: CoverRatioSlot =
      img.coverRatio ??
      classifyCoverRatio(img.width, img.height) ??
      detectFilenameRatioHint(img.filename) ??
      "16:9";

    assignments.push({
      rowId: winner.item.rowId,
      ratio,
      image: img,
    });
  }

  return { assignments, unmatchedNames, ambiguousNames };
}
