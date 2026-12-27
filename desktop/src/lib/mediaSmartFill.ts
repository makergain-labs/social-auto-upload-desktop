/** Helpers for smart filename parsing (#-separated tags), folder expansion, and auto-fill toggle. */

export const AUTO_SMART_FILL_STORAGE_KEY = "sadou_auto_smart_fill_v1";
const LEGACY_AUTO_SMART_FILL_STORAGE_KEY = "sau_desktop_auto_smart_fill_v1";

const KNOWN_EXT_RE = /\.(mp4|mov|m4v|mkv|webm|avi|jpg|jpeg|png|webp|md|markdown|txt|html|htm)$/i;
const SORT_PREFIX_RE = /^(\d{1,3}_+)(.+)$/;

export function readAutoSmartFillSetting(): boolean {
  try {
    const raw =
      localStorage.getItem(AUTO_SMART_FILL_STORAGE_KEY) ??
      localStorage.getItem(LEGACY_AUTO_SMART_FILL_STORAGE_KEY);
    if (raw === "0" || raw === "false") return false;
    return true;
  } catch {
    return true;
  }
}

export function writeAutoSmartFillSetting(enabled: boolean): void {
  try {
    localStorage.setItem(AUTO_SMART_FILL_STORAGE_KEY, enabled ? "1" : "0");
  } catch {
    // ignore storage errors
  }
}

export interface ParsedFilenameParts {
  rawStem: string;
  noTagsStem: string;
  cleanStem: string;
  strippedPrefix: string;
  rawTitleWithPrefix: string;
  title: string;
  tags: string[];
}

function isAsciiLetter(ch: string): boolean {
  return (ch >= "A" && ch <= "Z") || (ch >= "a" && ch <= "z");
}

function isTagStopChar(ch: string): boolean {
  return /[\s#,，。;；]/.test(ch);
}

/**
 * Parse a video/article/folder name like "01_C# 入门教程 #编程 #开发.mp4".
 * - Normalizes full-width '＃' to '#'.
 * - Protects tokens like "C# 入门教程" where '#' is followed by whitespace or punctuation.
 * - Preserves untruncated `noTagsStem` and `cleanStem` for accurate media matching.
 * - Conservatively strips leading 1–3 digit + underscore sort prefixes (e.g. "01_", "003_").
 *   Does NOT strip 4-digit years ("2026_年度总结"), hyphens ("01-"), or titles like "01期 ".
 */
export function parseFilenameParts(filenameOrStem: string): ParsedFilenameParts {
  const raw = String(filenameOrStem || "").trim();
  const base = raw.split(/[\\/]/).pop() ?? raw;
  const rawStem = base.replace(KNOWN_EXT_RE, "").trim();
  const normalized = rawStem.replace(/＃/g, "#");

  // Locate valid tag '#' positions using a clear char-by-char scan.
  const tagMarkers: number[] = [];
  for (let i = 0; i < normalized.length; i += 1) {
    if (normalized[i] !== "#") continue;
    const next = normalized[i + 1];
    if (!next || isTagStopChar(next)) continue;
    const prev = normalized[i - 1];
    // Protect inline ASCII tokens like "C#教程" if preceded by an ASCII letter with no separator,
    // while still allowing "环湖骑行#骑行" (CJK before '#'), "#纯标签", " #tag", and "##tag".
    if (prev && isAsciiLetter(prev)) continue;
    tagMarkers.push(i);
  }

  let noTagsStem = rawStem;
  const tags: string[] = [];
  const seen = new Set<string>();

  if (tagMarkers.length > 0) {
    const firstMarker = tagMarkers[0];
    noTagsStem = normalized
      .slice(0, firstMarker)
      .trim()
      .replace(/[,，;；]+$/, "")
      .trim();

    for (let idx = 0; idx < tagMarkers.length; idx += 1) {
      const start = tagMarkers[idx] + 1;
      const end = idx + 1 < tagMarkers.length ? tagMarkers[idx + 1] : normalized.length;
      const seg = normalized
        .slice(start, end)
        .trim()
        .replace(/[,，。;；]+$/g, "")
        .trim();
      if (!seg || seen.has(seg)) continue;
      seen.add(seg);
      tags.push(seg);
    }
  }

  let strippedPrefix = "";
  let cleanStem = noTagsStem;
  const prefixMatch = noTagsStem.match(SORT_PREFIX_RE);
  if (prefixMatch && prefixMatch[2].trim()) {
    strippedPrefix = prefixMatch[1];
    cleanStem = prefixMatch[2].trim();
  }

  // "_" stands for a space in file names, and some platforms reject it in titles.
  const asTitle = (stem: string) =>
    (stem || tags.join(" ") || rawStem).replace(/[\s_]+/g, " ").trim().slice(0, 80);
  const rawTitleWithPrefix = asTitle(noTagsStem);
  const title = asTitle(cleanStem);

  return {
    rawStem,
    noTagsStem,
    cleanStem,
    strippedPrefix,
    rawTitleWithPrefix,
    title,
    tags,
  };
}

/**
 * Parse a video/article filename like "我的视频 #AI #效率工具.mp4" into title + deduplicated tags.
 * Full-width '＃' is normalized to '#'. When no valid tag '#' is present, returns { title: stem, tags: [] }.
 * Preserves sort prefixes (e.g. "01_") for single-post compatibility while gaining C# protection.
 */
export function parseTitleAndTagsFromFilename(filenameOrStem: string): {
  title: string;
  tags: string[];
} {
  const parts = parseFilenameParts(filenameOrStem);
  return {
    title: parts.rawTitleWithPrefix || parts.title,
    tags: parts.tags,
  };
}

/**
 * Classify image dimensions into standard cover slots.
 * Returns null when dimensions are unknown so callers never silently assume 16:9.
 */
export function classifyCoverRatio(width?: number, height?: number): "16:9" | "4:3" | "3:4" | null {
  if (!width || !height || width <= 0 || height <= 0) return null;
  const ratio = width / height;
  if (ratio >= 1.55) return "16:9";
  if (ratio >= 1.1) return "4:3";
  return "3:4";
}

/**
 * Detect explicit aspect ratio hints inside a cover filename (used ONLY to warn on mismatches).
 */
export function detectFilenameRatioHint(filename: string): "16:9" | "4:3" | "3:4" | null {
  const lower = String(filename || "").toLowerCase();
  if (/(^|[^0-9])(4\s*[x×\-_]\s*3)([^0-9]|$)/i.test(lower)) return "4:3";
  if (/(^|[^0-9])(3\s*[x×\-_]\s*4|9\s*[x×\-_]\s*16)([^0-9]|$)/i.test(lower) || /竖版|portrait|vertical/.test(lower)) {
    return "3:4";
  }
  if (/(^|[^0-9])(16\s*[x×\-_]\s*9)([^0-9]|$)/i.test(lower) || /横版|landscape/.test(lower)) {
    return "16:9";
  }
  return null;
}

/** Natural numeric comparison so "01_a", "02_b", "10_c" sort in human order. */
export function naturalComparePaths(a: string, b: string): number {
  return a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" });
}

type WebkitEntryLike = {
  isFile?: boolean;
  isDirectory?: boolean;
  name?: string;
  file?: (cb: (f: File) => void, err?: (e: unknown) => void) => void;
  createReader?: () => {
    readEntries: (cb: (entries: WebkitEntryLike[]) => void, err?: (e: unknown) => void) => void;
  };
};

async function readEntryFiles(entry: WebkitEntryLike): Promise<File[]> {
  if (!entry || (entry.name && entry.name.startsWith("."))) return [];
  if (entry.isFile && typeof entry.file === "function") {
    return new Promise((resolve) => {
      entry.file!(
        (file) => resolve([file]),
        () => resolve([]),
      );
    });
  }
  if (entry.isDirectory && typeof entry.createReader === "function") {
    const reader = entry.createReader();
    const allEntries: WebkitEntryLike[] = [];
    while (true) {
      const batch = await new Promise<WebkitEntryLike[]>((resolve) => {
        reader.readEntries(
          (entries) => resolve(entries || []),
          () => resolve([]),
        );
      });
      if (batch.length === 0) break;
      allEntries.push(...batch);
    }
    const collected: File[] = [];
    for (const child of allEntries) {
      const nested = await readEntryFiles(child);
      collected.push(...nested);
    }
    return collected;
  }
  return [];
}

/**
 * Recursively extract files from a browser DataTransfer (supporting dropped folders via webkitGetAsEntry).
 */
export async function extractFilesFromDataTransfer(
  dt: DataTransfer,
): Promise<{ files: File[]; hadDirectory: boolean }> {
  const items = Array.from(dt.items ?? []);
  const entries: WebkitEntryLike[] = [];
  let hadDirectory = false;

  for (const item of items) {
    const getEntry = (item as DataTransferItem & { webkitGetAsEntry?: () => WebkitEntryLike | null })
      .webkitGetAsEntry;
    if (typeof getEntry === "function") {
      const entry = getEntry.call(item);
      if (entry) {
        if (entry.isDirectory) hadDirectory = true;
        entries.push(entry);
      }
    }
  }

  if (entries.length > 0 && hadDirectory) {
    const files: File[] = [];
    for (const entry of entries) {
      const extracted = await readEntryFiles(entry);
      files.push(...extracted);
    }
    return { files, hadDirectory: true };
  }

  return { files: Array.from(dt.files ?? []), hadDirectory };
}
