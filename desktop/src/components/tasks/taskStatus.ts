import { stripAnsi } from "@/lib/logFormat";
import { PLATFORM_LABELS } from "@/lib/api/types";
import type {
  ContentType,
  PlatformPolicyItem,
  PublishBatch,
  PublishJob,
} from "@/lib/api";

export type DateBucket = "today" | "yesterday" | "earlier";

export const DATE_BUCKET_LABELS: Record<DateBucket, string> = {
  today: "今天",
  yesterday: "昨天",
  earlier: "更早",
};

export const DATE_BUCKET_ORDER: DateBucket[] = ["today", "yesterday", "earlier"];

export type PlatformAggregateState =
  | "error"
  | "warning"
  | "running"
  | "queued"
  | "draft"
  | "success"
  | "dismissed";

export type PublishModeKind = "automatic" | "scheduled" | "draft" | "mixed";

export type ScheduleStrategy = "platform" | "local";
export type ScheduleStrategyKind = "platform" | "local" | "mixed" | null;

export function getBeijingDateKey(dateOrIso: Date | string | null | undefined): string {
  if (!dateOrIso) return "";
  try {
    const dt = typeof dateOrIso === "string" ? new Date(dateOrIso) : dateOrIso;
    if (Number.isNaN(dt.getTime())) return "";
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(dt);
    const y = parts.find((p) => p.type === "year")?.value;
    const m = parts.find((p) => p.type === "month")?.value;
    const d = parts.find((p) => p.type === "day")?.value;
    return y && m && d ? `${y}-${m}-${d}` : "";
  } catch {
    return "";
  }
}

export function getDateBucket(iso: string | null | undefined, now: Date = new Date()): DateBucket {
  const key = getBeijingDateKey(iso);
  if (!key) return "earlier";
  const todayKey = getBeijingDateKey(now);
  if (key === todayKey) return "today";
  const yesterdayKey = getBeijingDateKey(new Date(now.getTime() - 86400_000));
  if (key === yesterdayKey) return "yesterday";
  return "earlier";
}

export function formatBeijingTime(iso: string | null | undefined): string {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).formatToParts(dt);
    const y = parts.find((p) => p.type === "year")?.value ?? "";
    const m = parts.find((p) => p.type === "month")?.value ?? "";
    const d = parts.find((p) => p.type === "day")?.value ?? "";
    const hh = parts.find((p) => p.type === "hour")?.value ?? "";
    const mm = parts.find((p) => p.type === "minute")?.value ?? "";
    return `${y}/${m}/${d} ${hh}:${mm}`;
  } catch {
    return iso;
  }
}

export function formatBeijingTimestamp(iso: string | null | undefined): string {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
    }).formatToParts(dt);
    const y = parts.find((p) => p.type === "year")?.value ?? "";
    const m = parts.find((p) => p.type === "month")?.value ?? "";
    const d = parts.find((p) => p.type === "day")?.value ?? "";
    const hh = parts.find((p) => p.type === "hour")?.value ?? "";
    const mm = parts.find((p) => p.type === "minute")?.value ?? "";
    const ss = parts.find((p) => p.type === "second")?.value ?? "";
    return `${y}/${m}/${d} ${hh}:${mm}:${ss}`;
  } catch {
    return iso;
  }
}

export function formatCompactBeijingTime(
  iso: string | null | undefined,
  bucket: DateBucket,
): string {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    if (bucket === "today" || bucket === "yesterday") {
      return dt.toLocaleTimeString("zh-CN", {
        timeZone: "Asia/Shanghai",
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      });
    }
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Shanghai",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).formatToParts(dt);
    const m = parts.find((p) => p.type === "month")?.value ?? "";
    const d = parts.find((p) => p.type === "day")?.value ?? "";
    const hh = parts.find((p) => p.type === "hour")?.value ?? "";
    const mm = parts.find((p) => p.type === "minute")?.value ?? "";
    return `${m}-${d} ${hh}:${mm}`;
  } catch {
    return iso;
  }
}

export function formatProgressPhase(phase: string, message?: string): string {
  if (message && message.trim()) return message.trim();
  const map: Record<string, string> = {
    preparing: "正在准备素材...",
    launching_engine: "正在启动发布引擎...",
    auth_verified: "登录态校验通过",
    opening_editor: "已打开发布页，准备上传素材",
    uploading: "正在上传素材...",
    uploading_video: "正在上传视频...",
    upload_complete: "素材上传完成",
    setting_cover: "正在设置封面...",
    filling_metadata: "正在填写标题/标签/封面/声明",
    setting_schedule: "正在设置定时发布时间...",
    submitting: "正在提交发布...",
    verifying: "发布已提交，正在核验结果...",
    running: "正在执行...",
  };
  return map[phase] || phase || "正在执行...";
}

export function explainJobError(job: PublishJob): string {
  const raw = stripAnsi(String(job.error_detail || "")).trim();
  const code = job.error_code;
  if (code === "auth_required") {
    return "登录态已过期或无效，请点击「重新登录并继续」。";
  }
  // 用户自己没点发布或关了窗口时，原话已经说清楚了
  const risk = code === "user_input" ? undefined : RISK_SIGNAL_TEXT[String(job.payload?.risk_signal ?? "")];
  if (risk) return risk;
  if (/not found|不存在|找不到/i.test(raw)) {
    return "本地素材文件已移动或被删除，请重新选择文件后重试。";
  }
  if (code === "platform_risk") {
    return raw ? `平台没有让这条发出去：${raw}` : "平台没有让这条发出去，过一会儿再试。";
  }
  if (code === "network") {
    return "网络或代理连接异常，请检查网络设置后重试。";
  }
  if (code === "user_input") {
    return raw || "投稿参数不符合平台要求，请修改后重试。";
  }
  return raw || "执行未完成，请展开「查看技术详情」排查。";
}

export type WaitingKind = "publish" | "confirm" | "check";

/** 等用户做什么：publish = 去窗口点发布，confirm = 在撒豆里确认发布，check = 处理平台的验证。 */
export function waitingKind(job: PublishJob): WaitingKind | null {
  if (job.status !== "waiting_human") return null;
  const reason = (job.payload?.waiting as { reason?: string } | null | undefined)?.reason;
  if (reason === "confirm_publish") return "publish";
  if (reason === "confirm_publish_app") return "confirm";
  return "check";
}

/** 平台风控的情况和用户该怎么做。名单和后台 risk_signals.py 一致。 */
const RISK_SIGNAL_TEXT: Record<string, string> = {
  rate_limited: "平台提示操作太频繁。过几个小时再发，这个账号后面的投稿已经先停下。",
  account_restricted: "平台提示账号受限。先去平台看看通知，这个账号后面的投稿已经先停下。",
  captcha: "平台要求安全验证，还没通过。点「重新发」，在打开的窗口里完成验证。",
  sms_code: "平台要短信验证码，还没填。点「重新发」，在打开的窗口里填上手机收到的验证码。",
};

export function isJobRiskFailure(job: PublishJob): boolean {
  return (
    job.status === "failed" &&
    !isJobDryRun(job) &&
    (job.error_code === "platform_risk" || Boolean(job.payload?.risk_signal))
  );
}

export function isJobDryRun(job: PublishJob): boolean {
  if (Boolean(job.payload?.dry_run)) return true;
  if (job.work_id?.startsWith("dryrun_")) return true;
  if (job.work_url?.includes("dry-run.sadou.local") || job.work_url?.includes("dry-run.sau-desktop.local")) return true;
  return false;
}

export function isBatchDryRun(batch: PublishBatch): boolean {
  return batch.jobs.length > 0 && batch.jobs.every((j) => isJobDryRun(j));
}

export function effectivePublishMode(job: PublishJob, batchScheduledAt?: string | null): string {
  const raw = String(job.payload?.publish_mode ?? "").trim().toLowerCase();
  if (raw) return raw;
  const due = job.payload?.scheduled_at ?? batchScheduledAt;
  return due && String(due).trim() ? "scheduled" : "automatic";
}

export function effectiveScheduleStrategy(
  job: PublishJob,
  batch?: Pick<PublishBatch, "scheduled_at" | "content_type"> | null,
  policies?: Record<string, PlatformPolicyItem>,
): ScheduleStrategy | null {
  const mode = effectivePublishMode(job, batch?.scheduled_at);
  if (Boolean(job.payload?.save_draft) || mode !== "scheduled") return null;
  const raw = String(job.payload?.schedule_strategy ?? "").trim().toLowerCase();
  if (raw === "platform") return "platform";
  if (raw === "local") return "local";
  const pol = policies?.[job.platform];
  if (!pol) return null;
  if (!pol.supports_platform_schedule) return "local";
  if (Array.isArray(pol.scheduled_content_types)) {
    const ct = (
      String(job.payload?.content_type ?? batch?.content_type ?? "video")
        .trim()
        .toLowerCase() || "video"
    ) as ContentType;
    return pol.scheduled_content_types.includes(ct) ? "platform" : "local";
  }
  return "platform";
}

export function scheduleStrategyLabel(strategy: ScheduleStrategy | null): string {
  if (strategy === "platform") return "平台定时";
  if (strategy === "local") return "本机定时";
  return "定时发布";
}

export function isJobUnconfirmed(job: PublishJob): boolean {
  return (
    job.status === "success" &&
    String(job.payload?.verification_status ?? "").toLowerCase() === "unconfirmed"
  );
}

export function isJobDraftSaved(job: PublishJob): boolean {
  return (
    job.status === "success" &&
    !isJobDryRun(job) &&
    !Boolean(job.payload?.draft_published) &&
    (Boolean(job.payload?.save_draft) ||
      String(job.payload?.publish_mode ?? "").toLowerCase() === "manual")
  );
}

export function isJobAttentionDismissed(job: PublishJob): boolean {
  return Boolean(job.attention_dismissed) || Boolean(job.payload?.attention_dismissed);
}

export function isJobDismissibleAttention(job: PublishJob): boolean {
  return (
    !isJobDryRun(job) &&
    !isJobAttentionDismissed(job) &&
    (["failed", "unknown"].includes(job.status) || isJobUnconfirmed(job))
  );
}

export function isJobAttention(job: PublishJob): boolean {
  return (
    !isJobDryRun(job) &&
    !isJobAttentionDismissed(job) &&
    (["failed", "unknown", "waiting_human"].includes(job.status) || isJobUnconfirmed(job))
  );
}

export function isJobActive(job: PublishJob): boolean {
  return ["draft", "validating", "queued", "running", "waiting_human"].includes(job.status);
}

export function humanStatusBadge(
  job: PublishJob,
  batchScheduledAt?: string | null,
  policies?: Record<string, PlatformPolicyItem>,
  batchContentType?: ContentType | null,
): {
  label: string;
  variant: "success" | "warning" | "danger" | "info" | "secondary" | "outline";
  title?: string;
} {
  const strategy = effectiveScheduleStrategy(
    job,
    {
      scheduled_at: batchScheduledAt ?? null,
      content_type: batchContentType ?? "video",
    },
    policies,
  );
  if (isJobDryRun(job)) {
    return job.status === "success"
      ? { label: "演练完成", variant: "secondary" }
      : job.status === "failed"
        ? { label: "演练失败", variant: "danger" }
        : { label: "模拟执行中", variant: "outline" };
  }
  if (Boolean(job.payload?.draft_published)) {
    return { label: "投稿成功", variant: "success" };
  }
  if (isJobDraftSaved(job)) {
    return { label: "等你确认", variant: "warning" };
  }
  if (job.status === "queued" && job.paused) {
    return { label: "已暂停", variant: "warning" };
  }
  if (job.status === "success") {
    const verStatus = String(job.payload?.verification_status ?? "").toLowerCase();
    if (verStatus === "unconfirmed") {
      return isJobAttentionDismissed(job)
        ? { label: "未确认（已忽略）", variant: "secondary" }
        : { label: "待确认", variant: "warning" };
    }
    if (
      (effectivePublishMode(job, batchScheduledAt) === "scheduled" &&
        strategy !== "local") ||
      verStatus === "scheduled"
    ) {
      if (strategy === "platform") {
        return {
          label: "平台已定时",
          variant: "success",
          title: "已上传至平台原生定时排期，到点由平台发布，可关闭软件",
        };
      }
      return {
        label: "已定时",
        variant: "success",
        title: "已提交定时排期",
      };
    }
    return { label: "投稿成功", variant: "success" };
  }
  switch (job.status) {
    case "running":
    case "validating":
      return { label: "执行中", variant: "info" };
    case "waiting_human":
      return waitingKind(job) === "check"
        ? { label: "等你验证", variant: "warning" }
        : { label: "等你发布", variant: "warning" };
    case "unknown":
      return isJobAttentionDismissed(job)
        ? { label: "不确定（已忽略）", variant: "secondary" }
        : { label: "不确定", variant: "warning" };
    case "failed":
      if (isJobAttentionDismissed(job)) {
        return { label: "失败（已忽略）", variant: "secondary" };
      }
      return job.error_code === "auth_required"
        ? { label: "登录已过期", variant: "danger" }
        : { label: "投稿失败", variant: "danger" };
    case "cancelled":
      return { label: "已取消", variant: "secondary" };
    default:
      if (effectivePublishMode(job, batchScheduledAt) === "scheduled") {
        if (strategy === "platform") {
          return {
            label: "待上传排期",
            variant: "outline",
            title: "排队中，将上传至平台原生定时排期",
          };
        }
        if (strategy === "local") {
          return {
            label: "本机待执行",
            variant: "outline",
            title: "本机定时：到点后由本机自动上传，需保持软件运行",
          };
        }
        return { label: "待定时执行", variant: "outline" };
      }
      return { label: "排队中", variant: "outline" };
  }
}

export function describeJobDetailText(
  job: PublishJob,
  batch?: Pick<PublishBatch, "scheduled_at" | "content_type"> | null,
  policies?: Record<string, PlatformPolicyItem>,
): string {
  if (job.status === "unknown") {
    return `先去${PLATFORM_LABELS[job.platform] ?? "平台"}看一眼，这条发出去了吗？`;
  }
  if (waitingKind(job) === "publish") {
    return "内容填好了。去窗口看一遍，没问题就点发布。";
  }
  if (waitingKind(job) === "confirm") {
    return "视频已准备好。这个平台没有网页窗口，在这里确认发布。";
  }
  if (job.status === "waiting_human") {
    return stripAnsi(job.error_detail || "等待扫码或人工安全验证完成...");
  }
  if (job.status === "failed") {
    return explainJobError(job);
  }
  if (job.status === "queued") {
    const dueRaw = String(job.payload?.scheduled_at ?? batch?.scheduled_at ?? "").trim();
    const dueText = dueRaw ? formatBeijingTime(dueRaw) : "";
    const strategy = effectiveScheduleStrategy(job, batch, policies);
    const isSched = effectivePublishMode(job, batch?.scheduled_at) === "scheduled";
    if (job.paused) {
      return dueText ? `原定 ${dueText}` : "等待手动恢复";
    }
    if (!isSched) {
      return "等待执行";
    }
    if (strategy === "platform") {
      return dueText ? `计划 ${dueText}` : "等待上传排期";
    }
    if (strategy === "local") {
      if (job.payload?.commit_mode !== "auto") {
        return dueText ? `${dueText} 填好后提醒你点发布` : "到点填好后提醒你点发布";
      }
      return dueText ? `${dueText} 自动发布` : "等待到点发布";
    }
    return dueText ? `计划 ${dueText}` : "等待定时发布";
  }
  if (job.error_detail) {
    return stripAnsi(job.error_detail);
  }
  if (isJobDryRun(job)) {
    return "仅模拟流程，未联网发布";
  }
  if (isJobDraftSaved(job)) {
    return "内容已填好，等你确认。";
  }
  if (
    job.status === "success" &&
    effectivePublishMode(job, batch?.scheduled_at) === "scheduled"
  ) {
    const dueRaw = String(job.payload?.scheduled_at ?? batch?.scheduled_at ?? "").trim();
    const dueText = dueRaw ? formatBeijingTime(dueRaw) : "";
    const strategy = effectiveScheduleStrategy(job, batch, policies);
    if (!dueText) {
      return `完成于 ${formatBeijingTime(job.updated_at)}`;
    }
    if (strategy === "local") {
      return `${dueText} 本机定时发布`;
    }
    return `${dueText} 发布`;
  }
  if (job.status === "success") {
    return `完成于 ${formatBeijingTime(job.updated_at)}`;
  }
  return `更新于 ${formatBeijingTime(job.updated_at)}`;
}

export interface BatchSummary {
  total: number;
  ok: number;
  unconfirmed: number;
  draftSaved: number;
  running: number;
  queued: number;
  paused: number;
  waitingHuman: number;
  unknown: number;
  failed: number;
  cancelled: number;
  dismissed: number;
  scheduledQueued: number;
  scheduledDone: number;
  attention: number;
  dismissibleAttention: number;
  hasScheduled: boolean;
  publishModeKind: PublishModeKind;
  scheduleStrategyKind: ScheduleStrategyKind;
  platformScheduledCount: number;
  localScheduledCount: number;
  scheduledPreview: string | null;
  platforms: string[];
  platformStates: Record<string, PlatformAggregateState>;
  activeJob: PublishJob | null;
  primaryCta: "去发布" | "去验证" | "去确认" | "重新登录" | "重选文件" | "处理失败" | null;
  isDry: boolean;
  isActive: boolean;
  isAttention: boolean;
  isFinished: boolean;
  canDelete: boolean;
}

const STATE_PRIORITY: Record<PlatformAggregateState, number> = {
  error: 6,
  warning: 5,
  running: 4,
  queued: 3,
  draft: 2,
  success: 1,
  dismissed: 0,
};

export function summarizeBatch(
  batch: PublishBatch,
  policies?: Record<string, PlatformPolicyItem>,
): BatchSummary {
  const jobs = batch.jobs || [];
  const total = jobs.length;
  const isDry = isBatchDryRun(batch);

  let ok = 0;
  let unconfirmed = 0;
  let draftSaved = 0;
  let running = 0;
  let queued = 0;
  let paused = 0;
  let waitingHuman = 0;
  let unknown = 0;
  let failed = 0;
  let cancelled = 0;
  let dismissed = 0;
  let scheduledQueued = 0;
  let scheduledDone = 0;
  let platformScheduledCount = 0;
  let localScheduledCount = 0;
  let attention = 0;
  let dismissibleAttention = 0;
  let activeJob: PublishJob | null = null;
  // The earliest time of its posts. A post that was moved carries its own time, the batch keeps the old one.
  let scheduledPreview: string | null = null;

  const modeSet = new Set<"automatic" | "scheduled" | "draft">();
  const platforms: string[] = [];
  const platformSeen = new Set<string>();
  const platformStates: Record<string, PlatformAggregateState> = {};

  for (const job of jobs) {
    const mode = effectivePublishMode(job, batch.scheduled_at);
    const strat = effectiveScheduleStrategy(job, batch, policies);
    const isDraftMode =
      Boolean(job.payload?.save_draft) || mode === "manual";
    if (isDraftMode) {
      modeSet.add("draft");
    } else if (mode === "scheduled") {
      modeSet.add("scheduled");
      if (strat === "platform") platformScheduledCount += 1;
      else if (strat === "local") localScheduledCount += 1;
    } else {
      modeSet.add("automatic");
    }

    if (mode === "scheduled") {
      const due = String(job.payload?.scheduled_at ?? batch.scheduled_at ?? "").trim();
      if (due && (!scheduledPreview || new Date(due).getTime() < new Date(scheduledPreview).getTime())) {
        scheduledPreview = due;
      }
    }

    if (!platformSeen.has(job.platform)) {
      platformSeen.add(job.platform);
      platforms.push(job.platform);
    }

    const dry = isJobDryRun(job);
    const isDismissed = !dry && isJobAttentionDismissed(job);
    let jState: PlatformAggregateState = "queued";

    if (job.status === "running" || job.status === "validating") {
      running += 1;
      jState = "running";
      if (!activeJob) activeJob = job;
    } else if (job.status === "waiting_human") {
      waitingHuman += 1;
      if (!dry) attention += 1;
      jState = "warning";
    } else if (job.status === "unknown") {
      if (isDismissed) {
        dismissed += 1;
        jState = "dismissed";
      } else {
        unknown += 1;
        if (!dry) {
          attention += 1;
          dismissibleAttention += 1;
        }
        jState = "warning";
      }
    } else if (job.status === "failed") {
      if (isDismissed) {
        dismissed += 1;
        jState = "dismissed";
      } else {
        failed += 1;
        if (!dry) {
          attention += 1;
          dismissibleAttention += 1;
        }
        jState = "error";
      }
    } else if (job.status === "cancelled") {
      cancelled += 1;
      jState = "queued";
    } else if (job.status === "queued" || job.status === "draft") {
      queued += 1;
      if (job.paused) paused += 1;
      if (mode === "scheduled") scheduledQueued += 1;
      jState = "queued";
    } else if (job.status === "success") {
      const verStatus = String(job.payload?.verification_status ?? "").toLowerCase();
      if (isJobDraftSaved(job)) {
        draftSaved += 1;
        jState = "draft";
      } else if (!dry && verStatus === "unconfirmed") {
        if (isDismissed) {
          dismissed += 1;
          jState = "dismissed";
        } else {
          unconfirmed += 1;
          attention += 1;
          dismissibleAttention += 1;
          jState = "warning";
        }
      } else {
        ok += 1;
        jState = "success";
        if (
          (mode === "scheduled" && strat !== "local") ||
          verStatus === "scheduled"
        ) {
          scheduledDone += 1;
        }
      }
    }

    const prevState = platformStates[job.platform];
    if (!prevState || STATE_PRIORITY[jState] > STATE_PRIORITY[prevState]) {
      platformStates[job.platform] = jState;
    }
  }

  let primaryCta: BatchSummary["primaryCta"] = null;
  if (!isDry) {
    if (waitingHuman > 0) {
      primaryCta = jobs.some((j) => waitingKind(j) === "check") ? "去验证" : "去发布";
    } else if (unknown > 0) {
      primaryCta = "去确认";
    } else if (failed > 0) {
      const hasAuth = jobs.some(
        (j) => j.status === "failed" && !isJobAttentionDismissed(j) && j.error_code === "auth_required",
      );
      const hasMissingFile = jobs.some(
        (j) =>
          j.status === "failed" &&
          !isJobAttentionDismissed(j) &&
          Boolean(j.error_detail) &&
          /not found|不存在|找不到/i.test(j.error_detail || ""),
      );
      primaryCta = hasAuth ? "重新登录" : hasMissingFile ? "重选文件" : "处理失败";
    } else if (unconfirmed > 0) {
      primaryCta = null;
    }
  }

  const hasScheduled = modeSet.has("scheduled");
  const publishModeKind: PublishModeKind =
    modeSet.size > 1
      ? "mixed"
      : modeSet.has("scheduled")
        ? "scheduled"
        : modeSet.has("draft")
          ? "draft"
          : "automatic";
  const scheduleStrategyKind: ScheduleStrategyKind =
    platformScheduledCount > 0 && localScheduledCount > 0
      ? "mixed"
      : platformScheduledCount > 0
        ? "platform"
        : localScheduledCount > 0
          ? "local"
          : null;

  const isActive = jobs.some((j) => ["running", "validating", "queued"].includes(j.status));
  const isAttention = attention > 0;
  const isFinished = !isActive && !isAttention;
  const canDelete = !jobs.some((j) => isJobActive(j));

  return {
    total,
    ok,
    unconfirmed,
    draftSaved,
    running,
    queued,
    paused,
    waitingHuman,
    unknown,
    failed,
    cancelled,
    dismissed,
    scheduledQueued,
    scheduledDone,
    attention,
    dismissibleAttention,
    hasScheduled,
    publishModeKind,
    scheduleStrategyKind,
    platformScheduledCount,
    localScheduledCount,
    scheduledPreview,
    platforms,
    platformStates,
    activeJob,
    primaryCta,
    isDry,
    isActive,
    isAttention,
    isFinished,
    canDelete,
  };
}

/** One plain phrase for what a post needs from the user, e.g. "抖音要验证". */
export function describeAttention(batch: Pick<PublishBatch, "jobs">): string {
  const jobs = batch.jobs.filter(isJobAttention);
  const need = (job: PublishJob) =>
    job.status === "waiting_human"
      ? waitingKind(job) === "check"
        ? "要验证"
        : "等你点发布"
      : job.status === "failed"
        ? job.error_code === "auth_required"
          ? "要重新登录"
          : "没发成功"
        : "不确定发没发";
  const needs = new Set(jobs.map(need));
  if (needs.size !== 1) return `${jobs.length} 个账号要处理`;
  const [text] = needs;
  const platforms = new Set(jobs.map((j) => j.platform));
  return platforms.size === 1
    ? `${PLATFORM_LABELS[jobs[0].platform] ?? jobs[0].platform}${text}`
    : `${jobs.length} 个账号${text}`;
}
