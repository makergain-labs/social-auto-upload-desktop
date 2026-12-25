import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  BookmarkPlus,
  CalendarClock,
  Check,
  CheckCircle2,
  Clock,
  Download,
  ExternalLink,
  FileSpreadsheet,
  Film,
  FolderOpen,
  ImagePlus,
  Layers,
  Loader2,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
  UploadCloud,
  X,
} from "lucide-react";
import { AccountIdentity, PlatformIcon, getGroupColor } from "@/components/PlatformIcon";
import { PlatformStatusBadge } from "@/components/PlatformStatusBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { parseTagsInput } from "@/components/composer/draftStorage";
import {
  classifyCoverRatio,
  readAutoSmartFillSetting,
  writeAutoSmartFillSetting,
} from "@/lib/mediaSmartFill";
import {
  matchBatchMedia,
  matchBulkCoversToRows,
  type BatchCaptionInput,
  type BatchImageInput,
  type BatchVideoInput,
  type CoverCandidateRef,
  type CoverRatioSlot,
} from "@/lib/batchMediaMatcher";
import { BatchNamingGuide } from "@/components/batch/BatchNamingGuide";
import { PublishTemplatesDialog } from "@/components/composer/PublishTemplatesDialog";
import { DatePicker, DateTimePicker, TimePicker } from "@/components/ui/date-time-picker";
import { fromLocalParts, toLocalParts } from "@/components/SchedulePicker";
import {
  DEFAULT_STATUS_PAGE_URL,
  buildStatusPageUrl,
  getPlatformDisabledReason,
  isPlatformSelectable,
  PLATFORM_CATALOG,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
  type ContentType,
  type MediaFileInfo,
  type PlatformLiveStatusResponse,
  type PlatformPolicyItem,
  type PreflightResult,
  type PublishTemplate,
  type TelemetryStateResponse,
} from "@/lib/api";

const BATCH_AUTOSAVE_KEY = "sadou_batch_autosave_v1";
const LEGACY_BATCH_AUTOSAVE_KEY = "sau_desktop_batch_autosave_v1";
const BATCH_AUTOSAVE_KV_KEY = "batch_publish_autosave";

const PLATFORM_SUPPORTED_MAP: Record<string, ContentType[]> = Object.fromEntries(
  PLATFORM_CATALOG.map((p) => [p.key, p.supportedContentTypes]),
);

function supportsVideo(platform: string): boolean {
  const list = PLATFORM_SUPPORTED_MAP[platform];
  return list ? list.includes("video") : true;
}

interface BatchRow {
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
  coverSlotConflicts?: Partial<Record<CoverRatioSlot, Array<{ path: string; name: string; previewUrl?: string; ratio?: CoverRatioSlot | null }>>>;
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

function hydrateBatchRowModes(raw: Partial<BatchRow> & { publishAction?: string }): {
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

const CSV_TEMPLATE = [
  "video_path,title,description,tags,group_name,scheduled_at,cover_path",
  "/path/to/video01.mp4,环湖骑行路线攻略,周末环湖路线与装备分享,\"骑行,户外\",主号组,2026-12-21 18:00,/path/to/video01.jpg",
  "/path/to/video02.mp4,雨天装备测评,雨衣与防水包实测,\"装备,骑行\",主号组,2026-12-22 12:00,/path/to/video02.jpg",
].join("\n");

const COVER_SLOTS_ORDER: CoverRatioSlot[] = ["16:9", "4:3", "3:4"];

function fileStem(name: string): string {
  return name.replace(/\.[^.]+$/, "").toLowerCase().trim();
}

function lastPathSegment(dirPath: string): string {
  const norm = dirPath.replace(/\\/g, "/").replace(/\/+$/, "");
  if (!norm) return "";
  const idx = norm.lastIndexOf("/");
  return idx >= 0 ? norm.slice(idx + 1) : norm;
}

function pickPrimaryCoverFromMap(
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

function formatImportNotice(params: {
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

function formatDuration(sec?: number): string | null {
  if (!sec || !Number.isFinite(sec) || sec <= 0) return null;
  const total = Math.round(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatBytes(bytes?: number): string | null {
  if (!bytes || bytes <= 0) return null;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function parseCsvLines(text: string): string[][] {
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

function extractVideoMetaFromFile(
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
      const durationSec = Number.isFinite(video.duration) && video.duration > 0 ? Math.round(video.duration * 100) / 100 : undefined;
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

function getRowScheduleError(row: BatchRow): string | null {
  if (row.timingMode !== "scheduled") return null;
  if (!row.scheduledAt || !row.scheduledAt.trim()) {
    return "定时发布必须设置有效的未来时间";
  }
  const t = new Date(row.scheduledAt).getTime();
  if (Number.isNaN(t)) return "定时发布时间格式无效";
  if (t <= Date.now()) return "定时发布时间必须晚于当前时间";
  return null;
}

function serializeRowsForStorage(rows: BatchRow[]) {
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

export function BatchPublishView({
  groups,
  accounts,
  policies,
  templates,
  platformStatus,
  telemetryState,
  devDryRunEnabled = false,
  initialVideos,
  onConsumedInitial,
  onSubmitted,
  onRefreshTemplates,
  onRefreshDrafts,
}: {
  groups: AccountGroup[];
  accounts: Account[];
  policies: Record<string, PlatformPolicyItem>;
  templates: PublishTemplate[];
  platformStatus?: PlatformLiveStatusResponse | null;
  telemetryState?: TelemetryStateResponse | null;
  devDryRunEnabled?: boolean;
  initialVideos?: MediaFileInfo[] | null;
  onConsumedInitial?: () => void;
  onSubmitted: () => void;
  onRefreshTemplates: () => void;
  onRefreshDrafts: () => void;
}) {
  const [rows, setRows] = useState<BatchRow[]>([]);
  const [activeRowId, setActiveRowId] = useState<string | null>(null);
  const [ingesting, setIngesting] = useState(false);
  const [checking, setChecking] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [hydrated, setHydrated] = useState(false);

  // Bulk editing tool state (orthogonal execution vs timing modes)
  const [bulkExecutionMode, setBulkExecutionMode] = useState<"dry_run" | "live">("live");
  useEffect(() => {
    if (!devDryRunEnabled) {
      setBulkExecutionMode((prev) => (prev === "dry_run" ? "live" : prev));
      setRows((prev) =>
        prev.some((r) => r.executionMode === "dry_run")
          ? prev.map((r) => (r.executionMode === "dry_run" ? { ...r, executionMode: "live", preflight: null } : r))
          : prev,
      );
    }
  }, [devDryRunEnabled]);
  const [bulkTimingMode, setBulkTimingMode] = useState<"immediate" | "scheduled">("immediate");
  const [bulkAiDeclaration, setBulkAiDeclaration] = useState<"keep" | "on" | "off">("keep");
  const [bulkGroupId, setBulkGroupId] = useState("");
  const [bulkTags, setBulkTags] = useState("");
  const [bulkCategory, setBulkCategory] = useState("");
  const [expandedConfirmIds, setExpandedConfirmIds] = useState<string[]>([]);
  const csvFileInputRef = useRef<HTMLInputElement | null>(null);
  const bulkCoverInputRef = useRef<HTMLInputElement | null>(null);
  const [generatingCovers, setGeneratingCovers] = useState(false);

  // Bulk copy editor modal
  const [showBulkCopyModal, setShowBulkCopyModal] = useState(false);
  const [copyTitlePrefix, setCopyTitlePrefix] = useState("");
  const [copyTitleSuffix, setCopyTitleSuffix] = useState("");
  const [copyFindText, setCopyFindText] = useState("");
  const [copyReplaceText, setCopyReplaceText] = useState("");
  const [copyTagsMode, setCopyTagsMode] = useState<"append" | "replace">("append");
  const [copyTagsInput, setCopyTagsInput] = useState("");
  const [copyDescSuffix, setCopyDescSuffix] = useState("");

  // Modals
  const [showScheduleGen, setShowScheduleGen] = useState(false);
  const [genStartDate, setGenStartDate] = useState(() => {
    const tomorrow = new Date(Date.now() + 86400_000).toISOString();
    return toLocalParts(tomorrow).date;
  });
  const [genStartTime, setGenStartTime] = useState("12:00");
  const [genPerDay, setGenPerDay] = useState(2);
  const [genIntervalHours, setGenIntervalHours] = useState(6);
  const [showCsvModal, setShowCsvModal] = useState(false);
  const [showTemplateManager, setShowTemplateManager] = useState(false);
  const [csvText, setCsvText] = useState("");
  const [showConfirmDialog, setShowConfirmDialog] = useState(false);
  const [confirmSnapshotRows, setConfirmSnapshotRows] = useState<BatchRow[] | null>(null);
  const [showClearConfirm, setShowClearConfirm] = useState(false);
  const [lastStrippedRowIds, setLastStrippedRowIds] = useState<string[]>([]);
  const [previewCoverSlot, setPreviewCoverSlot] = useState<CoverRatioSlot | null>(null);
  const [autoSmartFill, setAutoSmartFill] = useState<boolean>(() => readAutoSmartFillSetting());
  const autoSmartFillRef = useRef(autoSmartFill);
  autoSmartFillRef.current = autoSmartFill;

  useEffect(() => {
    setPreviewCoverSlot(null);
  }, [activeRowId]);

  const filesInputRef = useRef<HTMLInputElement | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);
  const relinkRowRef = useRef<string | null>(null);
  const relinkInputRef = useRef<HTMLInputElement | null>(null);
  const rowCoverInputRef = useRef<HTMLInputElement | null>(null);
  const rowCoverTargetRef = useRef<string | null>(null);
  const rowVersionsRef = useRef<Record<string, number>>({});
  const rowsRef = useRef<BatchRow[]>(rows);
  rowsRef.current = rows;

  const bumpRowVersion = useCallback((rowId: string) => {
    rowVersionsRef.current[rowId] = (rowVersionsRef.current[rowId] ?? 0) + 1;
  }, []);

  const resolveInitialTargetsForImport = useCallback((): { accountIds: string[]; groupIds: string[] } => {
    if (!bulkGroupId) return { accountIds: [], groupIds: [] };
    const grp = groups.find((g) => g.id === bulkGroupId);
    if (!grp) return { accountIds: [], groupIds: [] };
    const excl = new Set(grp.excluded_platforms ?? []);
    const ids = grp.account_ids.filter((aid) => {
      const acc = accounts.find((a) => a.id === aid);
      return (
        acc &&
        !excl.has(acc.platform) &&
        isPlatformSelectable(acc.platform, policies) &&
        supportsVideo(acc.platform)
      );
    });
    return { accountIds: ids, groupIds: [grp.id] };
  }, [accounts, bulkGroupId, groups, policies]);

  // Fetch thumbnail preview for a saved path when none is cached
  const hydrateThumbForRow = useCallback((row: BatchRow) => {
    if (row.coverPath && !row.coverPreviewUrl) {
      void sauApi.fetchMediaBlobUrl(row.coverPath).then((url) => {
        if (!url) return;
        setRows((prev) =>
          prev.map((r) => (r.rowId === row.rowId && r.coverPath === row.coverPath ? { ...r, coverPreviewUrl: url } : r)),
        );
      });
    }
    if (row.coverMap) {
      for (const slot of COVER_SLOTS_ORDER) {
        const slotPath = row.coverMap[slot];
        if (slotPath && !row.coverPreviewMap?.[slot]) {
          void sauApi.fetchMediaBlobUrl(slotPath).then((url) => {
            if (!url) return;
            setRows((prev) =>
              prev.map((r) =>
                r.rowId === row.rowId && r.coverMap?.[slot] === slotPath
                  ? {
                      ...r,
                      coverPreviewMap: { ...(r.coverPreviewMap ?? {}), [slot]: url },
                      coverPreviewUrl: r.coverPreviewUrl || (r.coverPath === slotPath ? url : r.coverPreviewUrl),
                    }
                  : r,
              ),
            );
          });
        }
      }
    }
    if (row.coverSlotConflicts) {
      for (const slot of COVER_SLOTS_ORDER) {
        const candidates = row.coverSlotConflicts[slot];
        if (!candidates?.length) continue;
        for (const cand of candidates) {
          if (cand.previewUrl) continue;
          void sauApi.fetchMediaBlobUrl(cand.path).then((url) => {
            if (!url) return;
            setRows((prev) =>
              prev.map((r) => {
                if (r.rowId !== row.rowId) return r;
                const list = r.coverSlotConflicts?.[slot];
                if (!list) return r;
                return {
                  ...r,
                  coverSlotConflicts: {
                    ...(r.coverSlotConflicts ?? {}),
                    [slot]: list.map((item) => (item.path === cand.path ? { ...item, previewUrl: url } : item)),
                  },
                };
              }),
            );
          });
        }
      }
    }
    if (row.videoPath && !row.fileMissing && !row.videoThumbUrl) {
      void sauApi.fetchVideoThumbBlobUrl(row.videoPath).then((url) => {
        if (!url) return;
        setRows((prev) =>
          prev.map((r) => (r.rowId === row.rowId && r.videoPath === row.videoPath ? { ...r, videoThumbUrl: url } : r)),
        );
      });
    }
  }, []);

  const applySavedBatchPayload = useCallback(
    (parsed: {
      rows?: Array<BatchRow & { publishAction?: string }>;
      bulkAction?: "dry_run" | "immediate" | "scheduled";
      bulkExecutionMode?: "dry_run" | "live";
      bulkTimingMode?: "immediate" | "scheduled";
      bulkAiDeclaration?: "keep" | "on" | "off";
      bulkGroupId?: string;
      bulkTags?: string;
      bulkCategory?: string;
    }) => {
      if (Array.isArray(parsed.rows) && parsed.rows.length > 0) {
        const restored: BatchRow[] = parsed.rows.map((r) => {
          const modes = hydrateBatchRowModes(r);
          return {
            ...r,
            executionMode: devDryRunEnabled ? modes.executionMode : "live",
            timingMode: modes.timingMode,
            aiDeclaration: Boolean(r.aiDeclaration),
            rowErrors: Array.isArray(r.rowErrors) ? r.rowErrors : [],
            preflight: null,
          };
        });
        setRows(restored);
        setActiveRowId(restored[0]?.rowId ?? null);
        restored.forEach(hydrateThumbForRow);
        setNotice(`已自动恢复上次未提交的 ${restored.length} 篇批量稿件`);
      }
      if (parsed.bulkExecutionMode) {
        setBulkExecutionMode(devDryRunEnabled ? parsed.bulkExecutionMode : "live");
      } else if (parsed.bulkAction) {
        setBulkExecutionMode(devDryRunEnabled && parsed.bulkAction === "dry_run" ? "dry_run" : "live");
      }
      if (parsed.bulkTimingMode) setBulkTimingMode(parsed.bulkTimingMode);
      else if (parsed.bulkAction === "scheduled") setBulkTimingMode("scheduled");
      if (parsed.bulkAiDeclaration) setBulkAiDeclaration(parsed.bulkAiDeclaration);
      if (typeof parsed.bulkGroupId === "string") setBulkGroupId(parsed.bulkGroupId);
      if (typeof parsed.bulkTags === "string") setBulkTags(parsed.bulkTags);
      if (typeof parsed.bulkCategory === "string") setBulkCategory(parsed.bulkCategory);
    },
    [devDryRunEnabled, hydrateThumbForRow],
  );

  // Restore batch rows from localStorage immediately, with durable SQLite app_kv fallback/sync.
  const kvReadyRef = useRef(false);
  const kvTimerRef = useRef<number | null>(null);
  const didHydrateRef = useRef(false);
  useEffect(() => {
    if (didHydrateRef.current) return;
    didHydrateRef.current = true;
    let localParsed: {
      rows?: Array<BatchRow & { publishAction?: string }>;
      bulkAction?: "dry_run" | "immediate" | "scheduled";
      bulkExecutionMode?: "dry_run" | "live";
      bulkTimingMode?: "immediate" | "scheduled";
      bulkAiDeclaration?: "keep" | "on" | "off";
      bulkGroupId?: string;
      bulkTags?: string;
      bulkCategory?: string;
    } | null = null;
    try {
      const raw =
        localStorage.getItem(BATCH_AUTOSAVE_KEY) ??
        localStorage.getItem(LEGACY_BATCH_AUTOSAVE_KEY);
      if (raw) {
        localParsed = JSON.parse(raw);
        if (localParsed && typeof localParsed === "object") {
          applySavedBatchPayload(localParsed);
        }
      }
    } catch {
      localParsed = null;
    }
    setHydrated(true);
    let cancelled = false;
    void (async () => {
      try {
        const remote = await sauApi.getKv<typeof localParsed>(BATCH_AUTOSAVE_KV_KEY);
        if (cancelled) return;
        const localHasRows = Boolean(localParsed && Array.isArray(localParsed.rows) && localParsed.rows.length > 0);
        const remoteHasRows = Boolean(
          remote?.value && Array.isArray(remote.value.rows) && remote.value.rows.length > 0,
        );
        if (!localHasRows && remoteHasRows && rowsRef.current.length === 0 && remote?.value) {
          applySavedBatchPayload(remote.value);
        } else if (localHasRows && !remoteHasRows && localParsed) {
          await sauApi.setKv(BATCH_AUTOSAVE_KV_KEY, localParsed, 1).catch(() => {});
        }
      } catch {
        // ignore if daemon unavailable during mount
      } finally {
        if (!cancelled) kvReadyRef.current = true;
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [applySavedBatchPayload]);

  // Persist batch list to localStorage (instant) and SQLite app_kv (debounced, durable across WebView resets)
  useEffect(() => {
    if (!hydrated) return;
    if (kvTimerRef.current !== null) {
      window.clearTimeout(kvTimerRef.current);
      kvTimerRef.current = null;
    }
    try {
      if (rows.length === 0) {
        localStorage.removeItem(BATCH_AUTOSAVE_KEY);
        localStorage.removeItem(LEGACY_BATCH_AUTOSAVE_KEY);
        if (kvReadyRef.current) {
          void sauApi.deleteKv(BATCH_AUTOSAVE_KV_KEY).catch(() => {});
        }
      } else {
        const snapshot = {
          rows: serializeRowsForStorage(rows),
          bulkExecutionMode,
          bulkTimingMode,
          bulkAiDeclaration,
          bulkGroupId,
          bulkTags,
          bulkCategory,
        };
        localStorage.setItem(BATCH_AUTOSAVE_KEY, JSON.stringify(snapshot));
        if (kvReadyRef.current) {
          kvTimerRef.current = window.setTimeout(() => {
            void sauApi.setKv(BATCH_AUTOSAVE_KV_KEY, snapshot, 1).catch(() => {});
          }, 600);
        }
      }
    } catch {
      // ignore quota errors
    }
    return () => {
      if (kvTimerRef.current !== null) {
        window.clearTimeout(kvTimerRef.current);
        kvTimerRef.current = null;
      }
    };
  }, [bulkAiDeclaration, bulkCategory, bulkExecutionMode, bulkGroupId, bulkTags, bulkTimingMode, hydrated, rows]);

  // Append videos handed off from single-post multi-video dialog
  useEffect(() => {
    if (!hydrated || !initialVideos || initialVideos.length === 0) return;
    const initTargets = resolveInitialTargetsForImport();
    const additions: BatchRow[] = initialVideos.map((v) => ({
      rowId: `row_${Date.now()}_${Math.random().toString(16).slice(2, 7)}`,
      selected: true,
      videoPath: v.path,
      videoSha: v.sha256,
      filename: v.filename,
      sizeBytes: v.size_bytes,
      width: v.width,
      height: v.height,
      durationSec: v.duration_sec,
      title: v.suggested_title,
      description: "",
      tags: "",
      category: "",
      coverPath: "",
      coverName: "",
      accountIds: initTargets.accountIds,
      groupIds: initTargets.groupIds,
      scheduledAt: null,
      executionMode: bulkExecutionMode,
      timingMode: bulkTimingMode,
      aiDeclaration: bulkAiDeclaration === "on",
      rowErrors: [],
      preflight: null,
    }));
    setRows((prev) => [...prev, ...additions]);
    setActiveRowId((prev) => prev ?? additions[0]?.rowId ?? null);
    additions.forEach(hydrateThumbForRow);
    setNotice(
      initTargets.accountIds.length > 0
        ? `已导入 ${additions.length} 个视频到批量投稿列表（已按当前分组填入 ${initTargets.accountIds.length} 个账号）`
        : `已导入 ${additions.length} 个视频，请先选择目标账号组或手动勾选账号`,
    );
    onConsumedInitial?.();
  }, [bulkAiDeclaration, bulkExecutionMode, bulkTimingMode, hydrateThumbForRow, hydrated, initialVideos, onConsumedInitial, resolveInitialTargetsForImport]);

  const updateRow = useCallback((rowId: string, updater: (r: BatchRow) => BatchRow) => {
    bumpRowVersion(rowId);
    setRows((prev) => prev.map((r) => (r.rowId === rowId ? updater(r) : r)));
  }, [bumpRowVersion]);

  const handleIngestNativePaths = async (rawPaths: string[]) => {
    const paths = rawPaths.map((p) => p.trim()).filter(Boolean);
    if (paths.length === 0) return;
    setError(null);
    setIngesting(true);
    try {
      const parentDir = (p: string): string => {
        const norm = p.replace(/\\/g, "/");
        const idx = norm.lastIndexOf("/");
        return idx >= 0 ? norm.slice(0, idx) : "";
      };
      const videoInputs: BatchVideoInput[] = [];
      const videoMetaById = new Map<string, { info: MediaFileInfo; thumbUrl?: string }>();
      const imageInputs: BatchImageInput[] = [];
      const captionInputs: BatchCaptionInput[] = [];

      for (let i = 0; i < paths.length; i += 1) {
        const p = paths[i];
        const lower = p.toLowerCase();
        const rawDir = parentDir(p);
        const dir = rawDir.toLowerCase();
        const folderName = lastPathSegment(rawDir);
        if (/\.(txt|md|markdown)$/i.test(lower)) {
          try {
            const info = await sauApi.inspectLocalMedia(p);
            const fname = info.filename || p.split(/[\\/]/).pop() || p;
            captionInputs.push({
              id: `cap_${i}`,
              dir,
              filename: fname,
              text: info.text_content ?? "",
            });
          } catch {
            // Skip unreadable sidecar files
          }
          continue;
        }
        if (/\.(jpg|jpeg|png|webp)$/i.test(lower)) {
          const info = await sauApi.inspectLocalMedia(p);
          const previewUrl = (await sauApi.fetchMediaBlobUrl(info.path)) ?? undefined;
          imageInputs.push({
            id: `img_${i}`,
            dir,
            filename: info.filename,
            path: info.path,
            width: info.width,
            height: info.height,
            coverRatio: info.cover_ratio === "1:1" ? undefined : info.cover_ratio,
            previewUrl,
          });
          continue;
        }
        if (/\.(mp4|mov|m4v|mkv|webm|avi)$/i.test(lower)) {
          const info = await sauApi.inspectLocalMedia(p);
          const thumbUrl = (await sauApi.fetchVideoThumbBlobUrl(info.path, { at: 0.5, width: 320 })) ?? undefined;
          const id = `vid_${i}`;
          videoMetaById.set(id, { info, thumbUrl });
          videoInputs.push({
            id,
            dir,
            folderName,
            sortKey: p,
            filename: info.filename,
            suggestedTitle: info.suggested_title,
          });
        }
      }

      if (videoInputs.length === 0) {
        setError("未在所选内容中找到视频文件（MP4 / MOV 等）");
        return;
      }

      const smartOn = autoSmartFillRef.current;
      const matched = matchBatchMedia({
        videos: videoInputs,
        images: imageInputs,
        captions: captionInputs,
        autoSmartFill: smartOn,
      });

      const initTargets = resolveInitialTargetsForImport();
      const strippedRowIds: string[] = [];
      const newRows: BatchRow[] = matched.orderedResults.map((res) => {
        const metaEntry = videoMetaById.get(res.videoId)!;
        const { info, thumbUrl } = metaEntry;
        const rowId = `row_${Date.now()}_${Math.random().toString(16).slice(2, 8)}`;
        if (res.strippedPrefix) strippedRowIds.push(rowId);
        return {
          rowId,
          selected: true,
          videoPath: info.path,
          videoSha: info.sha256,
          filename: info.filename,
          sizeBytes: info.size_bytes,
          width: info.width,
          height: info.height,
          durationSec: info.duration_sec,
          videoThumbUrl: thumbUrl,
          title: res.title,
          rawTitleWithPrefix: res.rawTitleWithPrefix || undefined,
          titleSource: res.titleSource === "none" ? undefined : res.titleSource,
          description: res.description,
          tags: res.tags.join(", "),
          tagsSource: res.tagsSource === "none" ? undefined : res.tagsSource,
          category: "",
          coverPath: res.primaryCoverPath,
          coverName: res.primaryCoverName,
          coverPreviewUrl: res.primaryCoverPreviewUrl,
          coverMap: Object.keys(res.coverMap).length > 0 ? { ...res.coverMap } : undefined,
          coverNameMap: Object.keys(res.coverNameMap).length > 0 ? { ...res.coverNameMap } : undefined,
          coverPreviewMap: Object.keys(res.coverPreviewMap).length > 0 ? { ...res.coverPreviewMap } : undefined,
          coverSlotConflicts:
            Object.keys(res.coverSlotConflicts).length > 0 ? res.coverSlotConflicts : undefined,
          coverRatioHints: res.coverRatioHints.length > 0 ? res.coverRatioHints : undefined,
          accountIds: initTargets.accountIds,
          groupIds: initTargets.groupIds,
          scheduledAt: null,
          executionMode: bulkExecutionMode,
          timingMode: bulkTimingMode,
          aiDeclaration: bulkAiDeclaration === "on",
          rowErrors: [],
          preflight: null,
        };
      });

      setRows((prev) => [...prev, ...newRows]);
      setActiveRowId((prev) => prev ?? newRows[0]?.rowId ?? null);
      setLastStrippedRowIds(strippedRowIds);
      setNotice(
        formatImportNotice({
          videoCount: newRows.length,
          matchedCoverCount: matched.matchedCoverCount,
          matchedCaptionCount: matched.matchedCaptionCount,
          strippedPrefixCount: matched.strippedPrefixCount,
          slotConflictRowCount: matched.slotConflictRowCount,
          ambiguousImageNames: matched.ambiguousImageNames,
          autoSmartFill: smartOn,
        }),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setIngesting(false);
    }
  };

  const handleIngestNativePathsRef = useRef(handleIngestNativePaths);
  handleIngestNativePathsRef.current = handleIngestNativePaths;

  const handleBulkMatchCoverPaths = async (paths: string[]) => {
    const selected = rows.filter((r) => r.selected);
    if (selected.length === 0) {
      setNotice("请先勾选需要匹配封面的稿件。");
      return;
    }
    setGeneratingCovers(true);
    setError(null);
    try {
      const images: BatchImageInput[] = [];
      for (let i = 0; i < paths.length; i += 1) {
        const info = await sauApi.inspectLocalMedia(paths[i]);
        if (info.kind !== "image") continue;
        const previewUrl = (await sauApi.fetchMediaBlobUrl(info.path)) ?? undefined;
        images.push({
          id: `bulk_img_${i}`,
          dir: "",
          filename: info.filename,
          path: info.path,
          width: info.width,
          height: info.height,
          coverRatio: info.cover_ratio === "1:1" ? undefined : info.cover_ratio,
          previewUrl,
        });
      }
      const result = matchBulkCoversToRows(
        images,
        selected.map((r) => ({ rowId: r.rowId, filename: r.filename, title: r.title })),
      );
      if (result.assignments.length > 0) {
        const byRowId = new Map<string, Array<{ ratio: CoverRatioSlot; image: BatchImageInput }>>();
        for (const a of result.assignments) {
          bumpRowVersion(a.rowId);
          byRowId.set(a.rowId, [...(byRowId.get(a.rowId) ?? []), { ratio: a.ratio, image: a.image }]);
        }
        setRows((prev) =>
          prev.map((item) => {
            const list = byRowId.get(item.rowId);
            if (!list) return item;
            const nextMap: Partial<Record<"16:9" | "4:3" | "3:4" | "default", string>> = { ...(item.coverMap ?? {}) };
            const nextNameMap: Partial<Record<CoverRatioSlot, string>> = { ...(item.coverNameMap ?? {}) };
            const nextPreviewMap: Partial<Record<CoverRatioSlot, string>> = { ...(item.coverPreviewMap ?? {}) };
            const nextConflicts = item.coverSlotConflicts ? { ...item.coverSlotConflicts } : undefined;
            for (const { ratio, image } of list) {
              nextMap[ratio] = image.path;
              nextNameMap[ratio] = image.filename;
              if (image.previewUrl) nextPreviewMap[ratio] = image.previewUrl;
              if (nextConflicts && ratio in nextConflicts) delete nextConflicts[ratio];
            }
            const primary = pickPrimaryCoverFromMap(nextMap, nextNameMap, nextPreviewMap);
            return {
              ...item,
              coverMap: nextMap,
              coverNameMap: nextNameMap,
              coverPreviewMap: nextPreviewMap,
              coverPath: item.coverPath || primary.path,
              coverName: item.coverName || primary.name,
              coverPreviewUrl: item.coverPreviewUrl || primary.previewUrl,
              coverSlotConflicts: nextConflicts && Object.keys(nextConflicts).length > 0 ? nextConflicts : undefined,
              coverCandidates: undefined,
              rowErrors: item.rowErrors.filter((err) => !err.includes("封面")),
              preflight: null,
            };
          }),
        );
      }
      const parts: string[] = [`已精准匹配 ${result.assignments.length} 张封面`];
      if (result.unmatchedNames.length > 0) {
        parts.push(`${result.unmatchedNames.length} 张未找到匹配稿件（已跳过，未覆盖其他稿件）：${result.unmatchedNames.slice(0, 3).join("、")}`);
      }
      if (result.ambiguousNames.length > 0) {
        parts.push(`${result.ambiguousNames.length} 张匹配到多条稿件（已跳过）：${result.ambiguousNames.slice(0, 3).join("、")}`);
      }
      setNotice(parts.join("；"));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setGeneratingCovers(false);
    }
  };

  const openZeroCopyPicker = async (
    opts: { multiple?: boolean; directory?: boolean; title: string; extensions: string[] },
    onPaths: (paths: string[]) => Promise<void> | void,
    fallbackClick?: () => void,
  ) => {
    try {
      const res = await sauApi.pickLocalFiles(opts);
      if (!res.supported) {
        fallbackClick?.();
        return;
      }
      if (res.cancelled || res.paths.length === 0) return;
      await onPaths(res.paths);
    } catch {
      fallbackClick?.();
    }
  };

  // Native Tauri v2 zero-copy drag-and-drop (always invokes latest ref)
  useEffect(() => {
    if (typeof window === "undefined" || !("__TAURI_INTERNALS__" in window)) return;
    let disposed = false;
    let unlisten: (() => void) | undefined;
    import("@tauri-apps/api/webview")
      .then(({ getCurrentWebview }) =>
        getCurrentWebview().onDragDropEvent(async (event) => {
          if (disposed) return;
          if (event.payload.type === "drop" && event.payload.paths?.length) {
            const droppedPaths = event.payload.paths;
            void (async () => {
              let pathsToLoad = droppedPaths;
              try {
                const expanded = await sauApi.expandLocalPaths(droppedPaths);
                if (expanded.files.length > 0) pathsToLoad = expanded.files;
              } catch {
                // fallback to raw dropped paths
              }
              void handleIngestNativePathsRef.current(pathsToLoad);
            })();
          }
        }),
      )
      .then((fn) => {
        if (disposed) fn();
        else unlisten = fn;
      })
      .catch(() => {});
    return () => {
      disposed = true;
      if (unlisten) unlisten();
    };
  }, []);

  // Re-verify local file existence when window regains focus
  useEffect(() => {
    const onFocus = () => {
      const current = rowsRef.current;
      if (current.length === 0) return;
      void (async () => {
        const updates: Record<string, { videoMissing: boolean; coverMissing: boolean }> = {};
        await Promise.all(
          current.map(async (r) => {
            const vp = r.videoPath.trim();
            const coverPaths = new Set<string>();
            if (r.coverPath.trim()) coverPaths.add(r.coverPath.trim());
            if (r.coverMap) {
              for (const p of Object.values(r.coverMap)) {
                if (p && p.trim()) coverPaths.add(p.trim());
              }
            }
            let videoMissing = false;
            let coverMissing = false;
            if (vp) {
              try {
                const res = await sauApi.checkMediaExists(vp);
                videoMissing = !res.exists;
              } catch {
                videoMissing = true;
              }
            }
            for (const cp of coverPaths) {
              try {
                const res = await sauApi.checkMediaExists(cp);
                if (!res.exists) coverMissing = true;
              } catch {
                coverMissing = true;
              }
            }
            if (videoMissing || coverMissing || r.fileMissing) {
              updates[r.rowId] = { videoMissing, coverMissing };
            }
          }),
        );
        if (Object.keys(updates).length === 0) return;
        setRows((prev) =>
          prev.map((r) => {
            const u = updates[r.rowId];
            if (!u) return r;
            const nextErrs = r.rowErrors.filter(
              (e) => !e.includes("视频文件不存在") && !e.includes("封面文件不存在"),
            );
            if (u.videoMissing) nextErrs.push(`视频文件不存在或无法读取：${r.videoPath}`);
            if (u.coverMissing) nextErrs.push(`封面文件不存在或无法读取：${r.coverPath}`);
            return {
              ...r,
              fileMissing: u.videoMissing,
              rowErrors: nextErrs,
              preflight: u.videoMissing || u.coverMissing ? null : r.preflight,
            };
          }),
        );
      })();
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, []);

  const handleIngestFiles = async (fileList: FileList | File[]) => {
    const list = Array.from(fileList);
    if (list.length === 0) return;
    setError(null);
    setIngesting(true);
    try {
      const relativeDir = (file: File): string => {
        const rel = (file as File & { webkitRelativePath?: string }).webkitRelativePath ?? "";
        const norm = rel.replace(/\\/g, "/");
        const idx = norm.lastIndexOf("/");
        return idx >= 0 ? norm.slice(0, idx) : "";
      };
      const videoInputs: BatchVideoInput[] = [];
      const videoMetaById = new Map<
        string,
        { info: MediaFileInfo; meta: { thumbUrl?: string; durationSec?: number; width?: number; height?: number } }
      >();
      const imageInputs: BatchImageInput[] = [];
      const captionInputs: BatchCaptionInput[] = [];

      for (let i = 0; i < list.length; i += 1) {
        const file = list[i];
        const lower = file.name.toLowerCase();
        const rawDir = relativeDir(file);
        const dir = rawDir.toLowerCase();
        const folderName = lastPathSegment(rawDir);
        const relPath = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
        if (/\.(txt|md|markdown)$/i.test(lower)) {
          const text = await file.text();
          captionInputs.push({
            id: `cap_${i}`,
            dir,
            filename: file.name,
            text,
          });
          continue;
        }
        if (/\.(jpg|jpeg|png|webp)$/i.test(lower)) {
          const info = await sauApi.intakeMediaFile(file);
          imageInputs.push({
            id: `img_${i}`,
            dir,
            filename: info.filename,
            path: info.path,
            width: info.width,
            height: info.height,
            coverRatio: info.cover_ratio === "1:1" ? undefined : info.cover_ratio,
            previewUrl: URL.createObjectURL(file),
          });
          continue;
        }
        if (/\.(mp4|mov|m4v|mkv|webm|avi)$/i.test(lower)) {
          const info = await sauApi.intakeMediaFile(file);
          const meta = await extractVideoMetaFromFile(file);
          const id = `vid_${i}`;
          videoMetaById.set(id, { info, meta });
          videoInputs.push({
            id,
            dir,
            folderName,
            sortKey: relPath,
            filename: info.filename,
            suggestedTitle: info.suggested_title,
          });
        }
      }

      if (videoInputs.length === 0) {
        setError("未在所选内容中找到视频文件（MP4 / MOV 等）");
        return;
      }

      const smartOn = autoSmartFillRef.current;
      const matched = matchBatchMedia({
        videos: videoInputs,
        images: imageInputs,
        captions: captionInputs,
        autoSmartFill: smartOn,
      });

      const initTargets = resolveInitialTargetsForImport();
      const strippedRowIds: string[] = [];
      const newRows: BatchRow[] = matched.orderedResults.map((res) => {
        const { info, meta } = videoMetaById.get(res.videoId)!;
        const rowId = `row_${Date.now()}_${Math.random().toString(16).slice(2, 8)}`;
        if (res.strippedPrefix) strippedRowIds.push(rowId);
        return {
          rowId,
          selected: true,
          videoPath: info.path,
          videoSha: info.sha256,
          filename: info.filename,
          sizeBytes: info.size_bytes,
          width: meta.width ?? info.width,
          height: meta.height ?? info.height,
          durationSec: meta.durationSec ?? info.duration_sec,
          videoThumbUrl: meta.thumbUrl,
          title: res.title,
          rawTitleWithPrefix: res.rawTitleWithPrefix || undefined,
          titleSource: res.titleSource === "none" ? undefined : res.titleSource,
          description: res.description,
          tags: res.tags.join(", "),
          tagsSource: res.tagsSource === "none" ? undefined : res.tagsSource,
          category: "",
          coverPath: res.primaryCoverPath,
          coverName: res.primaryCoverName,
          coverPreviewUrl: res.primaryCoverPreviewUrl,
          coverMap: Object.keys(res.coverMap).length > 0 ? { ...res.coverMap } : undefined,
          coverNameMap: Object.keys(res.coverNameMap).length > 0 ? { ...res.coverNameMap } : undefined,
          coverPreviewMap: Object.keys(res.coverPreviewMap).length > 0 ? { ...res.coverPreviewMap } : undefined,
          coverSlotConflicts:
            Object.keys(res.coverSlotConflicts).length > 0 ? res.coverSlotConflicts : undefined,
          coverRatioHints: res.coverRatioHints.length > 0 ? res.coverRatioHints : undefined,
          accountIds: initTargets.accountIds,
          groupIds: initTargets.groupIds,
          scheduledAt: null,
          executionMode: bulkExecutionMode,
          timingMode: bulkTimingMode,
          aiDeclaration: bulkAiDeclaration === "on",
          rowErrors: [],
          preflight: null,
        };
      });

      setRows((prev) => [...prev, ...newRows]);
      setActiveRowId((prev) => prev ?? newRows[0]?.rowId ?? null);
      setLastStrippedRowIds(strippedRowIds);
      setNotice(
        formatImportNotice({
          videoCount: newRows.length,
          matchedCoverCount: matched.matchedCoverCount,
          matchedCaptionCount: matched.matchedCaptionCount,
          strippedPrefixCount: matched.strippedPrefixCount,
          slotConflictRowCount: matched.slotConflictRowCount,
          ambiguousImageNames: matched.ambiguousImageNames,
          autoSmartFill: smartOn,
        }),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setIngesting(false);
    }
  };

  const applyTemplateToSelected = (tpl: PublishTemplate) => {
    const hasTargeting = tpl.account_ids.length > 0 || tpl.group_ids.length > 0;
    const targetAccs = new Set<string>(tpl.account_ids.filter((id) => {
      const acc = accounts.find((a) => a.id === id);
      return acc && isPlatformSelectable(acc.platform, policies) && supportsVideo(acc.platform);
    }));
    for (const gid of tpl.group_ids) {
      const grp = groups.find((g) => g.id === gid);
      if (!grp) continue;
      const excl = new Set(grp.excluded_platforms ?? []);
      grp.account_ids.forEach((aid) => {
        const acc = accounts.find((a) => a.id === aid);
        if (
          acc &&
          !excl.has(acc.platform) &&
          isPlatformSelectable(acc.platform, policies) &&
          supportsVideo(acc.platform)
        ) {
          targetAccs.add(aid);
        }
      });
    }
    const ids = Array.from(targetAccs);
    const targetMissing = hasTargeting && ids.length === 0;
    setRows((prev) =>
      prev.map((r) => {
        if (!r.selected) return r;
        bumpRowVersion(r.rowId);
        const clearedErrors = r.rowErrors.filter((e) => !e.includes("分组") && !e.includes("账号") && !e.includes("模板"));
        return {
          ...r,
          accountIds: hasTargeting ? ids : r.accountIds,
          groupIds: hasTargeting ? tpl.group_ids : r.groupIds,
          category: tpl.category || r.category,
          tags: tpl.tags.length > 0 ? tpl.tags.join(", ") : r.tags,
          originality: tpl.originality || r.originality,
          creationStatement: tpl.creation_statement || r.creationStatement,
          description:
            tpl.description_suffix && !r.description.includes(tpl.description_suffix)
              ? r.description.trim()
                ? `${r.description.trimEnd()}\n\n${tpl.description_suffix}`
                : tpl.description_suffix
              : r.description,
          rowErrors: targetMissing
            ? [...clearedErrors, `模板「${tpl.name}」指定的目标分组或账号已失效或无可用视频账号，请重新选择账号`]
            : clearedErrors,
          preflight: null,
        };
      }),
    );
    setNotice(
      targetMissing
        ? `模板「${tpl.name}」的目标分组/账号为空或已失效，已阻止沿用原有全部账号，请手动指定目标账号。`
        : `已将模板「${tpl.name}」应用到勾选稿件（请重新点击「逐条检查」）`,
    );
  };

  const applyBulkEdits = () => {
    const grp = groups.find((g) => g.id === bulkGroupId);
    setRows((prev) =>
      prev.map((r) => {
        if (!r.selected) return r;
        bumpRowVersion(r.rowId);
        let nextAccs = r.accountIds;
        let nextGids = r.groupIds;
        let nextErrs = r.rowErrors;
        if (grp) {
          const excl = new Set(grp.excluded_platforms ?? []);
          nextAccs = grp.account_ids.filter((aid) => {
            const acc = accounts.find((a) => a.id === aid);
            return (
              acc &&
              !excl.has(acc.platform) &&
              isPlatformSelectable(acc.platform, policies) &&
              supportsVideo(acc.platform)
            );
          });
          nextGids = [grp.id];
          nextErrs = nextErrs.filter((e) => !e.includes("分组") && !e.includes("目标账号"));
        }
        const mergedTags = bulkTags.trim()
          ? parseTagsInput(`${r.tags},${bulkTags}`).join(", ")
          : r.tags;
        return {
          ...r,
          accountIds: nextAccs,
          groupIds: nextGids,
          tags: mergedTags,
          category: bulkCategory.trim() || r.category,
          executionMode: bulkExecutionMode,
          timingMode: bulkTimingMode,
          aiDeclaration:
            bulkAiDeclaration === "keep" ? r.aiDeclaration : bulkAiDeclaration === "on",
          rowErrors: nextErrs,
          preflight: null,
        };
      }),
    );
    const missingTimeCount =
      bulkTimingMode === "scheduled"
        ? rows.filter((r) => r.selected && !r.scheduledAt).length
        : 0;
    setNotice(
      missingTimeCount > 0
        ? `已将勾选行设为「定时发布」，其中 ${missingTimeCount} 篇尚未设置时间，请点击「自动排期」或在右侧单独设置后再检查。`
        : "已批量更新勾选稿件配置（旧检查结果已作废，请重新检查）",
    );
  };

  const handleGenerateSchedule = () => {
    const [hh, mm] = genStartTime.split(":");
    const startIso = fromLocalParts(genStartDate, hh || "12", mm || "00");
    if (!startIso) return setError("起始日期或时间格式无效");
    const baseMs = new Date(startIso).getTime();
    const perDay = Math.max(1, genPerDay);
    const intervalMs = Math.max(1, genIntervalHours) * 3600_000;

    if (perDay > 1 && (perDay - 1) * intervalMs >= 86400_000) {
      setError(`每天 ${perDay} 条且间隔 ${genIntervalHours} 小时超过 24 小时，会与次日排期重叠，请调小条数或间隔`);
      return;
    }

    const selectedToSchedule = rows.filter((r) => r.selected);
    if (selectedToSchedule.length === 0) {
      setNotice("请先勾选需要自动排期的稿件");
      return;
    }
    selectedToSchedule.forEach((r) => bumpRowVersion(r.rowId));
    setRows((prev) => {
      let slotIdx = 0;
      return prev.map((r) => {
        if (!r.selected) return r;
        const dayOffset = Math.floor(slotIdx / perDay);
        const idxInDay = slotIdx % perDay;
        const scheduledMs = baseMs + dayOffset * 86400_000 + idxInDay * intervalMs;
        slotIdx += 1;
        return {
          ...r,
          // P0-3 safety: auto-scheduling ONLY sets time & timingMode, NEVER flips dry_run -> live!
          timingMode: "scheduled",
          scheduledAt: new Date(scheduledMs).toISOString(),
          rowErrors: r.rowErrors.filter((e) => !e.includes("排期") && !e.includes("时间")),
          preflight: null,
        };
      });
    });
    setBulkTimingMode("scheduled");
    setShowScheduleGen(false);
    const keptDryCount = selectedToSchedule.filter((r) => r.executionMode === "dry_run").length;
    setNotice(
      `已为 ${selectedToSchedule.length} 篇稿件生成排期时间` +
        (keptDryCount > 0 ? `（${keptDryCount} 篇已保持「模拟演练」模式未切换为正式发布）` : "") +
        `，请点击「逐条检查」确认`,
    );
  };

  // P0-3 fix: Strict CSV import — never silently widen to all accounts, validate file existence & real SHA-256.
  const handleImportCsv = async () => {
    const parsed = parseCsvLines(csvText.trim());
    if (parsed.length < 2) {
      setError("CSV 至少需要包含表头行和一行数据");
      return;
    }
    setIngesting(true);
    setError(null);
    try {
      const header = parsed[0].map((h) => h.toLowerCase());
      const idx = (name: string) => header.indexOf(name);
      const newRows: BatchRow[] = [];

      for (const cols of parsed.slice(1)) {
        const vp = (cols[idx("video_path")] ?? "").trim();
        if (!vp) continue;
        const gName = (cols[idx("group_name")] ?? "").trim();
        const rawSched = (cols[idx("scheduled_at")] ?? "").trim();
        const coverPath = (cols[idx("cover_path")] ?? "").trim();
        const filename = vp.split(/[/\\]/).pop() || vp;
        const rowErrors: string[] = [];

        // Strict group matching: never fall back to all accounts
        let matchedAccountIds: string[] = [];
        let matchedGroupIds: string[] = [];
        if (!gName) {
          rowErrors.push("未指定目标分组，请手动选择账号");
        } else {
          const grp = groups.find((g) => g.name.trim() === gName);
          if (!grp) {
            rowErrors.push(`未找到分组「${gName}」（已阻止自动全选）`);
          } else {
            const excl = new Set(grp.excluded_platforms ?? []);
            matchedAccountIds = grp.account_ids.filter((aid) => {
              const acc = accounts.find((a) => a.id === aid);
              return (
                acc &&
                !excl.has(acc.platform) &&
                isPlatformSelectable(acc.platform, policies) &&
                supportsVideo(acc.platform)
              );
            });
            matchedGroupIds = [grp.id];
            if (matchedAccountIds.length === 0) {
              rowErrors.push(`分组「${gName}」过滤排除平台后无可用视频账号`);
            }
          }
        }

        // Strict schedule parsing with exact calendar-date validation & negative UTC offset support
        let parsedSched: string | null = null;
        let rowTiming: "immediate" | "scheduled" = bulkTimingMode;
        if (rawSched) {
          rowTiming = "scheduled";
          const m = rawSched
            .trim()
            .match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:?\d{2})?$/i);
          if (!m) {
            rowErrors.push(`排期时间格式无效：「${rawSched}」`);
          } else {
            const year = Number(m[1]);
            const month = Number(m[2]);
            const day = Number(m[3]);
            const hour = Number(m[4]);
            const minute = Number(m[5]);
            const second = m[6] ? Number(m[6]) : 0;
            const calCheck = new Date(Date.UTC(year, month - 1, day));
            const validDate =
              calCheck.getUTCFullYear() === year &&
              calCheck.getUTCMonth() === month - 1 &&
              calCheck.getUTCDate() === day &&
              hour >= 0 &&
              hour <= 23 &&
              minute >= 0 &&
              minute <= 59 &&
              second >= 0 &&
              second <= 59;
            if (!validDate) {
              rowErrors.push(`排期日期或时间无效：「${rawSched}」`);
            } else {
              let dt: Date;
              if (m[7]) {
                let tzPart = m[7].toUpperCase();
                if (/^[+-]\d{4}$/.test(tzPart)) {
                  tzPart = `${tzPart.slice(0, 3)}:${tzPart.slice(3)}`;
                }
                const pad = (n: number) => String(n).padStart(2, "0");
                dt = new Date(`${year}-${pad(month)}-${pad(day)}T${pad(hour)}:${pad(minute)}:${pad(second)}${tzPart}`);
              } else {
                dt = new Date(year, month - 1, day, hour, minute, second);
              }
              if (Number.isNaN(dt.getTime())) {
                rowErrors.push(`排期时间格式无效：「${rawSched}」`);
              } else if (dt.getTime() <= Date.now()) {
                parsedSched = dt.toISOString();
                rowErrors.push("排期时间已过期，请调整为未来时间");
              } else {
                parsedSched = dt.toISOString();
              }
            }
          }
        }

        // Strict video file existence, media kind & real SHA-256 lookup
        let resolvedVideoPath = vp;
        let videoSha = "";
        let fileMissing = false;
        let sizeBytes: number | undefined;
        let width: number | undefined;
        let height: number | undefined;
        let durationSec: number | undefined;
        try {
          const info = await sauApi.inspectLocalMedia(vp);
          if (info.kind !== "video") {
            fileMissing = true;
            rowErrors.push(`视频路径不是受支持的视频文件：${vp}`);
          } else {
            resolvedVideoPath = info.path;
            videoSha = info.sha256;
            sizeBytes = info.size_bytes;
            width = info.width;
            height = info.height;
            durationSec = info.duration_sec;
          }
        } catch {
          fileMissing = true;
          rowErrors.push(`视频文件不存在或无法读取：${vp}`);
        }

        // Optional cover file existence & media kind check
        let resolvedCoverPath = coverPath;
        let coverPreviewUrl: string | undefined;
        if (coverPath) {
          try {
            const coverInfo = await sauApi.inspectLocalMedia(coverPath);
            if (coverInfo.kind !== "image") {
              resolvedCoverPath = "";
              rowErrors.push(`封面路径不是受支持的图片文件：${coverPath}`);
            } else {
              resolvedCoverPath = coverInfo.path;
              coverPreviewUrl = (await sauApi.fetchMediaBlobUrl(resolvedCoverPath)) ?? undefined;
            }
          } catch {
            rowErrors.push(`封面文件不存在或无法读取：${coverPath}`);
          }
        }

        newRows.push({
          rowId: `row_${Date.now()}_${Math.random().toString(16).slice(2, 8)}`,
          selected: true,
          videoPath: resolvedVideoPath,
          videoSha,
          filename: resolvedVideoPath.split(/[/\\]/).pop() || filename,
          sizeBytes,
          width,
          height,
          durationSec,
          title: cols[idx("title")] || fileStem(filename),
          description: cols[idx("description")] ?? "",
          tags: cols[idx("tags")] ?? "",
          category: "",
          coverPath: resolvedCoverPath,
          coverName: resolvedCoverPath ? resolvedCoverPath.split(/[/\\]/).pop() || resolvedCoverPath : "",
          coverPreviewUrl,
          accountIds: matchedAccountIds,
          groupIds: matchedGroupIds,
          scheduledAt: parsedSched,
          executionMode: bulkExecutionMode,
          timingMode: rowTiming,
          aiDeclaration: bulkAiDeclaration === "on",
          rowErrors,
          fileMissing,
          preflight: null,
        });
      }

      if (newRows.length === 0) {
        setError("未解析到包含有效 video_path 的数据行");
        return;
      }
      setRows((prev) => [...prev, ...newRows]);
      setActiveRowId(newRows[0].rowId);
      newRows.forEach(hydrateThumbForRow);
      setShowCsvModal(false);
      setCsvText("");
      const issueCount = newRows.filter((r) => r.rowErrors.length > 0).length;
      setNotice(
        issueCount > 0
          ? `已导入 ${newRows.length} 篇 CSV 稿件，其中 ${issueCount} 篇存在待修复项（未知分组/缺失文件/无效时间），请逐条修正后再检查。`
          : `已从 CSV 导入 ${newRows.length} 篇稿件，请点击「逐条检查」确认。`,
      );
    } finally {
      setIngesting(false);
    }
  };

  const handlePreflightAll = async () => {
    const targets = rows
      .filter((r) => r.selected)
      .map((r) => ({ row: r, expectedVersion: rowVersionsRef.current[r.rowId] ?? 0 }));
    if (targets.length === 0) return setError("请先勾选要检查的稿件");
    setChecking(true);
    setError(null);
    let discardedCount = 0;
    try {
      for (const { row: r, expectedVersion } of targets) {
        const validAccountSet = new Set(
          accounts.filter((a) => isPlatformSelectable(a.platform, policies)).map((a) => a.id),
        );
        const liveAccountIds = r.accountIds.filter((aid) => validAccountSet.has(aid));
        const hadDeletedAccounts = liveAccountIds.length < r.accountIds.length;
        const localBlockers: string[] = [...r.rowErrors];
        if (hadDeletedAccounts) {
          const msg = "部分已保存的目标账号已被删除或因风控停用，已自动移除失效账号，请核对目标账号";
          if (!localBlockers.includes(msg)) localBlockers.push(msg);
        }
        const schedErr = getRowScheduleError(r);
        if (schedErr && !localBlockers.includes(schedErr)) localBlockers.push(schedErr);
        if (liveAccountIds.length === 0) {
          localBlockers.push("请先为该稿件指定目标账号或有效分组");
        }
        let result: PreflightResult;
        if (localBlockers.length > 0) {
          result = {
            ok: false,
            accounts: [
              {
                account_id: "local_check",
                display_name: "配置检查",
                platform: "none",
                errors: localBlockers,
                warnings: [],
              },
            ],
          };
        } else {
          const coverMap: Record<string, string> = { ...(r.coverMap ?? {}) };
          if (r.coverPath && !coverMap.default) coverMap.default = r.coverPath;
          try {
            result = await sauApi.validateBatch({
              content_type: "video",
              video_path: r.videoPath,
              title: r.title.trim(),
              description: r.description.trim(),
              tags: parseTagsInput(r.tags),
              category: r.category.trim() || null,
              cover_map: coverMap,
              publish_mode: r.timingMode === "scheduled" ? "scheduled" : "automatic",
              ai_declaration: r.aiDeclaration,
              scheduled_at: r.timingMode === "scheduled" ? r.scheduledAt : null,
              dry_run: r.executionMode === "dry_run",
              check_file_exists: true,
              account_ids: liveAccountIds,
            });
          } catch (rowErr) {
            result = {
              ok: false,
              accounts: [
                {
                  account_id: "preflight_error",
                  display_name: "检查异常",
                  platform: "none",
                  errors: [rowErr instanceof Error ? rowErr.message : String(rowErr)],
                  warnings: [],
                },
              ],
            };
          }
        }
        const detectedMissingVideo = result.accounts.some((a) =>
          a.errors.some((e) => /视频文件不存在|无法读取|not found/i.test(e)),
        );
        // Only apply validation result if this row was not edited since preflight began.
        if ((rowVersionsRef.current[r.rowId] ?? 0) !== expectedVersion) {
          discardedCount += 1;
          continue;
        }
        setRows((prev) =>
          prev.map((row) =>
            row.rowId === r.rowId
              ? {
                  ...row,
                  accountIds: hadDeletedAccounts ? liveAccountIds : row.accountIds,
                  fileMissing: detectedMissingVideo ? true : row.fileMissing,
                  preflight: result,
                }
              : row,
          ),
        );
      }
      setNotice(
        discardedCount > 0
          ? `已完成预检；有 ${discardedCount} 篇稿件在检查期间被修改，其旧结果已丢弃，请重新检查。`
          : "已完成所选稿件的逐条预检",
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setChecking(false);
    }
  };

  const scheduleConflicts = useMemo(() => {
    const conflicts = new Map<string, string[]>();
    const scheduled = rows
      .filter((r) => r.timingMode === "scheduled" && r.scheduledAt)
      .map((r) => ({ row: r, ms: new Date(r.scheduledAt!).getTime() }))
      .filter((x) => !Number.isNaN(x.ms));
    const addConflict = (rowId: string, reason: string) => {
      const list = conflicts.get(rowId) ?? [];
      if (!list.includes(reason)) list.push(reason);
      conflicts.set(rowId, list);
    };
    for (let i = 0; i < scheduled.length; i += 1) {
      for (let j = i + 1; j < scheduled.length; j += 1) {
        const a = scheduled[i];
        const b = scheduled[j];
        const diffMin = Math.abs(a.ms - b.ms) / 60_000;
        if (diffMin >= 15) continue;
        const sharedAcc = a.row.accountIds.filter((id) => b.row.accountIds.includes(id));
        if (sharedAcc.length > 0) {
          addConflict(a.row.rowId, `与「${b.row.title || b.row.filename}」同账号间隔不足 15 分钟`);
          addConflict(b.row.rowId, `与「${a.row.title || a.row.filename}」同账号间隔不足 15 分钟`);
          continue;
        }
        if (diffMin < 5) {
          const platsA = new Set(
            a.row.accountIds
              .map((id) => accounts.find((acc) => acc.id === id)?.platform)
              .filter((p): p is string => Boolean(p)),
          );
          const sharedPlat = b.row.accountIds
            .map((id) => accounts.find((acc) => acc.id === id)?.platform)
            .find((p) => p && platsA.has(p));
          if (sharedPlat) {
            const label = PLATFORM_LABELS[sharedPlat] ?? sharedPlat;
            addConflict(a.row.rowId, `与「${b.row.title || b.row.filename}」同平台（${label}）间隔不足 5 分钟`);
            addConflict(b.row.rowId, `与「${a.row.title || a.row.filename}」同平台（${label}）间隔不足 5 分钟`);
          }
        }
      }
    }
    return conflicts;
  }, [accounts, rows]);

  const handleResolveScheduleConflicts = () => {
    if (scheduleConflicts.size === 0) return;
    const conflictIds = Array.from(scheduleConflicts.keys());
    const ordered = rows
      .filter((r) => conflictIds.includes(r.rowId) && r.scheduledAt)
      .sort((a, b) => new Date(a.scheduledAt!).getTime() - new Date(b.scheduledAt!).getTime());
    if (ordered.length < 2) return;
    const nextTimes = new Map<string, string>();
    let prevMs = new Date(ordered[0].scheduledAt!).getTime();
    for (let i = 1; i < ordered.length; i += 1) {
      const curMs = new Date(ordered[i].scheduledAt!).getTime();
      const targetMs = curMs < prevMs + 30 * 60_000 ? prevMs + 30 * 60_000 : curMs;
      nextTimes.set(ordered[i].rowId, new Date(targetMs).toISOString());
      prevMs = targetMs;
    }
    nextTimes.forEach((_, rid) => bumpRowVersion(rid));
    setRows((prev) =>
      prev.map((r) => {
        const nextIso = nextTimes.get(r.rowId);
        if (!nextIso) return r;
        // Strictly preserve executionMode (never flip dry_run -> live).
        return { ...r, scheduledAt: nextIso, preflight: null };
      }),
    );
    setNotice(`已对 ${nextTimes.size} 篇冲突稿件错峰顺延（+30 分钟，未改变模拟/正式模式），请重新检查。`);
  };

  const handleGenerateBulkCovers = async () => {
    const targets = rows.filter((r) => r.selected && r.videoPath && !r.fileMissing);
    if (targets.length === 0) {
      setNotice("请先勾选本地路径有效的视频稿件。");
      return;
    }
    setGeneratingCovers(true);
    setError(null);
    let okCount = 0;
    try {
      for (const r of targets) {
        const missingRatios = COVER_SLOTS_ORDER.filter((ratio) => !r.coverMap?.[ratio]);
        if (missingRatios.length === 0) continue;
        try {
          const res = await sauApi.extractMultiRatioCovers({
            video_path: r.videoPath,
            at: Math.min(1.0, Math.max(0.2, (r.durationSec ?? 2) * 0.15)),
            ratios: missingRatios,
          });
          const nextMap: Partial<Record<"16:9" | "4:3" | "3:4" | "default", string>> = {
            ...(r.coverMap ?? {}),
          };
          const nextNameMap: Partial<Record<CoverRatioSlot, string>> = { ...(r.coverNameMap ?? {}) };
          const nextPreviewMap: Partial<Record<CoverRatioSlot, string>> = { ...(r.coverPreviewMap ?? {}) };
          for (const [ratio, info] of Object.entries(res.covers)) {
            if ((ratio === "16:9" || ratio === "4:3" || ratio === "3:4") && !nextMap[ratio]) {
              nextMap[ratio] = info.path;
              nextNameMap[ratio] = info.path.split(/[/\\]/).pop() || info.path;
              const blobUrl = (await sauApi.fetchMediaBlobUrl(info.path)) ?? undefined;
              if (blobUrl) nextPreviewMap[ratio] = blobUrl;
            }
          }
          const primary = pickPrimaryCoverFromMap(nextMap, nextNameMap, nextPreviewMap);
          bumpRowVersion(r.rowId);
          setRows((prev) =>
            prev.map((item) =>
              item.rowId === r.rowId
                ? {
                    ...item,
                    coverMap: nextMap,
                    coverNameMap: nextNameMap,
                    coverPreviewMap: nextPreviewMap,
                    coverPath: item.coverPath || primary.path,
                    coverName: item.coverName || primary.name,
                    coverPreviewUrl: item.coverPreviewUrl || primary.previewUrl,
                    preflight: null,
                  }
                : item,
            ),
          );
          okCount += 1;
        } catch (err) {
          setError(`生成「${r.title || r.filename}」多比例封面失败：${err instanceof Error ? err.message : String(err)}`);
        }
      }
      if (okCount > 0) {
        setNotice(`已为 ${okCount} 篇稿件自动补齐缺失比例封面（保留已有封面），请重新检查。`);
      } else {
        setNotice("所选稿件均已配齐 16:9 / 4:3 / 3:4 封面，未覆盖已有封面。");
      }
    } finally {
      setGeneratingCovers(false);
    }
  };

  const handleBulkMatchCoverFiles = async (files: FileList) => {
    const selected = rows.filter((r) => r.selected);
    if (selected.length === 0) {
      setNotice("请先勾选需要匹配封面的稿件。");
      return;
    }
    setGeneratingCovers(true);
    setError(null);
    try {
      const images: BatchImageInput[] = [];
      const arr = Array.from(files);
      for (let i = 0; i < arr.length; i += 1) {
        const info = await sauApi.intakeMediaFile(arr[i]);
        if (info.kind !== "image") continue;
        const previewUrl = (await sauApi.fetchMediaBlobUrl(info.path)) ?? undefined;
        images.push({
          id: `bulk_file_${i}`,
          dir: "",
          filename: info.filename,
          path: info.path,
          width: info.width,
          height: info.height,
          coverRatio: info.cover_ratio === "1:1" ? undefined : info.cover_ratio,
          previewUrl,
        });
      }
      const result = matchBulkCoversToRows(
        images,
        selected.map((r) => ({ rowId: r.rowId, filename: r.filename, title: r.title })),
      );
      if (result.assignments.length > 0) {
        const byRowId = new Map<string, Array<{ ratio: CoverRatioSlot; image: BatchImageInput }>>();
        for (const a of result.assignments) {
          bumpRowVersion(a.rowId);
          byRowId.set(a.rowId, [...(byRowId.get(a.rowId) ?? []), { ratio: a.ratio, image: a.image }]);
        }
        setRows((prev) =>
          prev.map((item) => {
            const list = byRowId.get(item.rowId);
            if (!list) return item;
            const nextMap: Partial<Record<"16:9" | "4:3" | "3:4" | "default", string>> = { ...(item.coverMap ?? {}) };
            const nextNameMap: Partial<Record<CoverRatioSlot, string>> = { ...(item.coverNameMap ?? {}) };
            const nextPreviewMap: Partial<Record<CoverRatioSlot, string>> = { ...(item.coverPreviewMap ?? {}) };
            const nextConflicts = item.coverSlotConflicts ? { ...item.coverSlotConflicts } : undefined;
            for (const { ratio, image } of list) {
              nextMap[ratio] = image.path;
              nextNameMap[ratio] = image.filename;
              if (image.previewUrl) nextPreviewMap[ratio] = image.previewUrl;
              if (nextConflicts && ratio in nextConflicts) delete nextConflicts[ratio];
            }
            const primary = pickPrimaryCoverFromMap(nextMap, nextNameMap, nextPreviewMap);
            return {
              ...item,
              coverMap: nextMap,
              coverNameMap: nextNameMap,
              coverPreviewMap: nextPreviewMap,
              coverPath: item.coverPath || primary.path,
              coverName: item.coverName || primary.name,
              coverPreviewUrl: item.coverPreviewUrl || primary.previewUrl,
              coverSlotConflicts: nextConflicts && Object.keys(nextConflicts).length > 0 ? nextConflicts : undefined,
              coverCandidates: undefined,
              rowErrors: item.rowErrors.filter((err) => !err.includes("封面")),
              preflight: null,
            };
          }),
        );
      }
      const parts: string[] = [`已精准匹配 ${result.assignments.length} 张封面（按实际尺寸归入 16:9 / 4:3 / 3:4 槽位）`];
      if (result.unmatchedNames.length > 0) {
        parts.push(`${result.unmatchedNames.length} 张未找到匹配稿件（已跳过，未覆盖其他稿件）：${result.unmatchedNames.slice(0, 3).join("、")}`);
      }
      if (result.ambiguousNames.length > 0) {
        parts.push(`${result.ambiguousNames.length} 张匹配到多条稿件（已跳过）：${result.ambiguousNames.slice(0, 3).join("、")}`);
      }
      setNotice(parts.join("；"));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setGeneratingCovers(false);
    }
  };

  const applyBulkCopyChanges = () => {
    const selected = rows.filter((r) => r.selected);
    if (selected.length === 0) return;
    selected.forEach((r) => bumpRowVersion(r.rowId));
    setRows((prev) =>
      prev.map((r) => {
        if (!r.selected) return r;
        let nextTitle = r.title;
        if (copyFindText) {
          nextTitle = nextTitle.split(copyFindText).join(copyReplaceText);
        }
        if (copyTitlePrefix) nextTitle = `${copyTitlePrefix}${nextTitle}`;
        if (copyTitleSuffix) nextTitle = `${nextTitle}${copyTitleSuffix}`;
        let nextTags = r.tags;
        if (copyTagsInput.trim()) {
          nextTags =
            copyTagsMode === "replace"
              ? parseTagsInput(copyTagsInput).join(", ")
              : parseTagsInput(`${r.tags},${copyTagsInput}`).join(", ");
        }
        let nextDesc = r.description;
        if (copyDescSuffix.trim() && !nextDesc.includes(copyDescSuffix.trim())) {
          nextDesc = nextDesc.trim() ? `${nextDesc.trim()}\n\n${copyDescSuffix.trim()}` : copyDescSuffix.trim();
        }
        return {
          ...r,
          title: nextTitle,
          tags: nextTags,
          description: nextDesc,
          preflight: null,
        };
      }),
    );
    setShowBulkCopyModal(false);
    setNotice(`已批量更新 ${selected.length} 篇稿件的标题/标签/简介尾注，请重新检查。`);
  };

  // Live summary counts
  const selectedRows = rows.filter((r) => r.selected);
  const readyRows = selectedRows.filter(
    (r) =>
      r.preflight?.ok === true &&
      r.rowErrors.length === 0 &&
      r.accountIds.length > 0 &&
      !getRowScheduleError(r),
  );
  const errorRows = selectedRows.filter(
    (r) =>
      r.rowErrors.length > 0 ||
      Boolean(getRowScheduleError(r)) ||
      (r.preflight !== null && !r.preflight.ok),
  );
  const uncheckedRows = selectedRows.filter(
    (r) => r.preflight === null && r.rowErrors.length === 0 && !getRowScheduleError(r),
  );
  const totalTaskCount = readyRows.reduce((acc, r) => acc + r.accountIds.length, 0);

  // Grouped breakdown for batch final confirmation modal (frozen snapshot!)
  const frozenRows = confirmSnapshotRows ?? [];
  const frozenTaskCount = frozenRows.reduce((acc, r) => acc + r.accountIds.length, 0);
  const confirmGroups = useMemo(() => {
    return {
      immediate: frozenRows.filter((r) => r.executionMode === "live" && r.timingMode === "immediate"),
      scheduled: frozenRows.filter((r) => r.executionMode === "live" && r.timingMode === "scheduled"),
      dry_run: frozenRows.filter((r) => r.executionMode === "dry_run"),
    };
  }, [frozenRows]);

  const needsLoginAccountIds = useMemo(() => {
    const s = new Set<string>();
    for (const r of rows) {
      for (const a of r.preflight?.accounts ?? []) {
        if (a.needs_login && a.errors.length > 0) s.add(a.account_id);
      }
    }
    return s;
  }, [rows]);

  const handleRemoveNeedsLoginAccounts = () => {
    if (needsLoginAccountIds.size === 0) return;
    setRows((prev) =>
      prev.map((r) => {
        const nextIds = r.accountIds.filter((id) => !needsLoginAccountIds.has(id));
        if (nextIds.length === r.accountIds.length) return r;
        bumpRowVersion(r.rowId);
        return { ...r, accountIds: nextIds, preflight: null };
      }),
    );
    setNotice(`已从批量稿件中移除 ${needsLoginAccountIds.size} 个待登录账号，请重新点击「逐条检查」`);
  };

  const handleSubmitReady = async () => {
    const targetRows = confirmSnapshotRows ?? [];
    if (targetRows.length === 0) return;
    setSubmitting(true);
    setError(null);
    let okCount = 0;
    const failedMessages: string[] = [];
    const submittedIds = new Set<string>();

    try {
      for (const r of targetRows) {
        try {
          const schedErr = getRowScheduleError(r);
          if (schedErr) throw new Error(schedErr);
          const isDry = r.executionMode === "dry_run";
          const mode = r.timingMode === "scheduled" ? "scheduled" : "automatic";

          // Always re-verify current file SHA-256 so mutated files never reuse a stale cached hash.
          const info = await sauApi.inspectLocalMedia(r.videoPath);
          const realSha = info.sha256;
          if (r.videoSha.trim() && realSha !== r.videoSha.trim()) {
            bumpRowVersion(r.rowId);
            setRows((prev) =>
              prev.map((item) =>
                item.rowId === r.rowId
                  ? {
                      ...item,
                      videoSha: realSha,
                      sizeBytes: info.size_bytes,
                      width: info.width ?? item.width,
                      height: info.height ?? item.height,
                      durationSec: info.duration_sec ?? item.durationSec,
                      preflight: null,
                    }
                  : item,
              ),
            );
            throw new Error("检测到视频文件已修改，请重新检查后再提交");
          }

          await sauApi.createBatch({
            title_hint: r.title.trim(),
            content_type: "video",
            video_path: r.videoPath,
            video_sha256: realSha,
            cover_map: {
              ...(r.coverMap ?? {}),
              ...(r.coverPath && !r.coverMap?.default ? { default: r.coverPath } : {}),
            },
            scheduled_at: mode === "scheduled" ? r.scheduledAt : null,
            ai_declaration: Boolean(r.aiDeclaration),
            dry_run: isDry,
            group_ids: r.groupIds,
            jobs: r.accountIds.map((aid) => {
              const acc = accounts.find((a) => a.id === aid);
              const strat =
                mode === "scheduled" && acc
                  ? policies[acc.platform]?.supports_platform_schedule
                    ? "platform"
                    : "local"
                  : null;
              return {
                account_id: aid,
                payload: {
                  title: r.title.trim(),
                  description: r.description.trim(),
                  tags: parseTagsInput(r.tags),
                  category: r.category.trim() || null,
                  originality: r.originality || null,
                  creation_statement: r.creationStatement || null,
                  ai_declaration: Boolean(r.aiDeclaration),
                  dry_run: isDry,
                  publish_mode: mode,
                  schedule_strategy: strat,
                  content_type: "video",
                  scheduled_at: mode === "scheduled" ? r.scheduledAt : null,
                },
              };
            }),
          });
          okCount += 1;
          submittedIds.add(r.rowId);
        } catch (err) {
          failedMessages.push(`${r.title || r.filename}：${err instanceof Error ? err.message : String(err)}`);
        }
      }

      const latestRemaining = rowsRef.current.filter((r) => !submittedIds.has(r.rowId));
      const remainingCount = latestRemaining.length;
      const nextActiveId = latestRemaining[0]?.rowId ?? null;
      // Filter latest state functionally so updated fingerprints / cleared preflight on failed rows survive.
      setRows((prev) => prev.filter((r) => !submittedIds.has(r.rowId)));
      setActiveRowId((prev) => (prev && !submittedIds.has(prev) ? prev : nextActiveId));
      setShowConfirmDialog(false);
      setConfirmSnapshotRows(null);
      if (remainingCount === 0) {
        try {
          localStorage.removeItem(BATCH_AUTOSAVE_KEY);
        localStorage.removeItem(LEGACY_BATCH_AUTOSAVE_KEY);
        } catch {
          // ignore
        }
        void sauApi.deleteKv(BATCH_AUTOSAVE_KV_KEY).catch(() => {});
      }
      if (failedMessages.length > 0) {
        setError(`部分稿件提交失败：${failedMessages.join("；")}`);
      }
      if (okCount > 0) {
        setNotice(`已成功提交 ${okCount} 篇稿件` + (remainingCount > 0 ? `，另有 ${remainingCount} 篇保留在列表中` : ""));
        if (remainingCount === 0) onSubmitted();
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleSaveRemainingAsDrafts = async () => {
    const unsubmitted = rows.filter((r) => r.selected);
    if (unsubmitted.length === 0) return;
    for (const r of unsubmitted) {
      await sauApi.saveDraft({
        title: r.title || r.filename,
        content_type: "video",
        data: {
          contentType: "video",
          videoPath: r.videoPath,
          videoSha: r.videoSha,
          videoFilename: r.filename,
          title: r.title,
          description: r.description,
          tags: r.tags,
          category: r.category,
          originality: r.originality,
          creationStatement: r.creationStatement,
          covers: (() => {
            const draftCovers: Partial<Record<CoverRatioSlot, { path: string; name: string }>> = {};
            if (r.coverMap) {
              for (const slot of COVER_SLOTS_ORDER) {
                const p = r.coverMap[slot];
                if (p) {
                  draftCovers[slot] = {
                    path: p,
                    name: r.coverNameMap?.[slot] || p.split(/[/\\]/).pop() || p,
                  };
                }
              }
            }
            if (Object.keys(draftCovers).length === 0 && r.coverPath) {
              draftCovers["16:9"] = { path: r.coverPath, name: r.coverName };
            }
            return draftCovers;
          })(),
          selectedIds: r.accountIds,
          selectedGroupIds: r.groupIds,
          executionMode: r.executionMode,
          deliveryMode: r.timingMode,
          aiDeclaration: r.aiDeclaration,
          publishAction: r.executionMode === "dry_run" ? "dry_run" : r.timingMode,
          scheduledAt: r.scheduledAt,
        },
        is_autosave: false,
      });
    }
    onRefreshDrafts();
    setNotice(`已将 ${unsubmitted.length} 篇稿件存入本地草稿箱`);
  };

  const activeRow = useMemo(
    () => rows.find((r) => r.rowId === activeRowId) ?? rows[0] ?? null,
    [activeRowId, rows],
  );

  const activeSchedParts = activeRow?.scheduledAt ? toLocalParts(activeRow.scheduledAt) : null;

  return (
    <div className="space-y-4 pb-20">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">批量投稿</h1>
          <p className="mt-1 text-xs text-muted-foreground">
            列表自动保稿、切页不丢；点击任意稿件在右侧预览缩略图、修改独立排期并逐条确认。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-border bg-surface-subtle/60 px-2.5 py-1.5 text-xs">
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
          {rows.length > 0 && (
            <Button variant="ghost" size="sm" onClick={() => setShowClearConfirm(true)}>
              <Trash2 className="h-3.5 w-3.5" />
              清空列表
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={() => setShowTemplateManager(true)}>
            <BookmarkPlus className="h-3.5 w-3.5" />
            发布模板{templates.length > 0 ? ` (${templates.length})` : ""}
          </Button>
          <Button variant="outline" size="sm" onClick={() => setShowCsvModal(true)}>
            <FileSpreadsheet className="h-3.5 w-3.5" />
            导入 Excel / CSV
          </Button>
          {rows.length > 0 && (
            <>
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  void openZeroCopyPicker(
                    {
                      directory: true,
                      title: "选择包含视频的文件夹",
                      extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi", "jpg", "jpeg", "png", "webp", "txt", "md", "markdown"],
                    },
                    (paths) => handleIngestNativePaths(paths),
                    () => folderInputRef.current?.click(),
                  )
                }
              >
                <FolderOpen className="h-3.5 w-3.5" />
                导入文件夹
              </Button>
              <Button
                size="sm"
                onClick={() =>
                  void openZeroCopyPicker(
                    {
                      multiple: true,
                      title: "选择多个视频（可同时选封面和文案）",
                      extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi", "jpg", "jpeg", "png", "webp", "txt", "md", "markdown"],
                    },
                    (paths) => handleIngestNativePaths(paths),
                    () => filesInputRef.current?.click(),
                  )
                }
              >
                <UploadCloud className="h-3.5 w-3.5" />
                选择多个文件
              </Button>
            </>
          )}
        </div>
      </div>

      <input
        ref={filesInputRef}
        type="file"
        multiple
        accept="video/*,image/*,.txt,.md"
        className="hidden"
        onChange={(e) => {
          if (e.target.files) void handleIngestFiles(e.target.files);
          e.target.value = "";
        }}
      />
      <input
        ref={folderInputRef}
        type="file"
        multiple
        webkitdirectory=""
        className="hidden"
        onChange={(e) => {
          if (e.target.files) void handleIngestFiles(e.target.files);
          e.target.value = "";
        }}
      />
      <input
        ref={relinkInputRef}
        type="file"
        accept="video/*"
        className="hidden"
        onChange={async (e) => {
          const f = e.target.files?.[0];
          const targetId = relinkRowRef.current;
          e.target.value = "";
          if (!f || !targetId) return;
          const info = await sauApi.intakeMediaFile(f);
          const meta = await extractVideoMetaFromFile(f);
          updateRow(targetId, (r) => ({
            ...r,
            videoPath: info.path,
            videoSha: info.sha256,
            filename: info.filename,
            sizeBytes: info.size_bytes,
            width: meta.width ?? info.width,
            height: meta.height ?? info.height,
            durationSec: meta.durationSec ?? info.duration_sec,
            videoThumbUrl: meta.thumbUrl,
            fileMissing: false,
            rowErrors: r.rowErrors.filter((err) => !err.includes("视频文件")),
            preflight: null,
          }));
        }}
      />

      {notice && (
        <div className="flex items-center justify-between gap-2 rounded-lg border border-border bg-card px-3.5 py-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span>{notice}</span>
            {lastStrippedRowIds.length > 0 && (
              <button
                type="button"
                onClick={() => {
                  const idSet = new Set(lastStrippedRowIds);
                  setRows((prev) =>
                    prev.map((r) => {
                      if (!idSet.has(r.rowId) || !r.rawTitleWithPrefix) return r;
                      bumpRowVersion(r.rowId);
                      return { ...r, title: r.rawTitleWithPrefix, preflight: null };
                    }),
                  );
                  setLastStrippedRowIds([]);
                  setNotice("已恢复标题排序序号");
                }}
                className="font-medium text-primary hover:underline"
              >
                恢复序号
              </button>
            )}
          </div>
          <button type="button" onClick={() => { setNotice(null); setLastStrippedRowIds([]); }} aria-label="关闭提示">
            <X className="h-3.5 w-3.5 text-muted-foreground" />
          </button>
        </div>
      )}
      {error && (
        <div className="rounded-lg bg-rose-50 px-3.5 py-2 text-xs text-rose-700 dark:bg-rose-950/40 dark:text-rose-300">
          {error}
        </div>
      )}

      {/* Bulk edit toolbar */}
      {rows.length > 0 && (
        <Card>
          <CardContent className="space-y-2 py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11px] font-medium text-muted-foreground">
                批量编辑工具（点击「应用到勾选行」后生效）
              </span>
              <Select
                size="sm"
                value={bulkGroupId}
                onChange={setBulkGroupId}
                aria-label="批量账号组"
                className="min-w-[126px]"
                options={[
                  { value: "", label: "保持原账号组" },
                  ...groups.map((g) => ({ value: g.id, label: `账号组：${g.name}` })),
                ]}
              />
              {devDryRunEnabled && (
                <Select
                  size="sm"
                  value={bulkExecutionMode}
                  onChange={(v) => setBulkExecutionMode(v as "dry_run" | "live")}
                  aria-label="批量执行模式"
                  className="min-w-[144px]"
                  options={[
                    { value: "live", label: "正式投稿" },
                    { value: "dry_run", label: "模拟演练（不发布）" },
                  ]}
                />
              )}
              <Select
                size="sm"
                value={bulkTimingMode}
                onChange={(v) => setBulkTimingMode(v as "immediate" | "scheduled")}
                aria-label="批量发布时间"
                className="min-w-[100px]"
                options={[
                  { value: "immediate", label: "立即执行" },
                  { value: "scheduled", label: "定时发布" },
                ]}
              />
              <Select
                size="sm"
                value={bulkAiDeclaration}
                onChange={(v) => setBulkAiDeclaration(v as "keep" | "on" | "off")}
                aria-label="批量 AI 声明"
                className="min-w-[138px]"
                options={[
                  { value: "keep", label: "AI 声明：保持原样" },
                  { value: "on", label: "AI 声明：开启" },
                  { value: "off", label: "AI 声明：关闭" },
                ]}
              />
              <Input
                value={bulkTags}
                onChange={(e) => setBulkTags(e.target.value)}
                placeholder="追加标签（逗号分隔）"
                className="h-8 w-40 text-xs"
              />
              <Input
                value={bulkCategory}
                onChange={(e) => setBulkCategory(e.target.value)}
                placeholder="分类"
                className="h-8 w-24 text-xs"
              />
              <Button type="button" size="sm" variant="secondary" onClick={applyBulkEdits}>
                应用到勾选行
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => setShowScheduleGen(true)}>
                <CalendarClock className="h-3.5 w-3.5" />
                自动排期
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => setShowBulkCopyModal(true)}>
                批量改文案
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={generatingCovers}
                onClick={() => void handleGenerateBulkCovers()}
              >
                {generatingCovers ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ImagePlus className="h-3.5 w-3.5" />}
                批量抽帧生封面
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={generatingCovers}
                onClick={() =>
                  void openZeroCopyPicker(
                    {
                      multiple: true,
                      title: "选择封面图片进行匹配",
                      extensions: ["jpg", "jpeg", "png", "webp"],
                    },
                    (paths) => handleBulkMatchCoverPaths(paths),
                    () => bulkCoverInputRef.current?.click(),
                  )
                }
              >
                批量匹配封面图
              </Button>
              <input
                ref={bulkCoverInputRef}
                type="file"
                multiple
                accept="image/*"
                className="hidden"
                onChange={(e) => {
                  if (e.target.files?.length) void handleBulkMatchCoverFiles(e.target.files);
                  e.target.value = "";
                }}
              />
              <div className="flex flex-wrap items-center gap-1 border-l border-border pl-2">
                {templates.map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => applyTemplateToSelected(t)}
                    className="rounded border border-border bg-surface-subtle px-2 py-1 text-[11px] hover:border-foreground/30"
                  >
                    套用 {t.name}
                  </button>
                ))}
                <button
                  type="button"
                  onClick={() => setShowTemplateManager(true)}
                  className="inline-flex items-center gap-1 rounded border border-dashed border-border px-2 py-1 text-[11px] text-muted-foreground hover:border-foreground/30 hover:text-foreground"
                >
                  <SlidersHorizontal className="h-3 w-3" />
                  管理模板
                </button>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Schedule conflict alert bar */}
      {scheduleConflicts.size > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50/75 px-3.5 py-2 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>
              检测到 {scheduleConflicts.size} 篇定时稿件存在排期冲突（同账号间隔 &lt;15 分钟或同平台 &lt;5 分钟）。
            </span>
          </div>
          <Button type="button" size="sm" variant="outline" onClick={handleResolveScheduleConflicts}>
            一键错峰重排（+30 分钟）
          </Button>
        </div>
      )}

      {/* Main content */}
      {rows.length === 0 ? (
        <Card className="border-dashed py-16 text-center">
          {ingesting ? (
            <div className="flex flex-col items-center gap-2">
              <Loader2 className="h-7 w-7 animate-spin text-primary" />
              <p className="text-sm font-medium">正在读取并匹配封面与文案...</p>
            </div>
          ) : (
            <>
              <Layers className="mx-auto mb-2.5 h-8 w-8 text-muted-foreground/70" />
              <p className="text-sm font-medium">拖入视频或文件夹，一次安排整周发布</p>
              <p className="mt-1 text-xs text-muted-foreground">
                只选视频也能直接导入；封面和简介均为可选，按下方规范摆放可自动识别填写。
              </p>
              <div className="mt-4 flex justify-center gap-2">
                <Button
                  size="sm"
                  onClick={() =>
                    void openZeroCopyPicker(
                      {
                        multiple: true,
                        title: "选择多个视频（可同时选封面和文案）",
                        extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi", "jpg", "jpeg", "png", "webp", "txt", "md", "markdown"],
                      },
                      (paths) => handleIngestNativePaths(paths),
                      () => filesInputRef.current?.click(),
                    )
                  }
                >
                  <UploadCloud className="h-3.5 w-3.5" />
                  选择多个文件
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    void openZeroCopyPicker(
                      {
                        directory: true,
                        title: "选择包含视频的文件夹",
                        extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi", "jpg", "jpeg", "png", "webp", "txt", "md", "markdown"],
                      },
                      (paths) => handleIngestNativePaths(paths),
                      () => folderInputRef.current?.click(),
                    )
                  }
                >
                  <FolderOpen className="h-3.5 w-3.5" />
                  导入文件夹
                </Button>
              </div>
            </>
          )}
        </Card>
      ) : (
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_350px]">
          {/* Left: compact batch table */}
          <Card className="min-w-0">
            <CardHeader className="pb-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <CardTitle className="text-sm">待提交稿件（{rows.length} 篇）</CardTitle>
                  <Badge variant="success">已就绪 {readyRows.length}</Badge>
                  {errorRows.length > 0 && <Badge variant="danger">需修复 {errorRows.length}</Badge>}
                  <Badge variant="outline">待检查 {uncheckedRows.length}</Badge>
                  {needsLoginAccountIds.size > 0 && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={handleRemoveNeedsLoginAccounts}
                    >
                      一键移除 {needsLoginAccountIds.size} 个待登录账号
                    </Button>
                  )}
                </div>
                <span className="text-[11px] text-muted-foreground">点击行在右侧预览编辑</span>
              </div>
            </CardHeader>
            <CardContent className="overflow-x-auto p-0">
              <table className="w-full text-left text-xs">
                <thead className="border-y border-border bg-surface-subtle text-[11px] text-muted-foreground">
                  <tr>
                    <th className="w-9 px-3 py-2">
                      <input
                        type="checkbox"
                        aria-label="全选"
                        checked={rows.length > 0 && rows.every((r) => r.selected)}
                        onChange={(e) =>
                          setRows((prev) => prev.map((r) => ({ ...r, selected: e.target.checked })))
                        }
                      />
                    </th>
                    <th className="px-3 py-2 font-medium">素材与标题</th>
                    <th className="px-3 py-2 font-medium">目标平台</th>
                    <th className="px-3 py-2 font-medium">发布方式 / 时间</th>
                    <th className="px-3 py-2 font-medium">检查状态</th>
                    <th className="w-12 px-2 py-2" />
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/70">
                  {rows.map((row) => {
                    const isActive = activeRow?.rowId === row.rowId;
                    const schedParts = row.scheduledAt ? toLocalParts(row.scheduledAt) : null;
                    const schedError = getRowScheduleError(row);
                    const hasRowIssue =
                      row.rowErrors.length > 0 ||
                      Boolean(schedError) ||
                      (row.preflight !== null && !row.preflight.ok);
                    const firstIssue =
                      row.rowErrors[0] ??
                      schedError ??
                      row.preflight?.accounts.flatMap((a) => a.errors)[0] ??
                      "";
                    const uniquePlatforms = Array.from(
                      new Set(
                        row.accountIds
                          .map((id) => accounts.find((a) => a.id === id)?.platform)
                          .filter((p): p is string => Boolean(p)),
                      ),
                    );
                    const thumb = row.coverPreviewUrl ?? row.videoThumbUrl;
                    const durText = formatDuration(row.durationSec);

                    return (
                      <tr
                        key={row.rowId}
                        onClick={() => setActiveRowId(row.rowId)}
                        className={`cursor-pointer transition-colors ${
                          isActive ? "bg-primary/5" : "hover:bg-surface-subtle/60"
                        } ${row.selected ? "" : "opacity-55"}`}
                      >
                        <td
                          className="px-3 py-2.5 align-middle"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <input
                            type="checkbox"
                            aria-label={`选择 ${row.title || row.filename}`}
                            checked={row.selected}
                            onChange={(e) =>
                              updateRow(row.rowId, (r) => ({ ...r, selected: e.target.checked }))
                            }
                          />
                        </td>
                        <td className="min-w-[230px] px-3 py-2.5 align-middle">
                          <div className="flex items-center gap-2.5">
                            <div className="relative flex h-11 w-16 shrink-0 items-center justify-center overflow-hidden rounded-md border border-border bg-muted">
                              {thumb ? (
                                <img src={thumb} alt={row.title || row.filename} className="h-full w-full object-cover" />
                              ) : (
                                <Film className="h-4 w-4 text-muted-foreground" />
                              )}
                              {durText && (
                                <span className="absolute bottom-0.5 right-0.5 rounded bg-black/70 px-1 text-[9px] font-medium tabular-nums text-white">
                                  {durText}
                                </span>
                              )}
                            </div>
                            <div className="min-w-0">
                              <div className="truncate font-medium text-foreground">
                                {row.title || "未命名稿件"}
                              </div>
                              <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                                <span className="max-w-[140px] truncate" title={row.videoPath}>
                                  {row.filename}
                                </span>
                                {row.width && row.height && (
                                  <span className="tabular-nums">
                                    {row.width}×{row.height}
                                  </span>
                                )}
                              </div>
                            </div>
                          </div>
                        </td>
                        <td className="min-w-[130px] whitespace-nowrap px-3 py-2.5 align-middle">
                          {row.accountIds.length === 0 ? (
                            <Badge variant="danger" className="text-[10px]">
                              未选账号
                            </Badge>
                          ) : (
                            <div className="flex flex-wrap items-center gap-1">
                              {uniquePlatforms.slice(0, 5).map((plat) => (
                                <PlatformIcon key={plat} platform={plat} size="xs" />
                              ))}
                              <span className="ml-0.5 whitespace-nowrap text-[11px] text-muted-foreground">
                                {row.accountIds.length}个账号
                              </span>
                            </div>
                          )}
                        </td>
                        <td className="min-w-[135px] whitespace-nowrap px-3 py-2.5 align-middle text-[11px]">
                          {row.timingMode === "scheduled" ? (
                            schedParts && !schedError ? (
                              <div>
                                <div className="font-medium text-foreground tabular-nums">
                                  {schedParts.date} {schedParts.hour}:{schedParts.minute}
                                </div>
                                <div className="text-[10px] text-muted-foreground">
                                  {row.executionMode === "dry_run" ? "模拟定时" : "定时发布"}
                                </div>
                                {scheduleConflicts.has(row.rowId) && (
                                  <Badge
                                    variant="warning"
                                    className="mt-0.5 text-[10px]"
                                    title={scheduleConflicts.get(row.rowId)?.join("；")}
                                  >
                                    排期冲突
                                  </Badge>
                                )}
                              </div>
                            ) : (
                              <Badge variant="warning" className="text-[10px]">
                                <Clock className="h-3 w-3" />
                                待设置时间
                              </Badge>
                            )
                          ) : row.executionMode === "dry_run" ? (
                            <Badge variant="secondary" className="text-[10px]">
                              模拟演练
                            </Badge>
                          ) : (
                            <span className="font-medium text-foreground">立即发布</span>
                          )}
                        </td>
                        <td className="min-w-[130px] px-3 py-2.5 align-middle">
                          {hasRowIssue ? (
                            <div className="space-y-0.5">
                              <Badge variant="danger" className="text-[10px]">
                                <AlertTriangle className="h-3 w-3" />
                                需修复
                              </Badge>
                              {firstIssue && (
                                <div className="max-w-[160px] truncate text-[10px] text-rose-600 dark:text-rose-400" title={firstIssue}>
                                  {firstIssue}
                                </div>
                              )}
                            </div>
                          ) : !row.preflight ? (
                            <Badge variant="outline" className="text-[10px]">
                              待检查
                            </Badge>
                          ) : (
                            <Badge variant="success" className="text-[10px]">
                              <CheckCircle2 className="h-3 w-3" />
                              通过
                            </Badge>
                          )}
                        </td>
                        <td className="px-2 py-2.5 align-middle" onClick={(e) => e.stopPropagation()}>
                          <Button
                            variant="ghost"
                            size="icon"
                            aria-label="移除该行"
                            onClick={() => {
                              setRows((prev) => {
                                const next = prev.filter((r) => r.rowId !== row.rowId);
                                if (activeRowId === row.rowId) {
                                  setActiveRowId(next[0]?.rowId ?? null);
                                }
                                return next;
                              });
                            }}
                          >
                            <Trash2 className="h-3.5 w-3.5 text-muted-foreground" />
                          </Button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </CardContent>
          </Card>

          {/* Right: live preview & per-row editor panel */}
          {activeRow && (
            <Card className="h-fit xl:sticky xl:top-0">
              <CardHeader className="pb-2.5">
                <CardTitle className="flex items-center justify-between gap-2 text-sm">
                  <span className="truncate">稿件预览与编辑</span>
                  {activeRow.fileMissing && <Badge variant="warning">文件缺失</Badge>}
                </CardTitle>
                <CardDescription className="truncate text-[11px]" title={activeRow.videoPath}>
                  {activeRow.filename}
                  {formatBytes(activeRow.sizeBytes) ? ` · ${formatBytes(activeRow.sizeBytes)}` : ""}
                  {activeRow.width && activeRow.height ? ` · ${activeRow.width}×${activeRow.height}` : ""}
                  {formatDuration(activeRow.durationSec) ? ` · ${formatDuration(activeRow.durationSec)}` : ""}
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-3 text-xs">
                {/* Visual thumbnail preview */}
                <div className="relative aspect-video w-full overflow-hidden rounded-lg border border-border bg-muted">
                  {(previewCoverSlot && activeRow.coverPreviewMap?.[previewCoverSlot]) ||
                  activeRow.coverPreviewUrl ||
                  activeRow.videoThumbUrl ? (
                    <img
                      src={
                        (previewCoverSlot && activeRow.coverPreviewMap?.[previewCoverSlot]) ||
                        activeRow.coverPreviewUrl ||
                        activeRow.videoThumbUrl
                      }
                      alt={activeRow.title || activeRow.filename}
                      className="h-full w-full object-cover"
                    />
                  ) : (
                    <div className="flex h-full flex-col items-center justify-center gap-1 text-muted-foreground">
                      <Film className="h-6 w-6" />
                      <span className="text-[11px]">暂无首帧或封面预览</span>
                    </div>
                  )}
                  <div className="absolute bottom-2 right-2 flex gap-1.5">
                    {activeRow.fileMissing && (
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        onClick={() => {
                          const targetId = activeRow.rowId;
                          relinkRowRef.current = targetId;
                          void openZeroCopyPicker(
                            {
                              multiple: false,
                              title: "重新定位原视频文件",
                              extensions: ["mp4", "mov", "m4v", "mkv", "webm", "avi"],
                            },
                            async (paths) => {
                              const info = await sauApi.inspectLocalMedia(paths[0]);
                              const thumbUrl = (await sauApi.fetchVideoThumbBlobUrl(info.path, { at: 0.5, width: 320 })) ?? undefined;
                              updateRow(targetId, (r) => ({
                                ...r,
                                videoPath: info.path,
                                videoSha: info.sha256,
                                filename: info.filename,
                                sizeBytes: info.size_bytes,
                                width: info.width,
                                height: info.height,
                                durationSec: info.duration_sec,
                                videoThumbUrl: thumbUrl,
                                fileMissing: false,
                                rowErrors: r.rowErrors.filter((err) => !err.includes("视频文件")),
                                preflight: null,
                              }));
                            },
                            () => relinkInputRef.current?.click(),
                          );
                        }}
                      >
                        重定位视频
                      </Button>
                    )}
                    <input
                      ref={rowCoverInputRef}
                      type="file"
                      accept="image/*"
                      className="hidden"
                      onChange={async (e) => {
                        const f = e.target.files?.[0];
                        const targetId = rowCoverTargetRef.current ?? activeRow.rowId;
                        e.target.value = "";
                        if (!f) return;
                        const info = await sauApi.intakeMediaFile(f);
                        const url = URL.createObjectURL(f);
                        const slot: CoverRatioSlot = (info.cover_ratio && info.cover_ratio !== "1:1" ? info.cover_ratio : undefined) ?? classifyCoverRatio(info.width, info.height) ?? "16:9";
                        updateRow(targetId, (r) => {
                          const nextMap: Partial<Record<"16:9" | "4:3" | "3:4" | "default", string>> = {
                            ...(r.coverMap ?? {}),
                            [slot]: info.path,
                          };
                          const nextNameMap: Partial<Record<CoverRatioSlot, string>> = {
                            ...(r.coverNameMap ?? {}),
                            [slot]: info.filename,
                          };
                          const nextPreviewMap: Partial<Record<CoverRatioSlot, string>> = {
                            ...(r.coverPreviewMap ?? {}),
                            [slot]: url,
                          };
                          const nextConflicts = r.coverSlotConflicts ? { ...r.coverSlotConflicts } : undefined;
                          if (nextConflicts && slot in nextConflicts) delete nextConflicts[slot];
                          const primary = pickPrimaryCoverFromMap(nextMap, nextNameMap, nextPreviewMap);
                          return {
                            ...r,
                            coverMap: nextMap,
                            coverNameMap: nextNameMap,
                            coverPreviewMap: nextPreviewMap,
                            coverPath: primary.path || info.path,
                            coverName: primary.name || info.filename,
                            coverPreviewUrl: primary.previewUrl || url,
                            coverSlotConflicts:
                              nextConflicts && Object.keys(nextConflicts).length > 0 ? nextConflicts : undefined,
                            coverCandidates: undefined,
                            rowErrors: r.rowErrors.filter((err) => !err.includes("封面")),
                            preflight: null,
                          };
                        });
                        setPreviewCoverSlot(slot);
                      }}
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const targetId = activeRow.rowId;
                        rowCoverTargetRef.current = targetId;
                        void openZeroCopyPicker(
                          {
                            multiple: false,
                            title: "选择封面图片",
                            extensions: ["jpg", "jpeg", "png", "webp"],
                          },
                          async (paths) => {
                            const info = await sauApi.inspectLocalMedia(paths[0]);
                            const url = (await sauApi.fetchMediaBlobUrl(info.path)) ?? undefined;
                            const slot: CoverRatioSlot = (info.cover_ratio && info.cover_ratio !== "1:1" ? info.cover_ratio : undefined) ?? classifyCoverRatio(info.width, info.height) ?? "16:9";
                            updateRow(targetId, (r) => {
                              const nextMap: Partial<Record<"16:9" | "4:3" | "3:4" | "default", string>> = {
                                ...(r.coverMap ?? {}),
                                [slot]: info.path,
                              };
                              const nextNameMap: Partial<Record<CoverRatioSlot, string>> = {
                                ...(r.coverNameMap ?? {}),
                                [slot]: info.filename,
                              };
                              const nextPreviewMap: Partial<Record<CoverRatioSlot, string>> = {
                                ...(r.coverPreviewMap ?? {}),
                                ...(url ? { [slot]: url } : {}),
                              };
                              const nextConflicts = r.coverSlotConflicts ? { ...r.coverSlotConflicts } : undefined;
                              if (nextConflicts && slot in nextConflicts) delete nextConflicts[slot];
                              const primary = pickPrimaryCoverFromMap(nextMap, nextNameMap, nextPreviewMap);
                              return {
                                ...r,
                                coverMap: nextMap,
                                coverNameMap: nextNameMap,
                                coverPreviewMap: nextPreviewMap,
                                coverPath: primary.path || info.path,
                                coverName: primary.name || info.filename,
                                coverPreviewUrl: primary.previewUrl || url,
                                coverSlotConflicts:
                                  nextConflicts && Object.keys(nextConflicts).length > 0 ? nextConflicts : undefined,
                                coverCandidates: undefined,
                                rowErrors: r.rowErrors.filter((err) => !err.includes("封面")),
                                preflight: null,
                              };
                            });
                            setPreviewCoverSlot(slot);
                          },
                          () => rowCoverInputRef.current?.click(),
                        );
                      }}
                      className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-md border border-border bg-card/90 px-2 text-[11px] font-medium shadow-xs backdrop-blur-xs hover:bg-card"
                    >
                      <ImagePlus className="h-3 w-3" />
                      <span>{activeRow.coverPath ? "换封面" : "设封面"}</span>
                    </button>
                  </div>
                </div>

                {/* Multi-ratio cover slots summary */}
                <div className="grid grid-cols-3 gap-1.5">
                  {COVER_SLOTS_ORDER.map((slot) => {
                    const hasCover = Boolean(activeRow.coverMap?.[slot]);
                    const conflictCount = activeRow.coverSlotConflicts?.[slot]?.length ?? 0;
                    const isPreviewing = previewCoverSlot === slot && hasCover;
                    return (
                      <button
                        key={slot}
                        type="button"
                        onClick={() => {
                          if (hasCover) {
                            setPreviewCoverSlot(isPreviewing ? null : slot);
                          }
                        }}
                        className={`rounded-md border px-2 py-1 text-left transition-colors ${
                          conflictCount > 0
                            ? "border-amber-300 bg-amber-50/70 text-amber-800 dark:border-amber-800 dark:bg-amber-950/30 dark:text-amber-300"
                            : isPreviewing
                              ? "border-primary bg-primary/10 text-foreground"
                              : hasCover
                                ? "border-emerald-200 bg-emerald-50/60 text-emerald-800 hover:border-emerald-300 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-300"
                                : "border-border bg-surface-subtle/50 text-muted-foreground"
                        }`}
                      >
                        <div className="font-mono text-[10px] font-semibold">{slot}</div>
                        <div className="truncate text-[10px]">
                          {conflictCount > 0 ? `${conflictCount}张候选` : hasCover ? "已配" : "未设"}
                        </div>
                      </button>
                    );
                  })}
                </div>

                {/* Per-slot cover conflict pickers */}
                {activeRow.coverSlotConflicts &&
                  COVER_SLOTS_ORDER.map((slot) => {
                    const candidates: CoverCandidateRef[] = (activeRow.coverSlotConflicts?.[slot] ?? []).map((c) => ({
                      path: c.path,
                      name: c.name,
                      previewUrl: c.previewUrl,
                      ratio: c.ratio ?? slot,
                    }));
                    if (candidates.length === 0) return null;
                    return (
                      <div
                        key={`conflict-${slot}`}
                        className="space-y-1.5 rounded-lg border border-amber-300/70 bg-amber-50/60 p-2 dark:border-amber-900 dark:bg-amber-950/30"
                      >
                        <div className="text-[11px] font-medium text-amber-800 dark:text-amber-300">
                          {slot} 封面有 {candidates.length} 张候选，请选择：
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {candidates.map((cand) => (
                            <button
                              key={cand.path}
                              type="button"
                              onClick={() => {
                                updateRow(activeRow.rowId, (r) => {
                                  const nextMap: Partial<Record<"16:9" | "4:3" | "3:4" | "default", string>> = {
                                    ...(r.coverMap ?? {}),
                                    [slot]: cand.path,
                                  };
                                  const nextNameMap: Partial<Record<CoverRatioSlot, string>> = {
                                    ...(r.coverNameMap ?? {}),
                                    [slot]: cand.name,
                                  };
                                  const nextPreviewMap: Partial<Record<CoverRatioSlot, string>> = {
                                    ...(r.coverPreviewMap ?? {}),
                                    ...(cand.previewUrl ? { [slot]: cand.previewUrl } : {}),
                                  };
                                  const nextConflicts = { ...(r.coverSlotConflicts ?? {}) };
                                  delete nextConflicts[slot];
                                  const primary = pickPrimaryCoverFromMap(nextMap, nextNameMap, nextPreviewMap);
                                  return {
                                    ...r,
                                    coverMap: nextMap,
                                    coverNameMap: nextNameMap,
                                    coverPreviewMap: nextPreviewMap,
                                    coverPath: primary.path,
                                    coverName: primary.name,
                                    coverPreviewUrl: primary.previewUrl,
                                    coverSlotConflicts:
                                      Object.keys(nextConflicts).length > 0 ? nextConflicts : undefined,
                                    preflight: null,
                                  };
                                });
                                setPreviewCoverSlot(slot);
                              }}
                              className="flex items-center gap-1.5 rounded border border-border bg-card px-2 py-1 text-[11px] hover:border-primary"
                            >
                              {cand.previewUrl && (
                                <img src={cand.previewUrl} alt={cand.name} className="h-5 w-5 rounded object-cover" />
                              )}
                              <span className="max-w-[120px] truncate">{cand.name}</span>
                            </button>
                          ))}
                        </div>
                      </div>
                    );
                  })}

                {activeRow.coverRatioHints && activeRow.coverRatioHints.length > 0 && (
                  <div className="space-y-0.5 rounded-lg border border-amber-200/80 bg-amber-50/50 px-2.5 py-1.5 text-[11px] text-amber-800 dark:border-amber-900/60 dark:bg-amber-950/25 dark:text-amber-300">
                    {activeRow.coverRatioHints.map((hint, i) => (
                      <div key={`hint-${i}`}>• {hint}</div>
                    ))}
                  </div>
                )}

                {activeRow.coverCandidates && activeRow.coverCandidates.length > 1 && (
                  <div className="space-y-1.5 rounded-lg border border-amber-300/70 bg-amber-50/60 p-2 dark:border-amber-900 dark:bg-amber-950/30">
                    <div className="text-[11px] font-medium text-amber-800 dark:text-amber-300">
                      有多个同名候选封面，请选择：
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {activeRow.coverCandidates.map((cand) => (
                        <button
                          key={cand.path}
                          type="button"
                          onClick={() =>
                            updateRow(activeRow.rowId, (r) => ({
                              ...r,
                              coverPath: cand.path,
                              coverName: cand.name,
                              coverPreviewUrl: cand.previewUrl,
                              coverCandidates: undefined,
                              preflight: null,
                            }))
                          }
                          className="flex items-center gap-1.5 rounded border border-border bg-card px-2 py-1 text-[11px] hover:border-primary"
                        >
                          {cand.previewUrl && (
                            <img src={cand.previewUrl} alt={cand.name} className="h-5 w-5 rounded object-cover" />
                          )}
                          <span className="max-w-[120px] truncate">{cand.name}</span>
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                <div>
                  <div className="mb-1 flex items-center justify-between gap-2">
                    <label className="text-[11px] font-medium text-muted-foreground">标题</label>
                    {activeRow.rawTitleWithPrefix && activeRow.rawTitleWithPrefix !== activeRow.title && (
                      <button
                        type="button"
                        onClick={() =>
                          updateRow(activeRow.rowId, (r) => ({
                            ...r,
                            title: r.rawTitleWithPrefix ?? r.title,
                            titleSource: "manual",
                            preflight: null,
                          }))
                        }
                        className="text-[10px] font-medium text-primary hover:underline"
                      >
                        恢复原序号
                      </button>
                    )}
                  </div>
                  <Input
                    value={activeRow.title}
                    onChange={(e) =>
                      updateRow(activeRow.rowId, (r) => ({
                        ...r,
                        title: e.target.value,
                        titleSource: "manual",
                        preflight: null,
                      }))
                    }
                    className="h-8 text-xs font-medium"
                  />
                  {activeRow.titleSource === "folder" && (
                    <div className="mt-0.5 text-[10px] text-muted-foreground">来自文件夹名称</div>
                  )}
                </div>
                <div>
                  <label className="mb-1 block text-[11px] font-medium text-muted-foreground">简介</label>
                  <Textarea
                    rows={2}
                    value={activeRow.description}
                    onChange={(e) =>
                      updateRow(activeRow.rowId, (r) => ({ ...r, description: e.target.value, preflight: null }))
                    }
                    className="text-xs"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-[11px] font-medium text-muted-foreground">标签</label>
                  <Input
                    value={activeRow.tags}
                    onChange={(e) =>
                      updateRow(activeRow.rowId, (r) => ({
                        ...r,
                        tags: e.target.value,
                        tagsSource: "manual",
                        preflight: null,
                      }))
                    }
                    placeholder="逗号分隔"
                    className="h-8 text-xs"
                  />
                  {activeRow.tagsSource === "folder" && (
                    <div className="mt-0.5 text-[10px] text-muted-foreground">来自文件夹名称</div>
                  )}
                </div>

                {/* Independent per-row execution & timing mode editor */}
                <div className="space-y-2 rounded-lg border border-border bg-surface-subtle/50 p-2.5">
                  <div className="text-[11px] font-medium">
                    {devDryRunEnabled ? "执行模式与时间（单条独立）" : "发布时间（单条独立）"}
                  </div>
                  {devDryRunEnabled && (
                    <div className="grid grid-cols-2 gap-1">
                      {(
                        [
                          { value: "live", label: "正式投稿" },
                          { value: "dry_run", label: "模拟演练" },
                        ] as const
                      ).map((opt) => (
                        <button
                          key={opt.value}
                          type="button"
                          onClick={() =>
                            updateRow(activeRow.rowId, (r) => ({
                              ...r,
                              executionMode: opt.value,
                              preflight: null,
                            }))
                          }
                          className={`rounded border px-2 py-1 text-[11px] font-medium ${
                            activeRow.executionMode === opt.value
                              ? "border-primary bg-primary text-primary-foreground"
                              : "border-border bg-card text-foreground hover:border-foreground/30"
                          }`}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  )}
                  <div className="grid grid-cols-2 gap-1">
                    {(
                      [
                        { value: "immediate", label: "立即执行" },
                        { value: "scheduled", label: "定时发布" },
                      ] as const
                    ).map((opt) => (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() =>
                          updateRow(activeRow.rowId, (r) => ({
                            ...r,
                            timingMode: opt.value,
                            rowErrors: r.rowErrors.filter((e) => !e.includes("排期") && !e.includes("时间")),
                            preflight: null,
                          }))
                        }
                        className={`rounded border px-2 py-1 text-[11px] font-medium ${
                          activeRow.timingMode === opt.value
                            ? "border-primary bg-primary/10 text-foreground ring-1 ring-primary/30"
                            : "border-border bg-card text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                  <div className="flex items-center justify-between pt-1 text-[11px]">
                    <span>AI 生成内容声明</span>
                    <Switch
                      aria-label="此稿件 AI 生成内容声明"
                      checked={activeRow.aiDeclaration}
                      onCheckedChange={(checked) =>
                        updateRow(activeRow.rowId, (r) => ({
                          ...r,
                          aiDeclaration: checked,
                          preflight: null,
                        }))
                      }
                    />
                  </div>
                  {activeRow.timingMode === "scheduled" && (
                    <div className="pt-1">
                      <DateTimePicker
                        size="sm"
                        step5
                        aria-label="单条定时发布时间"
                        date={activeSchedParts?.date ?? toLocalParts(new Date(Date.now() + 86400_000).toISOString()).date}
                        hour={activeSchedParts?.hour ?? "18"}
                        minute={activeSchedParts?.minute ?? "00"}
                        onChange={({ date, hour, minute }) => {
                          const iso = fromLocalParts(date, hour, minute);
                          updateRow(activeRow.rowId, (r) => ({
                            ...r,
                            scheduledAt: iso,
                            rowErrors: r.rowErrors.filter((err) => !err.includes("排期") && !err.includes("时间")),
                            preflight: null,
                          }));
                        }}
                      />
                    </div>
                  )}
                </div>

                {/* Target accounts selector */}
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="font-medium text-muted-foreground">目标账号（{activeRow.accountIds.length}）</span>
                    {groups.length > 0 && (
                      <div className="flex flex-wrap gap-1">
                        {groups.map((g) => (
                          <button
                            key={g.id}
                            type="button"
                            onClick={() => {
                              const excl = new Set(g.excluded_platforms ?? []);
                              const ids = g.account_ids.filter((aid) => {
                                const acc = accounts.find((a) => a.id === aid);
                                return (
                                  acc &&
                                  !excl.has(acc.platform) &&
                                  isPlatformSelectable(acc.platform, policies) &&
                                  supportsVideo(acc.platform)
                                );
                              });
                              updateRow(activeRow.rowId, (r) => ({
                                ...r,
                                accountIds: ids,
                                groupIds: [g.id],
                                rowErrors: r.rowErrors.filter((e) => !e.includes("分组") && !e.includes("账号")),
                                preflight: null,
                              }));
                            }}
                            className="inline-flex items-center gap-1 rounded border border-border bg-secondary px-1.5 py-0.5 text-[10px] hover:border-foreground/30"
                          >
                            <span
                              className="h-1.5 w-1.5 rounded-full"
                              style={{ backgroundColor: getGroupColor(g.id) }}
                            />
                            {g.name}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                  <div className="flex max-h-[120px] flex-wrap gap-1.5 overflow-y-auto pr-1">
                    {accounts.map((acc) => {
                      const selectable = isPlatformSelectable(acc.platform, policies);
                      const canSelect = selectable && supportsVideo(acc.platform);
                      const checked = canSelect && activeRow.accountIds.includes(acc.id);
                      const disabledReason = !selectable
                        ? getPlatformDisabledReason(acc.platform, policies)
                        : undefined;
                      return (
                        <button
                          key={acc.id}
                          type="button"
                          disabled={!canSelect}
                          aria-disabled={!canSelect}
                          title={disabledReason}
                          onClick={() => {
                            if (!canSelect) return;
                            updateRow(activeRow.rowId, (r) => {
                              const next = checked
                                ? r.accountIds.filter((id) => id !== acc.id)
                                : [...r.accountIds, acc.id];
                              return {
                                ...r,
                                accountIds: next,
                                rowErrors: r.rowErrors.filter((e) => !e.includes("分组") && !e.includes("账号")),
                                preflight: null,
                              };
                            });
                          }}
                          className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] disabled:cursor-not-allowed disabled:opacity-45 ${
                            !selectable
                              ? "border-dashed border-border/80 bg-muted/40 text-muted-foreground"
                              : checked
                                ? "border-primary bg-primary/10 font-medium text-foreground"
                                : "border-border text-muted-foreground hover:text-foreground"
                          }`}
                        >
                          <PlatformIcon platform={acc.platform} size="xs" />
                          <span className="max-w-[90px] truncate">{acc.display_name}</span>
                          {!selectable && (
                            <span className="rounded bg-amber-100 px-1 py-0 text-[9px] text-amber-800 dark:bg-amber-950/60 dark:text-amber-200">
                              不可选
                            </span>
                          )}
                          {checked && <Check className="h-3 w-3 text-primary" />}
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* Row errors & preflight details */}
                {(activeRow.rowErrors.length > 0 ||
                  getRowScheduleError(activeRow) ||
                  activeRow.preflight) && (
                  <div className="space-y-1.5 rounded-lg border border-border bg-surface-subtle/50 p-2.5 text-[11px]">
                    {activeRow.rowErrors.map((err, i) => (
                      <div key={`re-${i}`} className="text-rose-600 dark:text-rose-400">
                        • {err}
                      </div>
                    ))}
                    {getRowScheduleError(activeRow) && (
                      <div className="text-rose-600 dark:text-rose-400">
                        • {getRowScheduleError(activeRow)}
                      </div>
                    )}
                    {activeRow.preflight?.accounts.map((item) => (
                      <div key={item.account_id} className="space-y-0.5">
                        {item.errors.map((e, i) => (
                          <div key={`pe-${i}`} className="text-rose-600 dark:text-rose-400">
                            • [{item.display_name}] {e}
                          </div>
                        ))}
                        {item.warnings.map((w, i) => (
                          <div key={`pw-${i}`} className="text-amber-700 dark:text-amber-300">
                            • [{item.display_name}] {w}
                          </div>
                        ))}
                      </div>
                    ))}
                    {activeRow.preflight?.ok &&
                      activeRow.rowErrors.length === 0 &&
                      !getRowScheduleError(activeRow) && (
                        <div className="flex items-center gap-1 font-medium text-emerald-700 dark:text-emerald-300">
                          <CheckCircle2 className="h-3.5 w-3.5" />
                          <span>该稿件检查通过</span>
                        </div>
                      )}
                  </div>
                )}
              </CardContent>
            </Card>
          )}
        </div>
      )}

      {/* Bottom usage guide & naming specification */}
      <BatchNamingGuide
        isEmpty={rows.length === 0}
        autoSmartFill={autoSmartFill}
        onEnableAutoSmartFill={() => {
          setAutoSmartFill(true);
          writeAutoSmartFillSetting(true);
        }}
      />

      {/* Community platform health reminder (non-blocking) */}
      {rows.length > 0 && platformStatus?.enabled && (() => {
        const targetRows = selectedRows.length > 0 ? selectedRows : rows;
        const selectedPlatforms = Array.from(
          new Set(
            targetRows
              .flatMap((r) => r.accountIds)
              .map((id) => accounts.find((a) => a.id === id)?.platform)
              .filter((p): p is string => Boolean(p)),
          ),
        );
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

      {/* Sticky bottom action bar */}
      {rows.length > 0 && (
        <div className="sticky bottom-0 z-30 -mx-2 rounded-xl border border-border bg-card/95 px-4 py-3 shadow-lg backdrop-blur-md">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span className="font-medium text-foreground">共 {rows.length} 篇</span>
              <span>·</span>
              <span className="text-emerald-700 dark:text-emerald-400">已就绪 {readyRows.length}</span>
              <span>·</span>
              <span className={errorRows.length > 0 ? "text-rose-600 dark:text-rose-400" : ""}>
                需修复 {errorRows.length}
              </span>
              <span>·</span>
              <span>待检查 {uncheckedRows.length}</span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                disabled={checking || selectedRows.length === 0}
                onClick={() => void handlePreflightAll()}
              >
                {checking ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ShieldCheck className="h-3.5 w-3.5" />}
                逐条检查
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={selectedRows.length === 0}
                onClick={() => void handleSaveRemainingAsDrafts()}
              >
                存为本地草稿
              </Button>
              <Button
                size="sm"
                disabled={checking || submitting || readyRows.length === 0}
                onClick={() => {
                  setConfirmSnapshotRows(
                    readyRows.map((r) => ({
                      ...r,
                      accountIds: [...r.accountIds],
                      groupIds: [...r.groupIds],
                      rowErrors: [...r.rowErrors],
                    })),
                  );
                  setShowConfirmDialog(true);
                }}
              >
                <Send className="h-3.5 w-3.5" />
                {readyRows.length === 0
                  ? "请先完成检查"
                  : errorRows.length > 0 || uncheckedRows.length > 0
                    ? `仅提交通过项（${readyRows.length} 篇 / ${totalTaskCount} 任务）`
                    : `核对并提交 ${readyRows.length} 篇（${totalTaskCount} 任务）`}
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* P0-3 fix: Grouped final confirmation dialog for batch publish */}
      <Dialog
        open={showConfirmDialog}
        hideCloseButton={submitting}
        onClose={() => {
          if (!submitting) {
            setShowConfirmDialog(false);
            setConfirmSnapshotRows(null);
          }
        }}
        title="批量投稿最终确认"
        description={
          confirmGroups.dry_run.length > 0
            ? "请核对以下即将提交的任务分类、账号数量与排期时间。模拟演练不会真实发布。"
            : "请核对以下即将提交的任务分类、账号数量与排期时间。"
        }
        maxWidthClass="max-w-2xl"
      >
        <div className="space-y-3 text-xs">
          {rows.filter((r) => r.selected).length > frozenRows.length && (
            <div className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
              将仅提交预检通过的 {frozenRows.length} 篇稿件；其余{" "}
              {rows.filter((r) => r.selected).length - frozenRows.length} 篇未通过或待检查稿件会保留在列表中供继续修改。
            </div>
          )}
          {(
            [
              { key: "immediate", label: "立即发布", items: confirmGroups.immediate, badge: "danger" as const },
              { key: "scheduled", label: "定时排期", items: confirmGroups.scheduled, badge: "info" as const },
              { key: "dry_run", label: "模拟演练（不会发布）", items: confirmGroups.dry_run, badge: "secondary" as const },
            ] as const
          )
            .filter((g) => g.items.length > 0)
            .map((grp) => (
              <div key={grp.key} className="space-y-1.5 rounded-lg border border-border p-3">
                <div className="flex items-center justify-between">
                  <Badge variant={grp.badge}>{grp.label}</Badge>
                  <span className="text-muted-foreground">
                    {grp.items.length} 篇 · {grp.items.reduce((s, r) => s + r.accountIds.length, 0)} 个账号任务
                  </span>
                </div>
                <div className="divide-y divide-border/60">
                  {grp.items.map((r) => {
                    const sp = r.scheduledAt ? toLocalParts(r.scheduledAt) : null;
                    const isExp = expandedConfirmIds.includes(r.rowId);
                    return (
                      <div key={r.rowId} className="py-1.5">
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedConfirmIds((prev) =>
                              prev.includes(r.rowId)
                                ? prev.filter((x) => x !== r.rowId)
                                : [...prev, r.rowId],
                            )
                          }
                          className="flex w-full items-center justify-between gap-3 text-left"
                        >
                          <div className="min-w-0">
                            <div className="truncate font-medium">{r.title || r.filename}</div>
                            <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[11px] text-muted-foreground">
                              {Array.from(
                                new Set(r.accountIds.map((id) => accounts.find((a) => a.id === id)?.platform).filter((p): p is string => Boolean(p))),
                              ).map((plat) => (
                                <PlatformIcon key={plat} platform={plat} size="xs" />
                              ))}
                              <span className="ml-1">{r.accountIds.length} 个账号</span>
                              {r.aiDeclaration && <Badge variant="secondary" className="text-[10px]">AI 声明</Badge>}
                              <span className="text-sky-700 dark:text-sky-300">
                                {isExp ? "收起明细" : "展开明细"}
                              </span>
                            </div>
                          </div>
                          <span className="shrink-0 whitespace-nowrap tabular-nums text-[11px] text-muted-foreground">
                            {r.timingMode === "scheduled" && sp
                              ? `${sp.date} ${sp.hour}:${sp.minute}`
                              : grp.key === "dry_run"
                                ? "立即模拟"
                                : "立即发布"}
                          </span>
                        </button>
                        {isExp && (
                          <div className="mt-1.5 space-y-1 rounded-md border border-border/70 bg-surface-subtle/50 p-2 text-[11px]">
                            {r.accountIds.map((aid) => {
                              const acc = accounts.find((a) => a.id === aid);
                              const plat = acc?.platform ?? "";
                              return (
                                <div key={aid} className="flex items-center justify-between gap-2">
                                  <AccountIdentity
                                    account={acc}
                                    accountId={aid}
                                    platform={plat}
                                    displayName={acc?.display_name ?? aid}
                                    size="sm"
                                  />
                                  <span className="text-muted-foreground">
                                    {r.executionMode === "dry_run" ? "模拟" : "正式"} · {r.coverPath ? "已配封面" : "无封面"}
                                  </span>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}

          <div className="flex justify-end gap-2 pt-2">
            <Button
              variant="outline"
              onClick={() => {
                setShowConfirmDialog(false);
                setConfirmSnapshotRows(null);
              }}
              disabled={submitting}
            >
              返回修改
            </Button>
            <Button disabled={submitting || frozenRows.length === 0} onClick={() => void handleSubmitReady()}>
              {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}
              确认提交 {frozenRows.length} 篇（{frozenTaskCount} 个任务）
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Clear list confirm */}
      <Dialog
        open={showClearConfirm}
        onClose={() => setShowClearConfirm(false)}
        title="清空批量列表？"
        description="将移除当前列表中尚未提交的所有稿件记录（不会删除磁盘原文件）。"
      >
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={() => setShowClearConfirm(false)}>
            取消
          </Button>
          <Button
            variant="destructive"
            onClick={() => {
              setRows([]);
              setActiveRowId(null);
              try {
                localStorage.removeItem(BATCH_AUTOSAVE_KEY);
        localStorage.removeItem(LEGACY_BATCH_AUTOSAVE_KEY);
              } catch {
                // ignore
              }
              void sauApi.deleteKv(BATCH_AUTOSAVE_KV_KEY).catch(() => {});
              setShowClearConfirm(false);
            }}
          >
            确认清空
          </Button>
        </div>
      </Dialog>

      {/* Auto-scheduler dialog */}
      <Dialog
        open={showScheduleGen}
        onClose={() => setShowScheduleGen(false)}
        title="自动排期生成器"
        description="按每天发布条数与间隔小时数，为勾选的稿件自动排期。"
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block font-medium">起始日期</label>
              <DatePicker
                value={genStartDate}
                onChange={setGenStartDate}
                aria-label="起始日期"
              />
            </div>
            <div>
              <label className="mb-1 block font-medium">每天首条时间</label>
              <TimePicker
                value={genStartTime}
                onChange={setGenStartTime}
                aria-label="每天首条时间"
              />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1 block font-medium">每天发布条数</label>
              <Input
                type="number"
                min={1}
                max={10}
                value={genPerDay}
                onChange={(e) => setGenPerDay(Number(e.target.value) || 1)}
              />
            </div>
            <div>
              <label className="mb-1 block font-medium">同日间隔（小时）</label>
              <Input
                type="number"
                min={1}
                max={12}
                value={genIntervalHours}
                onChange={(e) => setGenIntervalHours(Number(e.target.value) || 1)}
              />
            </div>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => setShowScheduleGen(false)}>
              取消
            </Button>
            <Button onClick={handleGenerateSchedule}>生成排期</Button>
          </div>
        </div>
      </Dialog>

      {/* Bulk copy editor dialog */}
      <Dialog
        open={showBulkCopyModal}
        onClose={() => setShowBulkCopyModal(false)}
        title="批量修改文案"
        description="对当前已勾选的稿件批量添加标题前后缀、查找替换、调整标签或追加简介尾注。"
        maxWidthClass="max-w-lg"
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="mb-1 block font-medium">标题前缀</label>
              <Input value={copyTitlePrefix} onChange={(e) => setCopyTitlePrefix(e.target.value)} placeholder="如：【干货】" />
            </div>
            <div>
              <label className="mb-1 block font-medium">标题后缀</label>
              <Input value={copyTitleSuffix} onChange={(e) => setCopyTitleSuffix(e.target.value)} placeholder="如：｜第 1 期" />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2.5">
            <div>
              <label className="mb-1 block font-medium">标题查找</label>
              <Input value={copyFindText} onChange={(e) => setCopyFindText(e.target.value)} placeholder="要替换的关键词" />
            </div>
            <div>
              <label className="mb-1 block font-medium">替换为</label>
              <Input value={copyReplaceText} onChange={(e) => setCopyReplaceText(e.target.value)} placeholder="新文本（留空则删除）" />
            </div>
          </div>
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <label className="font-medium">标签调整（逗号分隔）</label>
              <Select
                size="xs"
                value={copyTagsMode}
                onChange={(v) => setCopyTagsMode(v as "append" | "replace")}
                aria-label="标签修改方式"
                className="min-w-[104px]"
                options={[
                  { value: "append", label: "追加标签" },
                  { value: "replace", label: "替换全部标签" },
                ]}
              />
            </div>
            <Input value={copyTagsInput} onChange={(e) => setCopyTagsInput(e.target.value)} placeholder="如：AI, 开源, 教程" />
          </div>
          <div>
            <label className="mb-1 block font-medium">简介尾注（自动换行追加）</label>
            <Textarea
              rows={2}
              value={copyDescSuffix}
              onChange={(e) => setCopyDescSuffix(e.target.value)}
              placeholder="如：关注获取更多开源工具拆解"
            />
          </div>
          {rows.find((r) => r.selected) && (() => {
            const sample = rows.find((r) => r.selected)!;
            let previewTitle = sample.title;
            if (copyFindText) previewTitle = previewTitle.split(copyFindText).join(copyReplaceText);
            previewTitle = `${copyTitlePrefix}${previewTitle}${copyTitleSuffix}`;
            return (
              <div className="rounded-lg border border-border bg-surface-subtle/50 p-2.5 text-[11px]">
                <div className="text-muted-foreground">首条预览：</div>
                <div className="mt-0.5 font-medium text-foreground">{previewTitle || "（空标题）"}</div>
              </div>
            );
          })()}
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => setShowBulkCopyModal(false)}>
              取消
            </Button>
            <Button onClick={applyBulkCopyChanges}>应用到勾选稿件</Button>
          </div>
        </div>
      </Dialog>

      {/* CSV / Excel import dialog */}
      <Dialog
        open={showCsvModal}
        onClose={() => setShowCsvModal(false)}
        title="导入 Excel / CSV 发布计划"
        description="支持直接选择 .xlsx 或 .csv 文件；将严格校验分组名、视频文件路径、封面路径与排期时间，不确定项会标红等待你修正。"
        maxWidthClass="max-w-xl"
      >
        <div className="space-y-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <input
              ref={csvFileInputRef}
              type="file"
              accept=".xlsx,.csv,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
              className="hidden"
              onChange={async (e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (!file) return;
                if (file.name.toLowerCase().endsWith(".xlsx")) {
                  setIngesting(true);
                  setError(null);
                  try {
                    const parsed = await sauApi.parseSpreadsheet(file);
                    setCsvText(parsed.csv_text);
                    setNotice(`已解析 Excel 文件「${parsed.filename}」（共 ${parsed.row_count} 行），请确认内容后点击「校验并导入」。`);
                  } catch (err) {
                    setError(err instanceof Error ? err.message : String(err));
                  } finally {
                    setIngesting(false);
                  }
                } else {
                  const text = await file.text();
                  setCsvText(text);
                }
              }}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => csvFileInputRef.current?.click()}
            >
              <UploadCloud className="h-3.5 w-3.5" />
              选择本地 Excel / CSV 文件
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                const blob = new Blob([CSV_TEMPLATE], { type: "text/csv;charset=utf-8;" });
                const url = URL.createObjectURL(blob);
                const a = document.createElement("a");
                a.href = url;
                a.download = "sadou-batch-template.csv";
                a.click();
                URL.revokeObjectURL(url);
              }}
            >
              <Download className="h-3.5 w-3.5" />
              下载 CSV 模板
            </Button>
          </div>
          <Textarea
            rows={8}
            value={csvText}
            onChange={(e) => {
              setCsvText(e.target.value);
              if (error) setError(null);
            }}
            placeholder={CSV_TEMPLATE}
            className="font-mono text-xs"
          />
          {error && (
            <div
              role="alert"
              className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700 dark:border-rose-900 dark:bg-rose-950/50 dark:text-rose-300"
            >
              {error}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setShowCsvModal(false)}>
              取消
            </Button>
            <Button disabled={ingesting} onClick={() => void handleImportCsv()}>
              {ingesting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
              校验并导入
            </Button>
          </div>
        </div>
      </Dialog>

      <PublishTemplatesDialog
        open={showTemplateManager}
        onClose={() => setShowTemplateManager(false)}
        templates={templates}
        groups={groups}
        defaultContentType="video"
        onRefreshTemplates={onRefreshTemplates}
        onApply={(tpl) => applyTemplateToSelected(tpl)}
        applyLabel="套用到选中稿件"
        canApply={rows.some((r) => r.selected)}
        applyDisabledReason="请先导入并勾选至少 1 篇待发布稿件"
      />
    </div>
  );
}
