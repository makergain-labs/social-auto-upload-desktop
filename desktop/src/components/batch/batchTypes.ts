import type { CoverRatioSlot } from "@/lib/batchMediaMatcher";
import { PLATFORM_CATALOG, type ContentType, type PreflightResult } from "@/lib/api";

export const BATCH_AUTOSAVE_KEY = "sadou_batch_autosave_v1";
export const LEGACY_BATCH_AUTOSAVE_KEY = "sau_desktop_batch_autosave_v1";
export const BATCH_AUTOSAVE_KV_KEY = "batch_publish_autosave";

export const PLATFORM_SUPPORTED_MAP: Record<string, ContentType[]> = Object.fromEntries(
  PLATFORM_CATALOG.map((p) => [p.key, p.supportedContentTypes]),
);

export function supportsVideo(platform: string): boolean {
  const list = PLATFORM_SUPPORTED_MAP[platform];
  return list ? list.includes("video") : true;
}

export interface BatchRow {
  rowId: string;
  selected: boolean;
  videoPath: string;
  videoSha: string;
  filename: string;
  sizeBytes?: number;
  width?: number;
  height?: number;
  durationSec?: number;
  videoThumbUrl?: string;
  title: string;
  description: string;
  tags: string;
  category: string;
  originality?: string;
  creationStatement?: string;
  coverPath: string;
  coverName: string;
  coverPreviewUrl?: string;
  coverMap?: Partial<Record<"16:9" | "4:3" | "3:4" | "default", string>>;
  coverNameMap?: Partial<Record<CoverRatioSlot, string>>;
  coverPreviewMap?: Partial<Record<CoverRatioSlot, string>>;
  coverSlotConflicts?: Partial<
    Record<CoverRatioSlot, Array<{ path: string; name: string; previewUrl?: string; ratio?: CoverRatioSlot | null }>>
  >;
  coverRatioHints?: string[];
  coverCandidates?: Array<{ path: string; name: string; previewUrl?: string }>;
  titleSource?: "filename" | "folder" | "manual";
  tagsSource?: "filename" | "folder" | "manual";
  rawTitleWithPrefix?: string;
  accountIds: string[];
  groupIds: string[];
  scheduledAt: string | null;
  executionMode: "dry_run" | "live";
  timingMode: "immediate" | "scheduled";
  aiDeclaration: boolean;
  rowErrors: string[];
  fileMissing?: boolean;
  preflight: PreflightResult | null;
}

export function hydrateBatchRowModes(raw: Partial<BatchRow> & { publishAction?: string }): {
  executionMode: "dry_run" | "live";
  timingMode: "immediate" | "scheduled";
} {
  if (raw.executionMode && raw.timingMode) {
    return { executionMode: raw.executionMode, timingMode: raw.timingMode };
  }
  if (raw.publishAction === "dry_run") {
    return { executionMode: "dry_run", timingMode: raw.scheduledAt ? "scheduled" : "immediate" };
  }
  if (raw.publishAction === "scheduled") {
    return { executionMode: "live", timingMode: "scheduled" };
  }
  return { executionMode: "live", timingMode: "immediate" };
}

export const CSV_TEMPLATE = [
  "video_path,title,description,tags,group_name,scheduled_at,cover_path",
  '/path/to/video01.mp4,环湖骑行路线攻略,周末环湖路线与装备分享,"骑行,户外",主号组,2026-12-21 18:00,/path/to/video01.jpg',
  '/path/to/video02.mp4,雨天装备测评,雨衣与防水包实测,"装备,骑行",主号组,2026-12-22 12:00,/path/to/video02.jpg',
].join("\n");

export const COVER_SLOTS_ORDER: CoverRatioSlot[] = ["16:9", "4:3", "3:4"];

export function lastPathSegment(dirPath: string): string {
  const norm = dirPath.replace(/\\/g, "/").replace(/\/+$/, "");
  if (!norm) return "";
  const idx = norm.lastIndexOf("/");
  return idx >= 0 ? norm.slice(idx + 1) : norm;
}

export function pickPrimaryCoverFromMap(
  coverMap?: Partial<Record<"16:9" | "4:3" | "3:4" | "default", string>>,
  coverNameMap?: Partial<Record<CoverRatioSlot, string>>,
  coverPreviewMap?: Partial<Record<CoverRatioSlot, string>>,
): { path: string; name: string; previewUrl?: string } {
  if (!coverMap) return { path: "", name: "" };
  for (const slot of COVER_SLOTS_ORDER) {
    const p = coverMap[slot];
    if (p) {
      return {
        path: p,
        name: coverNameMap?.[slot] || p.split(/[\\/]/).pop() || p,
        previewUrl: coverPreviewMap?.[slot],
      };
    }
  }
  if (coverMap.default) {
    return {
      path: coverMap.default,
      name: coverMap.default.split(/[\\/]/).pop() || coverMap.default,
    };
  }
  return { path: "", name: "" };
}

export function formatImportNotice(params: {
  videoCount: number;
  matchedCoverCount: number;
  matchedCaptionCount: number;
  strippedPrefixCount: number;
  slotConflictRowCount: number;
  ambiguousImageNames: string[];
  autoSmartFill: boolean;
}): string {
  if (!params.autoSmartFill) {
    return `已导入 ${params.videoCount} 个视频（已关闭「自动识别填写」，标题/封面/简介可手动填写）`;
  }
  const details: string[] = [];
  if (params.matchedCoverCount > 0) details.push(`匹配 ${params.matchedCoverCount} 张封面`);
  if (params.matchedCaptionCount > 0) details.push(`匹配 ${params.matchedCaptionCount} 篇简介`);
  if (params.strippedPrefixCount > 0) details.push(`已去掉 ${params.strippedPrefixCount} 个标题排序序号`);
  let msg = `已导入 ${params.videoCount} 个视频`;
  if (details.length > 0) msg += `（${details.join("，")}）`;
  if (params.slotConflictRowCount > 0) {
    msg += `；其中 ${params.slotConflictRowCount} 篇有同比例候选封面，请在右侧面板点选`;
  }
  if (params.ambiguousImageNames.length > 0) {
    msg += `；有 ${params.ambiguousImageNames.length} 张封面无法唯一归属已跳过（${params.ambiguousImageNames.slice(0, 3).join("、")}）`;
  }
  return msg;
}

export function formatDuration(sec?: number): string | null {
  if (!sec || !Number.isFinite(sec) || sec <= 0) return null;
  const total = Math.round(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function formatBytes(bytes?: number): string | null {
  if (!bytes || bytes <= 0) return null;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function parseCsvLines(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let inQuotes = false;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    const next = text[i + 1];
    if (ch === '"' && inQuotes && next === '"') {
      field += '"';
      i += 1;
    } else if (ch === '"') {
      inQuotes = !inQuotes;
    } else if (ch === "," && !inQuotes) {
      row.push(field.trim());
      field = "";
    } else if ((ch === "\n" || ch === "\r") && !inQuotes) {
      if (ch === "\r" && next === "\n") i += 1;
      row.push(field.trim());
      if (row.some((c) => c.length > 0)) rows.push(row);
      row = [];
      field = "";
    } else {
      field += ch;
    }
  }
  if (field.length > 0 || row.length > 0) {
    row.push(field.trim());
    if (row.some((c) => c.length > 0)) rows.push(row);
  }
  return rows;
}

export function extractVideoMetaFromFile(
  file: File,
): Promise<{ thumbUrl?: string; durationSec?: number; width?: number; height?: number }> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.preload = "metadata";
    let settled = false;
    const finish = (res: { thumbUrl?: string; durationSec?: number; width?: number; height?: number }) => {
      if (settled) return;
      settled = true;
      video.src = "";
      URL.revokeObjectURL(url);
      resolve(res);
    };
    const timer = window.setTimeout(() => finish({}), 3000);
    video.onloadedmetadata = () => {
      const durationSec =
        Number.isFinite(video.duration) && video.duration > 0 ? Math.round(video.duration * 100) / 100 : undefined;
      const width = video.videoWidth || undefined;
      const height = video.videoHeight || undefined;
      video.currentTime = Math.min(0.4, (video.duration || 0) / 2);
      video.onseeked = () => {
        window.clearTimeout(timer);
        try {
          if (video.videoWidth > 0 && video.videoHeight > 0) {
            const canvas = document.createElement("canvas");
            const scale = Math.min(1, 320 / video.videoWidth);
            canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
            canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
            const ctx = canvas.getContext("2d");
            if (ctx) {
              ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
              const thumbUrl = canvas.toDataURL("image/jpeg", 0.78);
              finish({ thumbUrl, durationSec, width, height });
              return;
            }
          }
        } catch {
          // ignore canvas errors
        }
        finish({ durationSec, width, height });
      };
    };
    video.onerror = () => {
      window.clearTimeout(timer);
      finish({});
    };
    video.src = url;
  });
}

type RowTiming = Pick<BatchRow, "timingMode" | "scheduledAt">;

/** The post already has a publish time that can still be kept; a missed one has to be planned again. */
export const hasUsableTime = (row: RowTiming): boolean =>
  row.timingMode === "scheduled" && getRowScheduleError(row) === null;

export function getRowScheduleError(row: RowTiming): string | null {
  if (row.timingMode !== "scheduled") return null;
  if (!row.scheduledAt || !row.scheduledAt.trim()) {
    return "定时发布必须设置有效的未来时间";
  }
  const t = new Date(row.scheduledAt).getTime();
  if (Number.isNaN(t)) return "定时发布时间格式无效";
  if (t <= Date.now()) return "定时发布时间必须晚于当前时间";
  return null;
}

export function serializeRowsForStorage(rows: BatchRow[]) {
  return rows.map((r) => ({
    rowId: r.rowId,
    selected: r.selected,
    videoPath: r.videoPath,
    videoSha: r.videoSha,
    filename: r.filename,
    sizeBytes: r.sizeBytes,
    width: r.width,
    height: r.height,
    durationSec: r.durationSec,
    title: r.title,
    description: r.description,
    tags: r.tags,
    category: r.category,
    originality: r.originality,
    creationStatement: r.creationStatement,
    coverPath: r.coverPath,
    coverName: r.coverName,
    coverMap: r.coverMap,
    coverNameMap: r.coverNameMap,
    coverSlotConflicts: r.coverSlotConflicts
      ? Object.fromEntries(
          Object.entries(r.coverSlotConflicts).map(([slot, list]) => [
            slot,
            (list ?? []).map(({ path, name, ratio }) => ({ path, name, ratio })),
          ]),
        )
      : undefined,
    coverRatioHints: r.coverRatioHints,
    coverCandidates: r.coverCandidates?.map(({ path, name }) => ({ path, name })),
    titleSource: r.titleSource,
    tagsSource: r.tagsSource,
    rawTitleWithPrefix: r.rawTitleWithPrefix,
    accountIds: r.accountIds,
    groupIds: r.groupIds,
    scheduledAt: r.scheduledAt,
    executionMode: r.executionMode,
    timingMode: r.timingMode,
    aiDeclaration: r.aiDeclaration,
    rowErrors: r.rowErrors,
    fileMissing: r.fileMissing,
  }));
}

/** Accounts that would get several of these posts one right after the other. */
export function rushedAccounts(rows: Array<Pick<BatchRow, "accountIds">>): { accounts: number; most: number } {
  const counts = new Map<string, number>();
  for (const id of rows.flatMap((r) => r.accountIds)) counts.set(id, (counts.get(id) ?? 0) + 1);
  const rushed = [...counts.values()].filter((n) => n > 1);
  return { accounts: rushed.length, most: Math.max(0, ...rushed) };
}
