/**
 * Sadou Transparent Telemetry & 23-Platform Live Status Worker
 * Source: https://github.com/makergain-labs/social-auto-upload-desktop/tree/main/telemetry-worker
 * License: MIT
 *
 * Privacy guarantees:
 * - CF-Connecting-IP is ONLY hashed transiently in memory with a daily salt for edge rate limiting
 *   (never logged, never returned, never persisted to D1). Zero cookies or user/machine IDs.
 * - Strict payload size cap (4096 bytes) read via streaming byte reader.
 * - 60s edge cache (caches.default) for status queries to protect D1 read quota.
 * - Only stores aggregated hourly counters (publish_hourly_stats) and deduplicated, double-redacted
 *   crash summaries (crash_groups). Automatically purges rows older than 14 days.
 */

import { BEAN_BODY, SEEDS } from "../../desktop/src/assets/brandMark.ts";

export const MAX_BODY_BYTES = 4096;
export const GITHUB_REPO_URL = "https://github.com/makergain-labs/social-auto-upload-desktop";
export const WORKER_SOURCE_URL = `${GITHUB_REPO_URL}/tree/main/telemetry-worker`;
export const GITHUB_LATEST_RELEASE_API =
  "https://api.github.com/repos/makergain-labs/social-auto-upload-desktop/releases/latest";
const RELEASE_CACHE_KEY = "https://sadou-status.makergain.com/__cache/latest-release";
const STATUS_CACHE_PREFIX = "https://sadou-status.makergain.com/__cache/status-v4";
export const RETENTION_DAYS = 14;

export const PLATFORMS = [
  { key: "douyin", display_name: "抖音", region: "domestic", high_risk: false },
  { key: "tencent", display_name: "视频号", region: "domestic", high_risk: false },
  { key: "bilibili", display_name: "B 站", region: "domestic", high_risk: false },
  { key: "kuaishou", display_name: "快手", region: "domestic", high_risk: false },
  { key: "baijiahao", display_name: "百家号", region: "domestic", high_risk: false },
  { key: "toutiao", display_name: "今日头条", region: "domestic", high_risk: false },
  { key: "wechat", display_name: "微信公众号", region: "domestic", high_risk: false },
  { key: "weibo", display_name: "微博", region: "domestic", high_risk: false },
  { key: "dayu", display_name: "大鱼号", region: "domestic", high_risk: false },
  { key: "zhihu", display_name: "知乎", region: "domestic", high_risk: false },
  { key: "alipay", display_name: "支付宝生活号", region: "domestic", high_risk: false },
  { key: "hupu", display_name: "虎扑", region: "domestic", high_risk: false },
  { key: "xueqiu", display_name: "雪球", region: "domestic", high_risk: false },
  { key: "xiaohongshu", display_name: "小红书", region: "domestic", high_risk: true },
  { key: "youtube", display_name: "YouTube", region: "overseas", high_risk: false },
  { key: "tiktok", display_name: "TikTok", region: "overseas", high_risk: false },
  { key: "instagram", display_name: "Instagram", region: "overseas", high_risk: false },
  { key: "facebook", display_name: "Facebook 个人", region: "overseas", high_risk: false },
  { key: "facebook-page", display_name: "Facebook 专页", region: "overseas", high_risk: false },
  { key: "x", display_name: "X / Twitter", region: "overseas", high_risk: false },
  { key: "threads", display_name: "Threads", region: "overseas", high_risk: false },
  { key: "iqiyi", display_name: "爱奇艺", region: "domestic", high_risk: false },
  { key: "xiaoyuzhou", display_name: "小宇宙", region: "domestic", high_risk: false },
];

export const PLATFORM_MAP = new Map(PLATFORMS.map((p) => [p.key, p]));
export const VALID_CONTENT_TYPES = new Set(["video", "image_note", "article", "audio"]);
export const VALID_OUTCOMES = new Set(["success", "failed", "unknown"]);
export const VALID_PUBLISH_MODES = new Set(["manual", "auto"]);
// 固定名单，和桌面端 risk_signals.py 一致；名单外的内容一律不收。
export const VALID_RISK_SIGNALS = new Set([
  "rate_limited",
  "account_restricted",
  "captcha",
  "sms_code",
  "content_rejected",
  "no_views",
  "removed",
  "warned",
  "account_limited",
]);

export const VALID_ERROR_CODES = new Set([
  "user_input",
  "auth_required",
  "platform_risk",
  "engine_bug",
  "network",
]);
export const VALID_OS_ARCH = new Set([
  "macos-arm64",
  "macos-x86_64",
  "windows-x64",
  "linux-x64",
  "unknown",
]);
export const VALID_CRASH_SOURCES = new Set(["daemon", "runner", "frontend", "scheduler"]);

const VERSION_RE = /^[A-Za-z0-9][A-Za-z0-9._+-]{0,31}$/;
const SEMVER_RE = /^(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?/;
const FINGERPRINT_RE = /^[a-f0-9]{16,64}$/;
const SECRET_KV_RE =
  /(access[_-]?token|refresh[_-]?token|oauth[_-]?token|oauth[_-]?signature|cookie[_-]?info|sessdata|bili[_-]?jct|session[_-]?id|client[_-]?secret|api[_-]?key|keychain[_-]?ref|authorization|token|cookie|secret|password)\s*[:=]\s*['"]?[^\s,'";}&]+/gi;

const WINDOW_HOURS = {
  "24h": 24,
  "7d": 24 * 7,
  "14d": 24 * 14,
};

function normalizeWindowKey(raw) {
  if (raw === "30d") return "14d";
  return Object.hasOwn(WINDOW_HOURS, raw) ? raw : "24h";
}

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, HEAD, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
};

function jsonResponse(data, status = 200, extraHeaders = {}, isHead = false) {
  return new Response(isHead ? null : JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...CORS_HEADERS,
      ...extraHeaders,
    },
  });
}

export function hourBucketUtc(date = new Date()) {
  const iso = date.toISOString();
  return `${iso.slice(0, 13)}:00:00Z`;
}

export function dayBucketUtc(date = new Date()) {
  return date.toISOString().slice(0, 10);
}

export function sanitizeVersion(raw) {
  if (typeof raw !== "string") return "unknown";
  const cleaned = raw.trim().replace(/^[vV]/, "");
  return VERSION_RE.test(cleaned) ? cleaned : "unknown";
}

export function parseSemverParts(raw) {
  const clean = sanitizeVersion(raw);
  const m = SEMVER_RE.exec(clean);
  if (!m) return null;
  const core = [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4] || 0)];
  const pre = m[5] ? m[5].split(".").map((p) => (/^\d+$/.test(p) ? Number(p) : p.toLowerCase())) : null;
  return { core, pre };
}

export function compareVersionsDesc(a, b) {
  const pa = parseSemverParts(a);
  const pb = parseSemverParts(b);
  if (pa && pb) {
    for (let i = 0; i < 4; i++) {
      if (pa.core[i] !== pb.core[i]) return pb.core[i] - pa.core[i];
    }
    if (!pa.pre && !pb.pre) return 0;
    if (!pa.pre) return -1;
    if (!pb.pre) return 1;
    const len = Math.max(pa.pre.length, pb.pre.length);
    for (let i = 0; i < len; i++) {
      const ta = pa.pre[i];
      const tb = pb.pre[i];
      if (ta === undefined) return 1;
      if (tb === undefined) return -1;
      if (ta === tb) continue;
      if (typeof ta === "number" && typeof tb === "number") return tb - ta;
      return String(tb).localeCompare(String(ta));
    }
    return 0;
  }
  if (pa) return -1;
  if (pb) return 1;
  return String(b).localeCompare(String(a));
}

export function isNewerVersion(candidate, current) {
  if (!candidate || !current) return false;
  if (candidate === current) return false;
  const pa = parseSemverParts(candidate);
  const pb = parseSemverParts(current);
  if (!pa || !pb) return false;
  return compareVersionsDesc(candidate, current) < 0;
}

export function sanitizeOsArch(raw) {
  if (typeof raw !== "string") return "unknown";
  const val = raw.trim().toLowerCase();
  return VALID_OS_ARCH.has(val) ? val : "unknown";
}

export function redactSummary(raw, maxLen = 240) {
  if (typeof raw !== "string") return "";
  let out = raw;
  out = out.replace(/Bearer\s+[A-Za-z0-9._\-+/=]+/gi, "Bearer <REDACTED>");
  out = out.replace(/(https?|socks5h?):\/\/([^:/@\s]+):([^@\s]+)@/gi, "$1://$2:***@");
  out = out.replace(/(https?:\/\/[^\s?#]+)\?[^\s#]*/gi, "$1?<REDACTED>");
  out = out.replace(SECRET_KV_RE, "$1=<REDACTED>");
  out = out.replace(/\/Users\/[^/\s'"]+/g, "<USER_HOME>");
  out = out.replace(/\/home\/[^/\s'"]+/g, "<USER_HOME>");
  out = out.replace(/[A-Za-z]:\\Users\\[^\\\s'"]+/g, "<USER_HOME>");
  out = out.replace(
    /\b(?:yt_channel|fbpage|fb_uid|x_uid|ig_uid|tt_uid|acc|uid|user_id|owner_id|account_id|page_id)[:=\s#_-]+[A-Za-z0-9_-]{3,}/gi,
    "<ACCOUNT_ID>",
  );
  out = out.replace(/(?<![\w.])@[A-Za-z0-9_.-]{2,}/g, "<HANDLE>");
  out = out.replace(/\b\d{6,}\b/g, "<ID>");
  out = out.replace(/\s+/g, " ").trim();
  if (out.length > maxLen) out = out.slice(0, maxLen);
  return out;
}

export async function sha256Hex(input) {
  const bytes = new TextEncoder().encode(input);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

/**
 * Compute an ephemeral, daily-salted hash key for edge rate limiting.
 * Raw IP is never logged, returned, or stored.
 */
export async function computeRateLimitKey(request, prefix, now = new Date()) {
  const ip = request.headers.get("cf-connecting-ip") || "anon";
  const digest = await sha256Hex(`${prefix}|${dayBucketUtc(now)}|${ip}`);
  return digest.slice(0, 24);
}

async function checkIngestRateLimit(request, env, prefix, now = new Date()) {
  if (!env?.INGEST_LIMITER || typeof env.INGEST_LIMITER.limit !== "function") {
    return null;
  }
  const key = await computeRateLimitKey(request, prefix, now);
  const outcome = await env.INGEST_LIMITER.limit({ key });
  if (!outcome?.success) {
    return jsonResponse(
      { error: "Rate limit exceeded" },
      429,
      { "Retry-After": "60" }
    );
  }
  return null;
}

export async function getCachedStatusPayload(
  env,
  windowParam = "24h",
  versionParam = "all",
  clientParam = "",
  now = new Date(),
  options = {}
) {
  const windowKey = normalizeWindowKey(windowParam);
  const rawVersion = typeof versionParam === "string" ? versionParam.trim() : "";
  const sanitizedReqVer = rawVersion && rawVersion !== "all" ? sanitizeVersion(rawVersion) : "all";
  const selectedVersion = sanitizedReqVer === "unknown" ? "all" : sanitizedReqVer;

  const rawClientVer = typeof clientParam === "string" ? clientParam.trim() : "";
  const sanitizedClientVer = rawClientVer ? sanitizeVersion(rawClientVer) : "unknown";
  const clientVersion = sanitizedClientVer === "unknown" ? null : sanitizedClientVer;

  const cacheKey = `${STATUS_CACHE_PREFIX}?window=${encodeURIComponent(windowKey)}&version=${encodeURIComponent(selectedVersion)}`;
  const useCache = options.latestRelease === undefined && options.useEdgeCache !== false;
  let cache = null;
  if (useCache) {
    try {
      if (typeof caches !== "undefined" && caches?.default) {
        cache = caches.default;
        const hit = await cache.match(cacheKey);
        if (hit) {
          const cachedPayload = await hit.json();
          return {
            payload: { ...cachedPayload, client_version: clientVersion },
            cacheHit: true,
          };
        }
      }
    } catch {
      cache = null;
    }
  }

  const latestRelease =
    options.latestRelease !== undefined
      ? options.latestRelease
      : await fetchLatestRelease(options.fetcher || fetch);
  const basePayload = await buildStatusPayload(env, windowKey, now, {
    version: selectedVersion,
    clientVersion: "",
    latestRelease,
  });

  if (cache) {
    try {
      await cache.put(
        cacheKey,
        new Response(JSON.stringify(basePayload), {
          headers: {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "public, max-age=60",
          },
        })
      );
    } catch {
      // Ignore cache write errors
    }
  }

  return {
    payload: { ...basePayload, client_version: clientVersion },
    cacheHit: false,
  };
}

export async function fetchLatestRelease(fetcher = fetch) {
  let cache = null;
  try {
    if (typeof caches !== "undefined" && caches?.default) {
      cache = caches.default;
      const hit = await cache.match(RELEASE_CACHE_KEY);
      if (hit) {
        const cachedData = await hit.json();
        return cachedData && cachedData.version ? cachedData : null;
      }
    }
  } catch {
    cache = null;
  }

  let result = null;
  let ttl = 120;
  try {
    const resp = await fetcher(GITHUB_LATEST_RELEASE_API, {
      headers: {
        Accept: "application/vnd.github+json",
        "User-Agent": "sadou-telemetry-worker",
      },
      signal: typeof AbortSignal !== "undefined" && AbortSignal.timeout ? AbortSignal.timeout(2500) : undefined,
    });
    if (resp && resp.ok) {
      const json = await resp.json();
      const ver = sanitizeVersion(json?.tag_name);
      if (ver !== "unknown") {
        result = {
          version: ver,
          release_url: typeof json?.html_url === "string" ? json.html_url : `${GITHUB_REPO_URL}/releases`,
          published_at: typeof json?.published_at === "string" ? json.published_at : null,
        };
        ttl = 600;
      }
    }
  } catch {
    result = null;
  }

  if (cache) {
    try {
      await cache.put(
        RELEASE_CACHE_KEY,
        new Response(JSON.stringify(result || { version: null }), {
          headers: {
            "Content-Type": "application/json",
            "Cache-Control": `public, max-age=${ttl}`,
          },
        })
      );
    } catch {
      // Ignore cache write errors
    }
  }

  return result;
}

/**
 * Streaming JSON reader with strict byte limit so unbounded bodies never exhaust memory.
 */
async function readBoundedJson(request, maxBytes = MAX_BODY_BYTES) {
  const contentLengthHeader = request.headers.get("content-length");
  if (contentLengthHeader) {
    const declared = Number(contentLengthHeader);
    if (Number.isFinite(declared) && declared > maxBytes) {
      return { ok: false, status: 413, error: `Payload exceeds ${maxBytes} bytes` };
    }
  }
  if (!request.body) {
    return { ok: false, status: 400, error: "Empty request body" };
  }
  const reader = request.body.getReader();
  const chunks = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value) {
        total += value.byteLength;
        if (total > maxBytes) {
          await reader.cancel("payload_too_large").catch(() => {});
          return { ok: false, status: 413, error: `Payload exceeds ${maxBytes} bytes` };
        }
        chunks.push(value);
      }
    }
  } catch {
    return { ok: false, status: 400, error: "Failed to read request body" };
  }
  if (total === 0) {
    return { ok: false, status: 400, error: "Empty request body" };
  }
  const merged = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(merged);
    const parsed = JSON.parse(text);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ok: false, status: 400, error: "JSON body must be an object" };
    }
    return { ok: true, data: parsed };
  } catch {
    return { ok: false, status: 400, error: "Invalid JSON payload" };
  }
}

export function classifyPlatformStatus({ highRisk, effectiveSamples, healthRate }) {
  if (effectiveSamples < 5) {
    return highRisk ? "high_risk" : "no_data";
  }
  return classifyHealthRate(healthRate);
}

export function classifyBucketStatus({ effectiveSamples, healthRate }) {
  return effectiveSamples < 1 ? "no_data" : classifyHealthRate(healthRate);
}

function classifyHealthRate(healthRate) {
  if (healthRate >= 0.85) return "operational";
  if (healthRate >= 0.6) return "degraded";
  return "outage";
}

/** 读取白名单字段；没带（旧版本桌面端）返回空串，带了但不认识返回 null。 */
function readListedField(raw, allowed) {
  if (raw === undefined || raw === null || raw === "") return "";
  const value = typeof raw === "string" ? raw.trim().toLowerCase() : "";
  return allowed.has(value) ? value : null;
}

async function recordRiskSignal(env, { now, appVersion, platform, contentType, publishMode, riskSignal }) {
  await env.DB.prepare(
    `INSERT INTO risk_signal_daily (
        day_bucket, app_version, platform, content_type, publish_mode, risk_signal, occurrences
      ) VALUES (?, ?, ?, ?, ?, ?, 1)
      ON CONFLICT(day_bucket, app_version, platform, content_type, publish_mode, risk_signal)
      DO UPDATE SET occurrences = occurrences + 1`
  )
    .bind(dayBucketUtc(now), appVersion, platform, contentType, publishMode, riskSignal || "none")
    .run();
}

async function handleRiskEvent(request, env, now = new Date()) {
  const parsed = await readBoundedJson(request);
  if (!parsed.ok) {
    return jsonResponse({ error: parsed.error }, parsed.status);
  }
  const body = parsed.data;
  const platform = typeof body.platform === "string" ? body.platform.trim().toLowerCase() : "";
  if (!PLATFORM_MAP.has(platform)) {
    return jsonResponse({ error: "Unsupported platform" }, 400);
  }
  const contentType =
    typeof body.content_type === "string" ? body.content_type.trim().toLowerCase() : "";
  if (!VALID_CONTENT_TYPES.has(contentType)) {
    return jsonResponse({ error: "Unsupported content_type" }, 400);
  }
  const publishMode = readListedField(body.publish_mode, VALID_PUBLISH_MODES);
  if (!publishMode) {
    return jsonResponse({ error: "Unsupported publish_mode" }, 400);
  }
  const riskSignal = readListedField(body.risk_signal, VALID_RISK_SIGNALS);
  if (!riskSignal) {
    return jsonResponse({ error: "Unsupported risk_signal" }, 400);
  }
  await recordRiskSignal(env, {
    now,
    appVersion: sanitizeVersion(body.app_version),
    platform,
    contentType,
    publishMode,
    riskSignal,
  });
  return jsonResponse({ accepted: true }, 202);
}

async function handlePublishEvent(request, env, now = new Date()) {
  const parsed = await readBoundedJson(request);
  if (!parsed.ok) {
    return jsonResponse({ error: parsed.error }, parsed.status);
  }
  const body = parsed.data;
  if (body.dry_run === true) {
    return jsonResponse({ error: "dry_run events are not accepted" }, 400);
  }

  const platform = typeof body.platform === "string" ? body.platform.trim().toLowerCase() : "";
  if (!PLATFORM_MAP.has(platform)) {
    return jsonResponse({ error: "Unsupported platform" }, 400);
  }

  const contentType =
    typeof body.content_type === "string" ? body.content_type.trim().toLowerCase() : "";
  if (!VALID_CONTENT_TYPES.has(contentType)) {
    return jsonResponse({ error: "Unsupported content_type" }, 400);
  }

  const outcome = typeof body.outcome === "string" ? body.outcome.trim().toLowerCase() : "";
  if (!VALID_OUTCOMES.has(outcome)) {
    return jsonResponse({ error: "Unsupported outcome" }, 400);
  }

  let errorCode = null;
  if (body.error_code !== undefined && body.error_code !== null && body.error_code !== "") {
    const rawCode = typeof body.error_code === "string" ? body.error_code.trim().toLowerCase() : "";
    if (!VALID_ERROR_CODES.has(rawCode)) {
      return jsonResponse({ error: "Unsupported error_code" }, 400);
    }
    errorCode = rawCode;
  }

  const publishMode = readListedField(body.publish_mode, VALID_PUBLISH_MODES);
  if (publishMode === null) {
    return jsonResponse({ error: "Unsupported publish_mode" }, 400);
  }
  const riskSignal = readListedField(body.risk_signal, VALID_RISK_SIGNALS);
  if (riskSignal === null) {
    return jsonResponse({ error: "Unsupported risk_signal" }, 400);
  }

  const appVersion = sanitizeVersion(body.app_version);
  const osArch = sanitizeOsArch(body.os_arch);
  const rawDuration = Number(body.duration_ms ?? 0);
  const durationMs = Number.isFinite(rawDuration)
    ? Math.max(0, Math.min(3600000, Math.round(rawDuration)))
    : 0;
  const bucket = hourBucketUtc(now);

  const isSuccess = outcome === "success" ? 1 : 0;
  const isFailed = outcome === "failed" ? 1 : 0;
  const isUnknown = outcome === "unknown" ? 1 : 0;
  const eUserInput = errorCode === "user_input" ? 1 : 0;
  const eAuthReq = errorCode === "auth_required" ? 1 : 0;
  const ePlatRisk = errorCode === "platform_risk" ? 1 : 0;
  const eEngineBug = errorCode === "engine_bug" ? 1 : 0;
  const eNetwork = errorCode === "network" ? 1 : 0;

  await env.DB.prepare(
    `INSERT INTO publish_hourly_stats (
        hour_bucket, app_version, platform, content_type, os_arch,
        total_count, success_count, failed_count, unknown_count, waiting_human_count,
        err_user_input, err_auth_required, err_platform_risk, err_engine_bug, err_network,
        total_duration_ms
      ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
      ON CONFLICT(hour_bucket, app_version, platform, content_type, os_arch) DO UPDATE SET
        total_count = total_count + 1,
        success_count = success_count + excluded.success_count,
        failed_count = failed_count + excluded.failed_count,
        unknown_count = unknown_count + excluded.unknown_count,
        err_user_input = err_user_input + excluded.err_user_input,
        err_auth_required = err_auth_required + excluded.err_auth_required,
        err_platform_risk = err_platform_risk + excluded.err_platform_risk,
        err_engine_bug = err_engine_bug + excluded.err_engine_bug,
        err_network = err_network + excluded.err_network,
        total_duration_ms = total_duration_ms + excluded.total_duration_ms`
  )
    .bind(
      bucket,
      appVersion,
      platform,
      contentType,
      osArch,
      isSuccess,
      isFailed,
      isUnknown,
      eUserInput,
      eAuthReq,
      ePlatRisk,
      eEngineBug,
      eNetwork,
      durationMs
    )
    .run();

  if (publishMode) {
    try {
      await recordRiskSignal(env, { now, appVersion, platform, contentType, publishMode, riskSignal });
    } catch {
      // risk_signal_daily 还没建好时，不影响原来的成功率统计
    }
  }

  return jsonResponse({ accepted: true }, 202);
}

async function handleCrashEvent(request, env, now = new Date()) {
  const parsed = await readBoundedJson(request);
  if (!parsed.ok) {
    return jsonResponse({ error: parsed.error }, parsed.status);
  }
  const body = parsed.data;
  const source = typeof body.source === "string" ? body.source.trim().toLowerCase() : "";
  if (!VALID_CRASH_SOURCES.has(source)) {
    return jsonResponse({ error: "Unsupported crash source" }, 400);
  }

  let platform = "";
  if (typeof body.platform === "string" && body.platform.trim()) {
    const p = body.platform.trim().toLowerCase();
    if (!PLATFORM_MAP.has(p)) {
      return jsonResponse({ error: "Unsupported platform" }, 400);
    }
    platform = p;
  }

  let errorCode = "";
  if (typeof body.error_code === "string" && body.error_code.trim()) {
    const c = body.error_code.trim().toLowerCase();
    errorCode = VALID_ERROR_CODES.has(c) ? c : "";
  }

  const appVersion = sanitizeVersion(body.app_version);
  const osArch = sanitizeOsArch(body.os_arch);
  const summary = redactSummary(body.summary || "", 240);
  if (!summary) {
    return jsonResponse({ error: "summary is required" }, 400);
  }

  let fingerprint =
    typeof body.fingerprint === "string" ? body.fingerprint.trim().toLowerCase() : "";
  if (!FINGERPRINT_RE.test(fingerprint)) {
    const fullHash = await sha256Hex(`${source}|${platform}|${errorCode}|${summary}`);
    fingerprint = fullHash.slice(0, 16);
  }

  const dayBucket = dayBucketUtc(now);
  const lastSeenAt = now.toISOString();

  await env.DB.prepare(
    `INSERT INTO crash_groups (
        day_bucket, app_version, source, platform, error_code,
        fingerprint, summary, os_arch, occurrences, last_seen_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
      ON CONFLICT(day_bucket, app_version, source, fingerprint) DO UPDATE SET
        occurrences = occurrences + 1,
        last_seen_at = excluded.last_seen_at`
  )
    .bind(dayBucket, appVersion, source, platform, errorCode, fingerprint, summary, osArch, lastSeenAt)
    .run();

  return jsonResponse({ accepted: true }, 202);
}

function topErrorCode(errCounts) {
  let bestKey = null;
  let bestVal = 0;
  for (const [k, v] of Object.entries(errCounts)) {
    if (v > bestVal) {
      bestKey = k;
      bestVal = v;
    }
  }
  return bestKey;
}

function createAcc() {
  return { total_count: 0, success_count: 0, effective_samples: 0 };
}

function addAcc(acc, total, success, eff) {
  acc.total_count += total;
  acc.success_count += success;
  acc.effective_samples += eff;
}

function finalizeAcc(acc, highRisk = false) {
  const healthRate = acc.effective_samples > 0 ? acc.success_count / acc.effective_samples : null;
  return {
    total_count: acc.total_count,
    effective_samples: acc.effective_samples,
    success_count: acc.success_count,
    health_rate: healthRate !== null ? Number(healthRate.toFixed(4)) : null,
    status: classifyPlatformStatus({
      highRisk,
      effectiveSamples: acc.effective_samples,
      healthRate: healthRate ?? 0,
    }),
  };
}

function formatMonthDayUtc(dayStr) {
  return `${dayStr.slice(5, 7)}/${dayStr.slice(8, 10)}`;
}

function formatHourUtc(hourIso) {
  return `${hourIso.slice(11, 13)}:00`;
}

function computeSinceLabel(trend, timeline24h, timeline14d) {
  if (trend !== "regressed" && trend !== "persistent") return null;
  const isBad = (s) => s === "outage" || s === "degraded";

  // Walk backwards through the 24 hourly buckets from the latest non-empty slot.
  let lastIdx = -1;
  for (let i = timeline24h.length - 1; i >= 0; i--) {
    if (timeline24h[i].effective_samples > 0) {
      lastIdx = i;
      break;
    }
  }
  if (lastIdx >= 0 && isBad(timeline24h[lastIdx].status)) {
    let badStart = lastIdx;
    let sawEarlierGood = false;
    for (let i = lastIdx - 1; i >= 0; i--) {
      const slot = timeline24h[i];
      if (slot.effective_samples === 0) continue;
      if (isBad(slot.status)) badStart = i;
      else {
        sawEarlierGood = true;
        break;
      }
    }
    const hoursAgo = timeline24h.length - badStart;
    if (sawEarlierGood && hoursAgo < 24) {
      return `${hoursAgo} 小时前起`;
    }
  }

  // Otherwise fall back to counting consecutive bad days in the 14-day history.
  let lastDayIdx = -1;
  for (let i = timeline14d.length - 1; i >= 0; i--) {
    if (timeline14d[i].effective_samples > 0) {
      lastDayIdx = i;
      break;
    }
  }
  if (lastDayIdx >= 0 && isBad(timeline14d[lastDayIdx].status)) {
    let badDayStart = lastDayIdx;
    for (let i = lastDayIdx - 1; i >= 0; i--) {
      const slot = timeline14d[i];
      if (slot.effective_samples === 0) continue;
      if (isBad(slot.status)) badDayStart = i;
      else break;
    }
    const daysAgo = timeline14d.length - badDayStart;
    if (daysAgo <= 1) return "近 24 小时起";
    return `${daysAgo} 天前起`;
  }

  return "近期开始";
}

export async function buildStatusPayload(env, windowParam = "24h", now = new Date(), options = {}) {
  const windowKey = normalizeWindowKey(windowParam);
  const nowHourMs = Date.UTC(
    now.getUTCFullYear(),
    now.getUTCMonth(),
    now.getUTCDate(),
    now.getUTCHours()
  );
  const nowDayMs = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  const cutoff24h = hourBucketUtc(new Date(nowHourMs - 23 * 3600 * 1000));
  const cutoff7d = hourBucketUtc(new Date(nowHourMs - (7 * 24 - 1) * 3600 * 1000));
  const cutoff14d = hourBucketUtc(new Date(nowHourMs - (RETENTION_DAYS * 24 - 1) * 3600 * 1000));
  const cutoffWindow =
    windowKey === "24h" ? cutoff24h : windowKey === "7d" ? cutoff7d : cutoff14d;
  const crashCutoffDay = dayBucketUtc(new Date(now.getTime() - 7 * 24 * 3600 * 1000));

  const rawVersion = typeof options.version === "string" ? options.version.trim() : "";
  const sanitizedReqVer = rawVersion && rawVersion !== "all" ? sanitizeVersion(rawVersion) : "all";
  const selectedVersion = sanitizedReqVer === "unknown" ? "all" : sanitizedReqVer;

  const rawClientVer = typeof options.clientVersion === "string" ? options.clientVersion.trim() : "";
  const sanitizedClientVer = rawClientVer ? sanitizeVersion(rawClientVer) : "unknown";
  const clientVersion = sanitizedClientVer === "unknown" ? null : sanitizedClientVer;

  const latestRelease =
    options.latestRelease && options.latestRelease.version
      ? {
          version: sanitizeVersion(options.latestRelease.version),
          release_url: options.latestRelease.release_url || `${GITHUB_REPO_URL}/releases`,
          published_at: options.latestRelease.published_at || null,
        }
      : null;

  const [statsRes, crashRes] = await Promise.all([
    env.DB.prepare(
      `SELECT hour_bucket, app_version, platform, content_type,
              SUM(total_count) AS total_count,
              SUM(success_count) AS success_count,
              SUM(failed_count) AS failed_count,
              SUM(unknown_count) AS unknown_count,
              SUM(err_user_input) AS err_user_input,
              SUM(err_auth_required) AS err_auth_required,
              SUM(err_platform_risk) AS err_platform_risk,
              SUM(err_engine_bug) AS err_engine_bug,
              SUM(err_network) AS err_network,
              SUM(total_duration_ms) AS total_duration_ms
       FROM publish_hourly_stats
       WHERE hour_bucket >= ?
       GROUP BY hour_bucket, app_version, platform, content_type`
    )
      .bind(cutoff14d)
      .all(),
    env.DB.prepare(
      `SELECT day_bucket, app_version, source, platform, error_code,
              fingerprint, summary, os_arch, occurrences, last_seen_at
       FROM crash_groups
       WHERE day_bucket >= ?
       ORDER BY occurrences DESC, last_seen_at DESC
       LIMIT 100`
    )
      .bind(crashCutoffDay)
      .all(),
  ]);

  const rows = statsRes?.results || [];
  const allCrashRows = crashRes?.results || [];

  const availableSet = new Set();
  if (latestRelease && latestRelease.version !== "unknown") {
    availableSet.add(latestRelease.version);
  }
  for (const r of rows) {
    if (r.hour_bucket && r.hour_bucket < cutoffWindow) continue;
    if (r.app_version && r.app_version !== "unknown") {
      availableSet.add(sanitizeVersion(r.app_version));
    }
  }
  if (selectedVersion !== "all") {
    availableSet.add(selectedVersion);
  }
  const availableVersions = Array.from(availableSet).sort(compareVersionsDesc);

  const platformBuckets = {};
  const hourlyMap = {};
  const dailyMap = {};
  const recent24hAcc = {};
  const prev6dAcc = {};
  const prev13dAcc = {};

  for (const p of PLATFORMS) {
    platformBuckets[p.key] = {
      platform: p.key,
      display_name: p.display_name,
      region: p.region,
      high_risk: p.high_risk,
      total_count: 0,
      success_count: 0,
      failed_count: 0,
      unknown_count: 0,
      errors: {
        user_input: 0,
        auth_required: 0,
        platform_risk: 0,
        engine_bug: 0,
        network: 0,
      },
      total_duration_ms: 0,
      by_content_type: {},
      versions_set: new Set(),
    };
    hourlyMap[p.key] = new Map();
    dailyMap[p.key] = new Map();
    recent24hAcc[p.key] = createAcc();
    prev6dAcc[p.key] = createAcc();
    prev13dAcc[p.key] = createAcc();
  }

  const versionMap = new Map();

  for (const r of rows) {
    const platKey = r.platform;
    if (!platformBuckets[platKey]) continue;
    const rowHour = typeof r.hour_bucket === "string" && r.hour_bucket ? r.hour_bucket : hourBucketUtc(now);
    const rowDay = rowHour.slice(0, 10);
    const rowVersion = sanitizeVersion(r.app_version || "unknown");
    const total = Number(r.total_count || 0);
    const success = Number(r.success_count || 0);
    const failed = Number(r.failed_count || 0);
    const unknown = Number(r.unknown_count || 0);
    const eUser = Number(r.err_user_input || 0);
    const eAuth = Number(r.err_auth_required || 0);
    const eRisk = Number(r.err_platform_risk || 0);
    const eBug = Number(r.err_engine_bug || 0);
    const eNet = Number(r.err_network || 0);
    const dur = Number(r.total_duration_ms || 0);
    const eff = success + eBug + eRisk + eNet + unknown;

    // Cross-version matrix covers the active window.
    if (rowHour >= cutoffWindow) {
      const vKey = `${rowVersion}|${platKey}`;
      const vEntry = versionMap.get(vKey) || {
        app_version: rowVersion,
        platform: platKey,
        display_name: platformBuckets[platKey].display_name,
        total_count: 0,
        success_count: 0,
        failed_count: 0,
        unknown_count: 0,
        err_engine_bug: 0,
        err_platform_risk: 0,
        err_network: 0,
        err_auth_required: 0,
        err_user_input: 0,
      };
      vEntry.total_count += total;
      vEntry.success_count += success;
      vEntry.failed_count += failed;
      vEntry.unknown_count += unknown;
      vEntry.err_engine_bug += eBug;
      vEntry.err_platform_risk += eRisk;
      vEntry.err_network += eNet;
      vEntry.err_auth_required += eAuth;
      vEntry.err_user_input += eUser;
      versionMap.set(vKey, vEntry);
    }

    // Respect version filter for platform cards, KPIs, and timelines.
    if (selectedVersion !== "all" && rowVersion !== selectedVersion) continue;

    // Time-series & baseline accumulation (14-day scope).
    if (rowHour >= cutoff24h) {
      const hAcc = hourlyMap[platKey].get(rowHour) || createAcc();
      addAcc(hAcc, total, success, eff);
      hourlyMap[platKey].set(rowHour, hAcc);
      addAcc(recent24hAcc[platKey], total, success, eff);
    } else {
      addAcc(prev13dAcc[platKey], total, success, eff);
      if (rowHour >= cutoff7d) {
        addAcc(prev6dAcc[platKey], total, success, eff);
      }
    }

    const dAcc = dailyMap[platKey].get(rowDay) || createAcc();
    addAcc(dAcc, total, success, eff);
    dailyMap[platKey].set(rowDay, dAcc);

    if (rowHour < cutoffWindow) continue;

    const b = platformBuckets[platKey];
    b.total_count += total;
    b.success_count += success;
    b.failed_count += failed;
    b.unknown_count += unknown;
    b.errors.user_input += eUser;
    b.errors.auth_required += eAuth;
    b.errors.platform_risk += eRisk;
    b.errors.engine_bug += eBug;
    b.errors.network += eNet;
    b.total_duration_ms += dur;
    if (total > 0 && rowVersion !== "unknown") {
      b.versions_set.add(rowVersion);
    }

    const ct = r.content_type || "video";
    if (!b.by_content_type[ct]) {
      b.by_content_type[ct] = { total_count: 0, success_count: 0, failed_count: 0, unknown_count: 0 };
    }
    b.by_content_type[ct].total_count += total;
    b.by_content_type[ct].success_count += success;
    b.by_content_type[ct].failed_count += failed;
    b.by_content_type[ct].unknown_count += unknown;
  }

  const crashRows = allCrashRows
    .filter((c) => selectedVersion === "all" || sanitizeVersion(c.app_version) === selectedVersion)
    .slice(0, 20);

  const hourSlots = [];
  for (let i = 23; i >= 0; i--) {
    hourSlots.push(hourBucketUtc(new Date(nowHourMs - i * 3600 * 1000)));
  }
  const daySlots14 = [];
  for (let i = RETENTION_DAYS - 1; i >= 0; i--) {
    daySlots14.push(dayBucketUtc(new Date(nowDayMs - i * 24 * 3600 * 1000)));
  }

  const platforms = {};
  const summary = {
    operational: 0,
    degraded: 0,
    outage: 0,
    no_data: 0,
    high_risk: 0,
    regressed: 0,
    recovered: 0,
    total_samples: 0,
    effective_samples: 0,
    total_success: 0,
    total_crashes_7d: crashRows.reduce((acc, c) => acc + Number(c.occurrences || 0), 0),
  };

  for (const p of PLATFORMS) {
    const b = platformBuckets[p.key];
    const effectiveSamples =
      b.success_count +
      b.errors.engine_bug +
      b.errors.platform_risk +
      b.errors.network +
      b.unknown_count;
    const healthRate = effectiveSamples > 0 ? b.success_count / effectiveSamples : null;
    const successRate = b.total_count > 0 ? b.success_count / b.total_count : null;
    const avgDurationMs = b.total_count > 0 ? Math.round(b.total_duration_ms / b.total_count) : null;
    const status = classifyPlatformStatus({
      highRisk: p.high_risk,
      effectiveSamples,
      healthRate: healthRate ?? 0,
    });

    const timeline24h = hourSlots.map((hIso) => {
      const a = hourlyMap[p.key].get(hIso);
      if (!a || a.effective_samples === 0) {
        return {
          bucket: hIso,
          label: formatHourUtc(hIso),
          total_count: a ? a.total_count : 0,
          effective_samples: 0,
          success_count: 0,
          health_rate: null,
          status: "no_data",
        };
      }
      const rate = a.success_count / a.effective_samples;
      return {
        bucket: hIso,
        label: formatHourUtc(hIso),
        total_count: a.total_count,
        effective_samples: a.effective_samples,
        success_count: a.success_count,
        health_rate: Number(rate.toFixed(4)),
        status: classifyBucketStatus({ effectiveSamples: a.effective_samples, healthRate: rate }),
      };
    });

    const timeline14d = daySlots14.map((dStr) => {
      const a = dailyMap[p.key].get(dStr);
      if (!a || a.effective_samples === 0) {
        return {
          bucket: dStr,
          label: formatMonthDayUtc(dStr),
          total_count: a ? a.total_count : 0,
          effective_samples: 0,
          success_count: 0,
          health_rate: null,
          status: "no_data",
        };
      }
      const rate = a.success_count / a.effective_samples;
      return {
        bucket: dStr,
        label: formatMonthDayUtc(dStr),
        total_count: a.total_count,
        effective_samples: a.effective_samples,
        success_count: a.success_count,
        health_rate: Number(rate.toFixed(4)),
        status: classifyBucketStatus({ effectiveSamples: a.effective_samples, healthRate: rate }),
      };
    });

    const timeline =
      windowKey === "24h"
        ? timeline24h
        : windowKey === "7d"
          ? timeline14d.slice(-7)
          : timeline14d;

    const recent24h = finalizeAcc(recent24hAcc[p.key], p.high_risk);
    const chosenPrevAcc =
      prev6dAcc[p.key].effective_samples >= 5 ? prev6dAcc[p.key] : prev13dAcc[p.key];
    const baselinePrev = finalizeAcc(chosenPrevAcc, p.high_risk);
    const baselineDays = prev6dAcc[p.key].effective_samples >= 5 ? 6 : RETENTION_DAYS - 1;

    let comparisonRate = recent24h.health_rate;

    // Intra-24h fallback stats (earlier 18h vs recent 6h) for sudden hourly cliffs.
    const earlierAcc = createAcc();
    const latestAcc = createAcc();
    timeline24h.forEach((slot, idx) => {
      if (idx < 18) addAcc(earlierAcc, slot.total_count, slot.success_count, slot.effective_samples);
      else addAcc(latestAcc, slot.total_count, slot.success_count, slot.effective_samples);
    });
    const earlierRate = earlierAcc.effective_samples > 0 ? earlierAcc.success_count / earlierAcc.effective_samples : null;
    const latestRate = latestAcc.effective_samples > 0 ? latestAcc.success_count / latestAcc.effective_samples : null;

    let trend = "no_data";
    let baselineKind = "days";
    let effectiveBaselineRate = baselinePrev.health_rate;

    if (
      baselinePrev.effective_samples >= 5 &&
      baselinePrev.health_rate !== null &&
      baselinePrev.health_rate >= 0.85 &&
      recent24h.effective_samples >= 5 &&
      recent24h.health_rate !== null &&
      (recent24h.health_rate < 0.85 || baselinePrev.health_rate - recent24h.health_rate >= 0.2)
    ) {
      trend = "regressed";
    } else if (
      earlierAcc.effective_samples >= 5 &&
      earlierRate !== null &&
      earlierRate >= 0.85 &&
      latestAcc.effective_samples >= 3 &&
      latestRate !== null &&
      latestRate < 0.7
    ) {
      trend = "regressed";
      baselineKind = "hours";
      effectiveBaselineRate = Number(earlierRate.toFixed(4));
      comparisonRate = Number(latestRate.toFixed(4));
    } else if (
      baselinePrev.effective_samples >= 5 &&
      baselinePrev.health_rate !== null &&
      baselinePrev.health_rate < 0.85 &&
      recent24h.effective_samples >= 5 &&
      recent24h.health_rate !== null &&
      recent24h.health_rate >= 0.85
    ) {
      trend = "recovered";
    } else if (status === "outage" || status === "degraded") {
      trend = "persistent";
    } else if (status === "high_risk") {
      trend = "high_risk";
    } else if (status === "operational") {
      trend = "stable";
    }

    const sinceLabel = computeSinceLabel(trend, timeline24h, timeline14d);

    summary[status] += 1;
    if (trend === "regressed") summary.regressed += 1;
    if (trend === "recovered") summary.recovered += 1;
    summary.total_samples += b.total_count;
    summary.effective_samples += effectiveSamples;
    summary.total_success += b.success_count;

    platforms[p.key] = {
      platform: b.platform,
      display_name: b.display_name,
      region: b.region,
      high_risk: b.high_risk,
      status,
      trend,
      since_label: sinceLabel,
      baseline_kind: baselineKind,
      baseline_days: baselineDays,
      baseline_rate: effectiveBaselineRate,
      comparison_rate: comparisonRate,
      delta_rate: comparisonRate !== null && effectiveBaselineRate !== null
        ? Number((comparisonRate - effectiveBaselineRate).toFixed(4))
        : null,
      recent_24h: recent24h,
      baseline_prev: baselinePrev,
      total_count: b.total_count,
      effective_samples: effectiveSamples,
      success_count: b.success_count,
      failed_count: b.failed_count,
      unknown_count: b.unknown_count,
      success_rate: successRate !== null ? Number(successRate.toFixed(4)) : null,
      health_rate: healthRate !== null ? Number(healthRate.toFixed(4)) : null,
      avg_duration_ms: avgDurationMs,
      top_error_code: topErrorCode(b.errors),
      errors: b.errors,
      by_content_type: b.by_content_type,
      versions_seen: Array.from(b.versions_set).sort(compareVersionsDesc),
      timeline,
    };
  }

  const versions = Array.from(versionMap.values())
    .map((v) => {
      const eff = v.success_count + v.err_engine_bug + v.err_platform_risk + v.err_network + v.unknown_count;
      return {
        app_version: v.app_version,
        platform: v.platform,
        display_name: v.display_name,
        total_count: v.total_count,
        effective_samples: eff,
        success_count: v.success_count,
        failed_count: v.failed_count,
        unknown_count: v.unknown_count,
        success_rate: v.total_count > 0 ? Number((v.success_count / v.total_count).toFixed(4)) : null,
        health_rate: eff > 0 ? Number((v.success_count / eff).toFixed(4)) : null,
      };
    })
    .sort((a, b) => b.total_count - a.total_count)
    .slice(0, 60);

  const recentCrashes = crashRows.map((c) => ({
    day_bucket: c.day_bucket,
    app_version: c.app_version,
    source: c.source,
    platform: c.platform || null,
    error_code: c.error_code || null,
    fingerprint: c.fingerprint,
    summary: c.summary,
    os_arch: c.os_arch,
    occurrences: Number(c.occurrences || 0),
    last_seen_at: c.last_seen_at,
  }));

  let riskSignals = [];
  try {
    const riskRows = await env.DB.prepare(
      `SELECT platform, publish_mode, risk_signal, SUM(occurrences) AS occurrences
         FROM risk_signal_daily
        WHERE day_bucket >= ?
        GROUP BY platform, publish_mode, risk_signal
        ORDER BY occurrences DESC
        LIMIT 200`
    )
      .bind(String(cutoffWindow).slice(0, 10))
      .all();
    riskSignals = (riskRows?.results || []).map((r) => ({
      platform: r.platform,
      publish_mode: r.publish_mode,
      risk_signal: r.risk_signal,
      occurrences: Number(r.occurrences || 0),
    }));
  } catch {
    riskSignals = [];
  }

  return {
    schema_version: 2,
    service: "sadou-telemetry",
    window: windowKey,
    granularity: windowKey === "24h" ? "hour" : "day",
    retention_days: RETENTION_DAYS,
    selected_version: selectedVersion,
    available_versions: availableVersions,
    latest_release: latestRelease,
    client_version: clientVersion,
    since: cutoffWindow,
    generated_at: now.toISOString(),
    privacy: {
      ip_logged: false,
      cookies_collected: false,
      user_ids_collected: false,
      content_collected: false,
      retention_days: RETENTION_DAYS,
      source_url: WORKER_SOURCE_URL,
    },
    summary,
    platforms,
    versions,
    recent_crashes: recentCrashes,
    risk_signals: riskSignals,
  };
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatPct(rate) {
  if (rate === null || rate === undefined) return "—";
  return `${Math.round(rate * 100)}%`;
}

function formatComparisonPct(rate) {
  if (rate === null || rate === undefined) return "—";
  const pct = Math.round(rate * 1000) / 10;
  return `${pct}%`;
}

function buildPageHref({ windowKey, version, client }) {
  const qs = new URLSearchParams();
  qs.set("window", windowKey);
  if (version && version !== "all") qs.set("version", version);
  if (client) qs.set("client", client);
  return `/?${qs.toString()}`;
}

const WEATHER_META = {
  regressed_outage: { label: "刚刚变天", cls: "st-err" },
  regressed_degraded: { label: "刚转多云", cls: "st-warn" },
  persistent_outage: { label: "持续阴雨", cls: "st-err" },
  persistent_degraded: { label: "局部阵雨", cls: "st-warn" },
  high_risk: { label: "暂不支持投稿", cls: "st-risk" },
  recovered: { label: "雨过天晴", cls: "st-ok" },
  operational: { label: "晴朗", cls: "st-ok" },
  no_data: { label: "待观测", cls: "st-none" },
};

const ERROR_LABELS = {
  user_input: "参数/素材",
  auth_required: "登录过期",
  platform_risk: "平台风控",
  engine_bug: "适配器异常",
  network: "网络超时",
};

function getWeatherMeta(entry) {
  if (entry.trend === "regressed") {
    return entry.status === "outage" ? WEATHER_META.regressed_outage : WEATHER_META.regressed_degraded;
  }
  if (entry.status === "outage") return WEATHER_META.persistent_outage;
  if (entry.status === "high_risk") return WEATHER_META.high_risk;
  if (entry.status === "degraded") return WEATHER_META.persistent_degraded;
  if (entry.trend === "recovered") return WEATHER_META.recovered;
  if (entry.status === "operational") return WEATHER_META.operational;
  return WEATHER_META.no_data;
}

function severityRank(entry) {
  if (entry.trend === "regressed" && entry.status === "outage") return 0;
  if (entry.trend === "regressed") return 1;
  if (entry.status === "outage") return 2;
  if (entry.status === "high_risk") return 3;
  if (entry.status === "degraded") return 4;
  if (entry.trend === "recovered") return 5;
  if (entry.status === "operational") return 6;
  return 7;
}

// The selected window and the recent trend can differ. Keep the window's
// metrics intact, but use the comparison period for the weather and grouping.
function weatherEntry(entry) {
  if (
    (entry.trend !== "regressed" && entry.trend !== "recovered") ||
    entry.comparison_rate === null ||
    entry.comparison_rate === undefined
  ) {
    return entry;
  }
  // Trend detection already checked the sample counts for both periods.
  return { ...entry, status: classifyHealthRate(entry.comparison_rate) };
}

function comparison(entry) {
  const hours = entry.baseline_kind === "hours";
  const hasDelta = entry.delta_rate !== null && entry.delta_rate !== undefined;
  const points = hasDelta ? Math.round(entry.delta_rate * 1000) / 10 : null;
  return {
    period: hours ? "此前 18 小时 → 近 6 小时" : `此前 ${entry.baseline_days} 天 → 近 24 小时`,
    rates: `${formatComparisonPct(entry.baseline_rate)} → ${formatComparisonPct(entry.comparison_rate)}`,
    delta: !hasDelta ? "" : `${points > 0 ? "+" : ""}${points} 个百分点`,
  };
}

/**
 * Soft, plump pistachio-mochi bean weather scenes.
 * Shared gradients live in a single hidden <svg><defs> sprite inside <body>.
 */
function renderWeatherIcon(entry) {
  if (entry.trend === "regressed" && entry.status === "outage") {
    // Thundercloud (small, upper-right) + lightning + cute worried mochi bean in yellow boots gripping red umbrella
    return `<svg class="w-icon" viewBox="0 0 60 48" width="60" height="48" aria-hidden="true">
      <ellipse cx="27" cy="43.5" rx="16" ry="2.8" fill="#bae6fd" opacity="0.55"/>
      <g class="anim-cloud-bob">
        <path d="M31 15h20a4.6 4.6 0 0 0 .6-9.1 6.4 6.4 0 0 0-12-.9A4.5 4.5 0 0 0 31 15Z" fill="url(#cloud-storm)"/>
      </g>
      <path class="anim-lightning" d="M46 13l-4.2 6.8h4l-2.6 6.2 7.2-8.2h-4l2.4-4.8Z" fill="#fde047" stroke="#b45309" stroke-width="0.7" stroke-linejoin="round"/>
      <g transform="translate(25, 29)">
        <g class="anim-bean-shiver">
          <!-- Umbrella canopy & shaft behind paws -->
          <path d="M-19-16C-12-27 12-27 19-16q-4.75-2.4-9.5 0-4.75-2.4-9.5 0-4.75-2.4-9.5 0-4.75-2.4-9.5 0Z" fill="url(#umb-red)" stroke="#be123c" stroke-width="0.9" stroke-linejoin="round"/>
          <path d="M-7.5-23C-4.8-20.5-3.2-18.3-3-16M7.5-23C4.8-20.5 3.2-18.3 3-16" stroke="#ffe4e6" stroke-width="1.3" fill="none" opacity="0.9"/>
          <path d="M12-17L15.5 6q.5 4-3 3" stroke="#475569" stroke-width="1.5" fill="none" stroke-linecap="round"/>
          <!-- Yellow rain boots -->
          <path d="M-9.5 11.2h5.2v3.3h-7c0-1.8.8-3.3 1.8-3.3ZM4.2 11.2h5.2v3.3h-7c0-1.8.8-3.3 1.8-3.3Z" fill="url(#coat-yellow)" stroke="#92400e" stroke-width="0.8"/>
          <!-- Soft pistachio-mochi bean -->
          <g class="anim-sprout-wiggle">
            <path d="M0-10.2V-13.5" stroke="#2f6b5a" stroke-width="1.3" stroke-linecap="round"/>
            <path d="M0-13c-3.2-3.4-6.8-1.4-4.8 1 1.4 1.2 3.2.6 4.8-1Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="0.75"/>
            <path d="M-.4-13.1c-1.8-.9-3-.7-3.8-.1" stroke="#3f8264" stroke-width="0.55" fill="none" stroke-linecap="round"/>
            <path d="M0-13c3.2-3.4 6.8-1.4 4.8 1-1.4 1.2-3.2.6-4.8-1Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="0.75"/>
            <path d="M.4-13.1c1.8-.9 3-.7 3.8-.1" stroke="#3f8264" stroke-width="0.55" fill="none" stroke-linecap="round"/>
          </g>
          <path d="M-13.8.6c-.2-7 5.8-11.2 13.8-11.2S14-6.4 13.8.6c-.2 6.8-5.4 11.2-13.8 11.2S-13.6 7.4-13.8.6Z" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.15"/>
          <ellipse cx="-5.8" cy="-5.8" rx="4.2" ry="2" transform="rotate(-22 -5.8 -5.8)" fill="#f7fee7" opacity="0.82"/>
          <!-- Worried cute brows + wide-set dark glossy eyes with double sparkles -->
          <path d="M-8-4.2l3.2-1.2M8-4.2l-3.2-1.2" stroke="#352926" stroke-width="0.95" stroke-linecap="round"/>
          <circle cx="-5.6" cy="-.4" r="2.2" fill="#352926"/><circle cx="-6.3" cy="-1.2" r=".8" fill="#fff"/><circle cx="-4.9" cy=".4" r=".4" fill="#fff"/>
          <circle cx="5.6" cy="-.4" r="2.2" fill="#352926"/><circle cx="4.9" cy="-1.2" r=".8" fill="#fff"/><circle cx="6.3" cy=".4" r=".4" fill="#fff"/>
          <!-- Peach blush + tiny diagonal lines -->
          <ellipse cx="-9.2" cy="3" rx="2.6" ry="1.4" fill="#ffa6b7" opacity="0.78"/>
          <path d="M-10.1 2.4l-.8 1.2M-8.5 2.4l-.8 1.2" stroke="#f26d88" stroke-width="0.55" stroke-linecap="round"/>
          <ellipse cx="9.2" cy="3" rx="2.6" ry="1.4" fill="#ffa6b7" opacity="0.78"/>
          <path d="M8.7 2.4l-.8 1.2M10.3 2.4l-.8 1.2" stroke="#f26d88" stroke-width="0.55" stroke-linecap="round"/>
          <!-- Tiny worried mouth -->
          <path d="M-2.2 4.6q2.2-1.8 4.4 0" stroke="#352926" stroke-width="1" fill="none" stroke-linecap="round"/>
          <!-- Chubby paws clearly gripping umbrella shaft -->
          <circle cx="-4" cy="7.5" r="2.4" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.9"/>
          <circle cx="14" cy="4" r="2.8" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.9"/>
          <!-- Cute sweat drop -->
          <path class="anim-sweat" d="M-10.6-7c-1.1 1.7-1.1 2.9 0 2.9s1.1-1.2 0-2.9Z" fill="#7dd3fc" stroke="#0284c7" stroke-width="0.45"/>
        </g>
      </g>
    </svg>`;
  }
  if (entry.status === "outage" || entry.trend === "regressed" || entry.status === "degraded") {
    // Happy mochi bean wearing a cute brimmed yellow raincoat & boots, splashing in puddle!
    return `<svg class="w-icon" viewBox="0 0 60 48" width="60" height="48" aria-hidden="true">
      <ellipse cx="29" cy="43.5" rx="16.5" ry="2.8" fill="#bae6fd" opacity="0.7"/>
      <path d="M12 41.2q-1.5-2.6-.2-3.4M46 41.2q1.5-2.6.2-3.4" stroke="#38bdf8" stroke-width="1.2" fill="none" stroke-linecap="round"/>
      <g class="anim-cloud-bob">
        <path d="M10 13.5h22a4.6 4.6 0 0 0 .5-9.1 6.2 6.2 0 0 0-11.8-.9A4.4 4.4 0 0 0 10 13.5Z" fill="url(#cloud-rain)"/>
        <path d="M36 14h14a3.4 3.4 0 0 0 .4-6.7 4.6 4.6 0 0 0-8.8-.7A3.2 3.2 0 0 0 36 14Z" fill="url(#cloud-soft)" opacity="0.9"/>
      </g>
      <g stroke="#38bdf8" stroke-width="1.8" stroke-linecap="round">
        <path class="anim-rain anim-rain-1" d="M13 15l-1.8 4.4"/>
        <path class="anim-rain anim-rain-2" d="M27 14.5l-1.8 4.4"/>
        <path class="anim-rain anim-rain-3" d="M47 15.5l-1.8 4.4"/>
      </g>
      <g transform="translate(29, 29)">
        <g class="anim-bean-hop-target">
          <!-- Yellow rain boots -->
          <path d="M-9.5 11h5.4v3.4h-7.2c0-1.9.8-3.4 1.8-3.4ZM4.2 11h5.4v3.4h-7.2c0-1.9.8-3.4 1.8-3.4Z" fill="url(#coat-yellow)" stroke="#92400e" stroke-width="0.8"/>
          <!-- Raincoat body skirt & flared sleeves -->
          <path d="M-14.5 2.5C-16-9-9-13.8 0-13.8S16-9 14.5 2.5l2.2 8.2q-16.7 3.2-33.4 0Z" fill="url(#coat-yellow)" stroke="#92400e" stroke-width="1" stroke-linejoin="round"/>
          <!-- Raincoat button line -->
          <path d="M0 4.5v7" stroke="#b45309" stroke-width="0.7" opacity="0.5"/>
          <circle cx="0" cy="7.2" r="0.75" fill="#b45309" opacity="0.65"/>
          <!-- Brimmed hood opening framing happy bean face -->
          <path d="M-11.2 1.2c-.2-6.6 4.8-10.2 11.2-10.2S11.4-5.4 11.2 1.2C11 6.8 6.4 9.8 0 9.8S-11 6.8-11.2 1.2Z" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1"/>
          <!-- Rounded yellow hood brim -->
          <path d="M-12.5-6.2q12.5-6.5 25 0" stroke="#f59e0b" stroke-width="2.2" fill="none" stroke-linecap="round"/>
          <!-- Sprout poking happily out the top -->
          <g class="anim-sprout-wiggle">
            <path d="M0-13.2V-16" stroke="#2f6b5a" stroke-width="1.2" stroke-linecap="round"/>
            <path d="M0-15.6c-3-3-6.2-1.2-4.4.8 1.2 1 3 .5 4.4-.8ZM0-15.6c3-3 6.2-1.2 4.4.8-1.2 1-3 .5-4.4-.8Z" fill="#a8ee8e" stroke="#2f6b5a" stroke-width="0.7"/>
          </g>
          <ellipse cx="-4.8" cy="-4.6" rx="3.2" ry="1.5" transform="rotate(-18 -4.8 -4.6)" fill="#f7fee7" opacity="0.78"/>
          <!-- Joyful sparkling eyes & big happy smile -->
          <circle cx="-4.6" cy="-.4" r="2" fill="#352926"/><circle cx="-5.2" cy="-1.1" r=".75" fill="#fff"/><circle cx="-4" cy=".3" r=".38" fill="#fff"/>
          <circle cx="4.6" cy="-.4" r="2" fill="#352926"/><circle cx="4" cy="-1.1" r=".75" fill="#fff"/><circle cx="5.2" cy=".3" r=".38" fill="#fff"/>
          <ellipse cx="-7.6" cy="2.6" rx="2.2" ry="1.2" fill="#ffa6b7" opacity="0.8"/>
          <ellipse cx="7.6" cy="2.6" rx="2.2" ry="1.2" fill="#ffa6b7" opacity="0.8"/>
          <path d="M-2.8 2.8q2.8 3.2 5.6 0Z" fill="#f26d88" stroke="#352926" stroke-width="0.75" stroke-linejoin="round"/>
          <!-- Cute raincoat paws splashing out -->
          <circle cx="-13.6" cy="3.6" r="2.6" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.85"/>
          <circle cx="13.6" cy="3.6" r="2.6" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.85"/>
        </g>
      </g>
    </svg>`;
  }
  if (entry.status === "high_risk") {
    // Flowing wind ribbons + drifting veined leaf + plump pistachio bean hugging wooden post
    return `<svg class="w-icon" viewBox="0 0 60 48" width="60" height="48" aria-hidden="true">
      <ellipse cx="26" cy="43.5" rx="19" ry="2.6" fill="#fde68a" opacity="0.45"/>
      <g fill="none" stroke-linecap="round">
        <path class="anim-wind-1" d="M4 11h31a4 4 0 1 0-3.8-5.2" stroke="#f59e0b" stroke-width="2.1" stroke-dasharray="36 14"/>
        <path class="anim-wind-2" d="M3 20h43a3.5 3.5 0 1 1-3.3 4.6" stroke="#fbbf24" stroke-width="2" stroke-dasharray="44 16"/>
        <path class="anim-wind-1" d="M6 36h18" stroke="#fcd34d" stroke-width="1.8" stroke-dasharray="18 8"/>
      </g>
      <path class="anim-leaf-blow" d="M12 18c2.6-2 5.4-1.4 6 .8-2.4 2.1-5.2 1.6-6-.8Z" fill="#a8ee8e" stroke="#2f6b5a" stroke-width="0.65"/>
      <!-- Wooden post -->
      <rect x="17" y="16" width="5" height="27.5" rx="1.8" fill="#b47b49" stroke="#6d4728" stroke-width="0.9"/>
      <rect x="18" y="17.5" width="1.2" height="24.5" rx="0.5" fill="#d9a878" opacity="0.65"/>
      <!-- Bean hanging playfully sideways onto the post -->
      <g transform="translate(21, 29)">
        <g class="anim-bean-sway">
          <!-- Blown-back veined sprout -->
          <path d="M19-3c4.2-2.4 8.2-1 8.8 1.5-3.4 1.6-7 .8-8.8-1.5Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="0.7"/>
          <path d="M19.8-2.6c2.6-.7 4.8-.3 6.2.4" stroke="#3f8264" stroke-width="0.55" fill="none"/>
          <path d="M18-1c4.2 0 7.6 2 7.2 4-3.2 1-6.2-.5-7.2-4Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="0.7"/>
          <!-- Chubby kicking feet -->
          <ellipse cx="22.8" cy="2" rx="3.2" ry="2.1" transform="rotate(14 22.8 2)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.85"/>
          <ellipse cx="21.5" cy="6.4" rx="3" ry="2" transform="rotate(22 21.5 6.4)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.85"/>
          <!-- Plump mochi bean body -->
          <path d="M-1 .2C-.4-7.4 7-10.2 13.8-8.4c6.6 1.8 10 6.8 8.4 12.2C20.5 9.2 13.5 11.4 6.2 9.2-.2 7.2-1.5 4.2-1 .2Z" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.1"/>
          <ellipse cx="7.4" cy="-4.2" rx="3.8" ry="1.6" transform="rotate(10 7.4 -4.2)" fill="#f7fee7" opacity="0.78"/>
          <!-- Chubby round paws hugging the post -->
          <circle cx="-1.5" cy="-3.2" r="2.7" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.85"/>
          <circle cx="-1.5" cy="4.2" r="2.7" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.85"/>
          <!-- Cute squeezed > < eyes + peach blush -->
          <path d="M5.6-1.8l2.5 1.1-2.5 1.1M14.2-.8l-2.5 1.1 2.5 1.1" stroke="#352926" stroke-width="1.05" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
          <ellipse cx="4.8" cy="2.8" rx="2" ry="1.1" fill="#ffa6b7" opacity="0.78"/>
          <ellipse cx="14.2" cy="3.8" rx="2" ry="1.1" fill="#ffa6b7" opacity="0.78"/>
          <ellipse cx="9.6" cy="4.2" rx="1.3" ry="1.2" fill="#352926"/>
        </g>
      </g>
    </svg>`;
  }
  if (entry.trend === "recovered") {
    // Pastel rainbow behind + small sun + soft cloud + joyful cheering mochi bean raising chubby paws
    return `<svg class="w-icon" viewBox="0 0 60 48" width="60" height="48" aria-hidden="true">
      <path d="M6 34a24 24 0 0 1 48 0" fill="none" stroke="#fda4af" stroke-width="2.6" stroke-linecap="round" opacity="0.8"/>
      <path d="M9.5 34a20.5 20.5 0 0 1 41 0" fill="none" stroke="#fde047" stroke-width="2.6" stroke-linecap="round" opacity="0.88"/>
      <path d="M13 34a17 17 0 0 1 34 0" fill="none" stroke="#86efac" stroke-width="2.6" stroke-linecap="round" opacity="0.85"/>
      <path d="M16.5 34a13.5 13.5 0 0 1 27 0" fill="none" stroke="#7dd3fc" stroke-width="2.6" stroke-linecap="round" opacity="0.85"/>
      <g class="anim-sun-spin">
        <g stroke="#f59e0b" stroke-width="1.8" stroke-linecap="round">
          <line x1="47" y1="3.5" x2="47" y2="6"/><line x1="47" y1="18" x2="47" y2="20.5"/>
          <line x1="38.5" y1="12" x2="41" y2="12"/><line x1="53" y1="12" x2="55.5" y2="12"/>
        </g>
      </g>
      <circle cx="47" cy="12" r="5" fill="url(#sun-grad)" stroke="#f59e0b" stroke-width="0.8"/>
      <path d="M10 43.5q20-6 40 0" fill="#bbf7d0" stroke="#62ce95" stroke-width="0.8"/>
      <g transform="translate(30, 31)">
        <g class="anim-bean-hop-target">
          <!-- Raised cheering chubby paws -->
          <ellipse cx="-13.6" cy="-5.2" rx="3.1" ry="4" transform="rotate(-30 -13.6 -5.2)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.9"/>
          <ellipse cx="13.6" cy="-5.2" rx="3.1" ry="4" transform="rotate(30 13.6 -5.2)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.9"/>
          <!-- Chubby feet -->
          <ellipse cx="-5.6" cy="11.2" rx="3.6" ry="2.2" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.9"/>
          <ellipse cx="5.6" cy="11.2" rx="3.6" ry="2.2" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.9"/>
          <g class="anim-sprout-wiggle">
            <path d="M0-10.2V-13.6" stroke="#2f6b5a" stroke-width="1.3" stroke-linecap="round"/>
            <path d="M0-13c-3.2-3.4-6.8-1.4-4.8 1 1.4 1.2 3.2.6 4.8-1Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="0.75"/>
            <path d="M0-13c3.2-3.4 6.8-1.4 4.8 1-1.4 1.2-3.2.6-4.8-1Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="0.75"/>
          </g>
          <path d="M-13.8.6c-.2-7 5.8-11.2 13.8-11.2S14-6.4 13.8.6c-.2 6.8-5.4 11.2-13.8 11.2S-13.6 7.4-13.8.6Z" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.15"/>
          <ellipse cx="-5.8" cy="-5.8" rx="4.2" ry="2" transform="rotate(-22 -5.8 -5.8)" fill="#f7fee7" opacity="0.82"/>
          <!-- Smiling curved eyes + peach blush + open cheerful mouth -->
          <path d="M-8.4.4q2.8-3.4 5.6 0M2.8.4q2.8-3.4 5.6 0" stroke="#352926" stroke-width="1.35" fill="none" stroke-linecap="round"/>
          <ellipse cx="-9.2" cy="3" rx="2.7" ry="1.4" fill="#ffa6b7" opacity="0.82"/>
          <path d="M-10.1 2.4l-.8 1.2M-8.5 2.4l-.8 1.2" stroke="#f26d88" stroke-width="0.55" stroke-linecap="round"/>
          <ellipse cx="9.2" cy="3" rx="2.7" ry="1.4" fill="#ffa6b7" opacity="0.82"/>
          <path d="M8.7 2.4l-.8 1.2M10.3 2.4l-.8 1.2" stroke="#f26d88" stroke-width="0.55" stroke-linecap="round"/>
          <path d="M-3.2 3.2q3.2 4.2 6.4 0Z" fill="#f26d88" stroke="#352926" stroke-width="0.8" stroke-linejoin="round"/>
        </g>
      </g>
    </svg>`;
  }
  if (entry.status === "operational") {
    // Beach sunny mochi bean: slightly slid-down sunglasses peeking eyes, hugging iced drink, feet kicked up
    return `<svg class="w-icon" viewBox="0 0 60 48" width="60" height="48" aria-hidden="true">
      <circle class="anim-sun-glow" cx="12" cy="12" r="9.5" fill="#fef08a" opacity="0.48"/>
      <g class="anim-sun-spin">
        <g stroke="#f59e0b" stroke-width="1.8" stroke-linecap="round">
          <line x1="12" y1="2" x2="12" y2="4.2"/><line x1="12" y1="19.8" x2="12" y2="22"/>
          <line x1="2" y1="12" x2="4.2" y2="12"/><line x1="19.8" y1="12" x2="22" y2="12"/>
        </g>
      </g>
      <circle cx="12" cy="12" r="5.5" fill="url(#sun-grad)" stroke="#f59e0b" stroke-width="0.8"/>
      <path class="anim-wave" d="M2 36q14-2.5 28 0t28 0q-1 8-28 8T2 36Z" fill="url(#sea-grad)" opacity="0.82"/>
      <path d="M2 41.5q28-8.5 56 0q-1 5.5-28 5.5T2 41.5Z" fill="url(#sand-grad)"/>
      <g transform="translate(31, 29)">
        <g class="anim-bean-hop-target">
          <!-- Relaxed kicked-up feet -->
          <ellipse cx="-10" cy="10.2" rx="3.8" ry="2.3" transform="rotate(-18 -10 10.2)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.9"/>
          <ellipse cx="9.6" cy="10.6" rx="3.8" ry="2.3" transform="rotate(14 9.6 10.6)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.9"/>
          <g class="anim-sprout-wiggle">
            <path d="M0-10.2V-13.5" stroke="#2f6b5a" stroke-width="1.3" stroke-linecap="round"/>
            <path d="M0-13c-3.2-3.4-6.8-1.4-4.8 1 1.4 1.2 3.2.6 4.8-1Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="0.75"/>
            <path d="M0-13c3.2-3.4 6.8-1.4 4.8 1-1.4 1.2-3.2.6-4.8-1Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="0.75"/>
          </g>
          <path d="M-14 .6c-.2-7 6-11.2 14-11.2S14.2-6.4 14 .6c-.2 6.8-5.6 11.2-14 11.2S-13.8 7.4-14 .6Z" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.15"/>
          <ellipse cx="-5.8" cy="-5.8" rx="4.2" ry="2" transform="rotate(-22 -5.8 -5.8)" fill="#f7fee7" opacity="0.82"/>
          <!-- Playful eyes & brows peeking above slid-down sunglasses -->
          <path d="M-7.8-4.4q2.2-1.2 4 0M3.8-4.4q1.8-1.2 4 0" stroke="#352926" stroke-width="0.9" fill="none" stroke-linecap="round"/>
          <circle cx="-5.6" cy="-2" r="1.7" fill="#352926"/><circle cx="-6.1" cy="-2.6" r=".6" fill="#fff"/>
          <circle cx="5.6" cy="-2" r="1.7" fill="#352926"/><circle cx="5.1" cy="-2.6" r=".6" fill="#fff"/>
          <!-- Slightly slid-down sunglasses -->
          <rect x="-8.6" y="-1" width="7.2" height="4.4" rx="2" fill="#2c3e50" stroke="#0f172a" stroke-width="0.6"/>
          <rect x="1.4" y="-1" width="7.2" height="4.4" rx="2" fill="#2c3e50" stroke="#0f172a" stroke-width="0.6"/>
          <line x1="-1.4" y1="0.8" x2="1.4" y2="0.8" stroke="#0f172a" stroke-width="1.2"/>
          <path d="M-6.8 2.4l2.4-2.6M3.2 2.4l2.4-2.6" stroke="#e0f2fe" stroke-width="0.9" stroke-linecap="round" opacity="0.85"/>
          <!-- Peach blush & happy grin -->
          <ellipse cx="-9.8" cy="4.2" rx="2.4" ry="1.3" fill="#ffa6b7" opacity="0.82"/>
          <ellipse cx="9.8" cy="4.2" rx="2.4" ry="1.3" fill="#ffa6b7" opacity="0.82"/>
          <path d="M-2.4 5.2q2.4 2 4.8 0" stroke="#352926" stroke-width="1" fill="none" stroke-linecap="round"/>
          <!-- Cold drink hugged by chubby paws -->
          <g transform="translate(0, 7.6)">
            <path d="M-3.5-2.6h7l-1.1 7.2h-4.8Z" fill="#fdba74" stroke="#c2410c" stroke-width="0.7"/>
            <ellipse cx="0" cy="-2.6" rx="3.6" ry="1.2" fill="#ffedd5" stroke="#c2410c" stroke-width="0.6"/>
            <path d="M.8-2.6l1.2-3.4 2.6-.7" stroke="#f43f5e" stroke-width="1.15" fill="none" stroke-linecap="round"/>
          </g>
          <circle cx="-4.8" cy="7.6" r="2.7" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.85"/>
          <circle cx="4.8" cy="7.6" r="2.7" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="0.85"/>
        </g>
      </g>
    </svg>`;
  }
  // No data: extra clear, chunky sleepy bean on fluffy cloud bed gripping blanket edge below face!
  return `<svg class="w-icon" viewBox="0 0 60 48" width="60" height="48" aria-hidden="true">
    <g class="anim-cloud-bob">
      <path d="M6 40h46a8.5 8.5 0 0 0 .8-16.9 11.5 11.5 0 0 0-21.6-2A7.8 7.8 0 0 0 6 40Z" fill="url(#cloud-soft)" stroke="#cbd5e1" stroke-width="1"/>
      <g transform="translate(27, 24)">
        <!-- Tilted twin veined sprout -->
        <g transform="rotate(-18 -2 -10)">
          <path d="M-2-10.5V-14" stroke="#2f6b5a" stroke-width="1.4" stroke-linecap="round"/>
          <path d="M-2-13.5c-3.4-3.4-7-1.4-4.8 1.1 1.4 1.2 3.2.6 4.8-1.1Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="0.8"/>
          <path d="M-2-13.5c3.4-3.4 7-1.4 4.8 1.1-1.4 1.2-3.2.6-4.8-1.1Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="0.8"/>
        </g>
        <!-- Prominent plump sleepy bean (face fully above blanket!) -->
        <path d="M-16.5 1.5c-.2-8 6.8-12.6 16.5-12.6S16.7-6.5 16.5 1.5c-.2 7.6-6.2 12-16.5 12S-16.3 9.1-16.5 1.5Z" fill="url(#bean-sleep-grad)" stroke="#2f6b5a" stroke-width="1.2"/>
        <ellipse cx="-6.8" cy="-5.8" rx="4.6" ry="2.2" transform="rotate(-22 -6.8 -5.8)" fill="#f7fee7" opacity="0.82"/>
        <!-- Clear unobstructed closed eye arcs + peach blush -->
        <path d="M-10-.2q3 2.8 6 0M4-.2q3 2.8 6 0" stroke="#352926" stroke-width="1.5" fill="none" stroke-linecap="round"/>
        <ellipse cx="-11.2" cy="3.2" rx="2.9" ry="1.5" fill="#ffa6b7" opacity="0.82"/>
        <ellipse cx="11.2" cy="3.2" rx="2.9" ry="1.5" fill="#ffa6b7" opacity="0.82"/>
        <!-- Cozy striped blanket tucked LOW (below eyes & cheeks) -->
        <path d="M-17.5 8.5q17.5-4.2 35 0v7.5q-17.5 3-35 0Z" fill="#e0f2fe" stroke="#38bdf8" stroke-width="1"/>
        <path d="M-9 7.2v9.4M0 6.8v10M9 7.2v9.4" stroke="#7dd3fc" stroke-width="2.2" opacity="0.7"/>
        <!-- Little chubby paws gripping top edge of blanket -->
        <circle cx="-7.5" cy="7.4" r="3" fill="url(#bean-sleep-grad)" stroke="#2f6b5a" stroke-width="1"/>
        <circle cx="7.5" cy="7.4" r="3" fill="url(#bean-sleep-grad)" stroke="#2f6b5a" stroke-width="1"/>
        <!-- Unobstructed translucent breathing sleep bubble -->
        <g transform="translate(1 3.8)">
          <g class="anim-bubble">
            <circle cx="3" cy="0" r="3.8" fill="#bae6fd" stroke="#0284c7" stroke-width="0.95" opacity="0.88"/>
            <circle cx="1.8" cy="-1.2" r="1" fill="#fff" opacity="0.9"/>
          </g>
        </g>
      </g>
    </g>
    <text class="anim-zzz-1" x="45" y="16" font-size="12" font-weight="800" fill="#64748b">z</text>
    <text class="anim-zzz-2" x="51" y="9" font-size="12" font-weight="800" fill="#94a3b8">Z</text>
  </svg>`;
}

function renderHeroMascot(scene) {
  if (scene === "storm") {
    // Hero storm: smaller storm cloud upper-right, big adorable worried mochi bean (~68px wide) in yellow boots gripping red umbrella
    return `<svg viewBox="0 0 156 104" width="156" height="104" aria-hidden="true">
      <ellipse cx="70" cy="96" rx="40" ry="5.5" fill="#bae6fd" opacity="0.6"/>
      <ellipse cx="70" cy="96" rx="24" ry="3.2" fill="#7dd3fc" opacity="0.55"/>
      <!-- Smaller dark cloud tucked to upper-right -->
      <g class="anim-cloud-bob">
        <path d="M98 30h44a10 10 0 0 0 1.2-19.8 14 14 0 0 0-26.2-2A9.8 9.8 0 0 0 98 30Z" fill="url(#cloud-storm)"/>
        <ellipse cx="116" cy="15" rx="10" ry="5" fill="#e2e8f0" opacity="0.25"/>
      </g>
      <path class="anim-lightning" d="M126 26l-9 14h8.5l-5.5 14 15.5-17h-8.5l5.5-11Z" fill="#fde047" stroke="#b45309" stroke-width="1.2" stroke-linejoin="round"/>
      <g stroke="#38bdf8" stroke-width="2.2" stroke-linecap="round">
        <path class="anim-rain anim-rain-1" d="M108 32l-3.5 9"/>
        <path class="anim-rain anim-rain-2" d="M140 31l-3.5 9"/>
        <path class="anim-rain anim-rain-3" d="M22 26l-3.5 9"/>
      </g>
      <g transform="translate(68, 63)">
        <g class="anim-bean-shiver">
          <!-- Striped scalloped umbrella & shaft running behind paws -->
          <path d="M-44-34C-29-61 29-61 44-34q-11-5.6-22 0-11-5.6-22 0-11-5.6-22 0-11-5.6-22 0Z" fill="url(#umb-red)" stroke="#be123c" stroke-width="1.5" stroke-linejoin="round"/>
          <path d="M-17-50.5C-10.5-45.5-7-39.8-6.5-34M17-50.5C10.5-45.5 7-39.8 6.5-34" stroke="#ffe4e6" stroke-width="2.8" fill="none" opacity="0.9"/>
          <path d="M29-36L37 14q1 9-8 7" stroke="#475569" stroke-width="3" fill="none" stroke-linecap="round"/>
          <!-- Visible bright yellow rain boots -->
          <path d="M-22 25.5h12.5v7.5h-17c0-4.2 2-7.5 4.5-7.5ZM9.5 25.5H22v7.5H5c0-4.2 2-7.5 4.5-7.5Z" fill="url(#coat-yellow)" stroke="#92400e" stroke-width="1.5" stroke-linejoin="round"/>
          <path d="M-24 30.8h14.5M7 30.8h14.5" stroke="#fde68a" stroke-width="1.2" opacity="0.7"/>
          <!-- Signature twin veined sprout -->
          <g class="anim-sprout-wiggle">
            <path d="M0-24V-32" stroke="#2f6b5a" stroke-width="2.5" stroke-linecap="round"/>
            <path d="M0-30.8c-8-8.2-16.5-3.2-11.5 2.4 3.4 2.8 7.8 1.5 11.5-2.4Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="1.3"/>
            <path d="M-1-31.2c-4.2-2.2-7.4-1.8-9.2-.2" stroke="#3f8264" stroke-width="1" fill="none" stroke-linecap="round"/>
            <path d="M0-30.8c8-8.2 16.5-3.2 11.5 2.4-3.4 2.8-7.8 1.5-11.5-2.4Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="1.3"/>
            <path d="M1-31.2c4.2-2.2 7.4-1.8 9.2-.2" stroke="#3f8264" stroke-width="1" fill="none" stroke-linecap="round"/>
          </g>
          <!-- Plump pistachio-mochi body (~66px wide, 42% of hero width!) -->
          <path d="M-33 1.5C-33.5-15.5-19-25 0-25S33.5-15.5 33 1.5c-.5 16.2-13.2 26.5-33 26.5S-32.5 17.7-33 1.5Z" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="2"/>
          <ellipse cx="-14" cy="-14" rx="10" ry="4.6" transform="rotate(-22 -14 -14)" fill="#f7fee7" opacity="0.82"/>
          <ellipse cx="21" cy="17.5" rx="3.4" ry="1.5" transform="rotate(-32 21 17.5)" fill="#fef9c3" opacity="0.88"/>
          <!-- Worried-but-cute face (sympathetic brows, wide-set dark glossy eyes with double sparkles) -->
          <path d="M-19-10l7.5-2.8M19-10l-7.5-2.8" stroke="#352926" stroke-width="2" stroke-linecap="round"/>
          <circle cx="-13.5" cy="-1.2" r="5" fill="#352926"/><circle cx="-15.2" cy="-3" r="1.8" fill="#fff"/><circle cx="-11.9" cy=".6" r=".95" fill="#fff"/>
          <circle cx="13.5" cy="-1.2" r="5" fill="#352926"/><circle cx="11.8" cy="-3" r="1.8" fill="#fff"/><circle cx="15.1" cy=".6" r=".95" fill="#fff"/>
          <!-- Rosy peach blush + tiny diagonal lines -->
          <ellipse cx="-22" cy="7" rx="6.2" ry="3.2" fill="#ffa6b7" opacity="0.82"/>
          <path d="M-24.2 5.6l-1.8 2.8M-20.4 5.6l-1.8 2.8" stroke="#f26d88" stroke-width="1.2" stroke-linecap="round"/>
          <ellipse cx="22" cy="7" rx="6.2" ry="3.2" fill="#ffa6b7" opacity="0.82"/>
          <path d="M20.4 5.6l-1.8 2.8M24.2 5.6l-1.8 2.8" stroke="#f26d88" stroke-width="1.2" stroke-linecap="round"/>
          <!-- Cute small worried mouth -->
          <path d="M-4.8 8.5q4.8-4.6 9.6 0" stroke="#352926" stroke-width="2.1" fill="none" stroke-linecap="round"/>
          <!-- One paw grips the shaft outside the face. -->
          <circle cx="-9" cy="16.5" r="5.5" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.7"/>
          <circle cx="33.5" cy="9" r="6.6" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.7"/>
          <!-- Animated cheek sweat drop -->
          <path class="anim-sweat" d="M-25-17c-2.6 4-2.6 6.8 0 6.8s2.6-2.8 0-6.8Z" fill="#7dd3fc" stroke="#0284c7" stroke-width="1"/>
        </g>
      </g>
    </svg>`;
  }
  if (scene === "rain") {
    // Hero rain: joyful mochi bean (~66px wide) in brimmed yellow raincoat & boots splashing happily!
    return `<svg viewBox="0 0 156 104" width="156" height="104" aria-hidden="true">
      <ellipse cx="78" cy="95" rx="44" ry="6" fill="#bae6fd" opacity="0.72"/>
      <ellipse cx="78" cy="95" rx="26" ry="3.4" fill="#7dd3fc" opacity="0.5"/>
      <!-- Splash arcs beside yellow boots -->
      <path d="M36 90q-5-7-1-10M120 90q5-7 1-10" stroke="#38bdf8" stroke-width="2.4" fill="none" stroke-linecap="round"/>
      <!-- Compact soft clouds at upper corners -->
      <g class="anim-cloud-bob">
        <path d="M12 28h40a9.5 9.5 0 0 0 1-18.9 13 13 0 0 0-24.4-2A9 9 0 0 0 12 28Z" fill="url(#cloud-rain)"/>
        <path d="M106 25h34a7.5 7.5 0 0 0 .8-14.9 10 10 0 0 0-19-1.4A7 7 0 0 0 106 25Z" fill="url(#cloud-soft)" opacity="0.92"/>
      </g>
      <g stroke="#38bdf8" stroke-width="2.4" stroke-linecap="round">
        <path class="anim-rain anim-rain-1" d="M22 30l-3.5 9"/>
        <path class="anim-rain anim-rain-2" d="M132 28l-3.5 9"/>
        <path class="anim-rain anim-rain-3" d="M116 32l-3.5 9"/>
      </g>
      <g transform="translate(78, 60)">
        <g class="anim-bean-hop-target">
          <!-- Yellow rain boots happily stomping puddle -->
          <path d="M-24 27h13.5v8h-18c0-4.4 2-8 4.5-8ZM10.5 27H24v8H6c0-4.4 2-8 4.5-8Z" fill="url(#coat-yellow)" stroke="#92400e" stroke-width="1.5" stroke-linejoin="round"/>
          <!-- Chubby arms in yellow raincoat sleeves waving joyfully -->
          <ellipse cx="-38" cy="8" rx="9" ry="7" transform="rotate(-24 -38 8)" fill="url(#coat-yellow)" stroke="#92400e" stroke-width="1.5"/>
          <circle cx="-44" cy="5.5" r="5.5" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.5"/>
          <ellipse cx="38" cy="8" rx="9" ry="7" transform="rotate(24 38 8)" fill="url(#coat-yellow)" stroke="#92400e" stroke-width="1.5"/>
          <circle cx="44" cy="5.5" r="5.5" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.5"/>
          <!-- Flared yellow raincoat body + hood -->
          <path d="M-36 4C-38-20-22-33 0-33S38-20 36 4l5.5 22q-41.5 8-83 0Z" fill="url(#coat-yellow)" stroke="#92400e" stroke-width="1.8" stroke-linejoin="round"/>
          <!-- Button placket & wooden toggle buttons -->
          <path d="M0 16v14" stroke="#b45309" stroke-width="1.3" opacity="0.5"/>
          <circle cx="0" cy="21" r="1.8" fill="#b45309" opacity="0.72"/>
          <circle cx="0" cy="26.5" r="1.8" fill="#b45309" opacity="0.72"/>
          <!-- Twin veined sprout peeking cheerfully from top of hood -->
          <g class="anim-sprout-wiggle">
            <path d="M0-32V-39" stroke="#2f6b5a" stroke-width="2.4" stroke-linecap="round"/>
            <path d="M0-37.8c-7.5-7.8-15.5-3-10.8 2.2 3.2 2.6 7.4 1.4 10.8-2.2Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="1.25"/>
            <path d="M-1-38c-3.8-2-6.8-1.6-8.4-.2" stroke="#3f8264" stroke-width="0.95" fill="none" stroke-linecap="round"/>
            <path d="M0-37.8c7.5-7.8 15.5-3 10.8 2.2-3.2 2.6-7.4 1.4-10.8-2.2Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="1.25"/>
            <path d="M1-38c3.8-2 6.8-1.6 8.4-.2" stroke="#3f8264" stroke-width="0.95" fill="none" stroke-linecap="round"/>
          </g>
          <!-- Pistachio-mochi face peeking through rounded hood opening -->
          <path d="M-27.5-2C-28-17-16-25 0-25S28-17 27.5-2C27 11.5 16.5 18.5 0 18.5S-27 11.5-27.5-2Z" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.8"/>
          <!-- Rounded protective hood brim -->
          <path d="M-30-14Q0-30 30-14" stroke="#f59e0b" stroke-width="4.4" fill="none" stroke-linecap="round"/>
          <path d="M-28-15Q0-29.5 28-15" stroke="#fef08a" stroke-width="1.8" fill="none" stroke-linecap="round" opacity="0.8"/>
          <ellipse cx="-11.5" cy="-12.5" rx="7.5" ry="3.4" transform="rotate(-18 -11.5 -12.5)" fill="#f7fee7" opacity="0.8"/>
          <!-- Bright joyful smiling face (no angry brows!) -->
          <circle cx="-11.2" cy="-1.2" r="4.8" fill="#352926"/><circle cx="-12.8" cy="-2.9" r="1.75" fill="#fff"/><circle cx="-9.6" cy=".5" r=".9" fill="#fff"/>
          <circle cx="11.2" cy="-1.2" r="4.8" fill="#352926"/><circle cx="9.6" cy="-2.9" r="1.75" fill="#fff"/><circle cx="12.8" cy=".5" r=".9" fill="#fff"/>
          <ellipse cx="-19" cy="5.8" rx="5.5" ry="3" fill="#ffa6b7" opacity="0.85"/>
          <path d="M-21 4.5l-1.6 2.6M-17.6 4.5l-1.6 2.6" stroke="#f26d88" stroke-width="1.15" stroke-linecap="round"/>
          <ellipse cx="19" cy="5.8" rx="5.5" ry="3" fill="#ffa6b7" opacity="0.85"/>
          <path d="M17.6 4.5l-1.6 2.6M21 4.5l-1.6 2.6" stroke="#f26d88" stroke-width="1.15" stroke-linecap="round"/>
          <path d="M-6.8 6.5q6.8 8.5 13.6 0Z" fill="#f26d88" stroke="#352926" stroke-width="1.6" stroke-linejoin="round"/>
        </g>
      </g>
    </svg>`;
  }
  if (scene === "recovery") {
    // Hero recovery: sweeping pastel rainbow behind, peeking sun, big happy mochi bean raising both chubby paws!
    return `<svg viewBox="0 0 156 104" width="156" height="104" aria-hidden="true">
      <!-- Sweeping pastel rainbow behind the bean -->
      <path d="M18 88a60 60 0 0 1 120 0" fill="none" stroke="#fda4af" stroke-width="6.5" stroke-linecap="round" opacity="0.72"/>
      <path d="M26 88a52 52 0 0 1 104 0" fill="none" stroke="#fde047" stroke-width="6.5" stroke-linecap="round" opacity="0.82"/>
      <path d="M34 88a44 44 0 0 1 88 0" fill="none" stroke="#86efac" stroke-width="6.5" stroke-linecap="round" opacity="0.8"/>
      <path d="M42 88a36 36 0 0 1 72 0" fill="none" stroke="#7dd3fc" stroke-width="6.5" stroke-linecap="round" opacity="0.8"/>
      <!-- Small radiant sun peeking on upper right -->
      <circle class="anim-sun-glow" cx="128" cy="24" r="16" fill="#fef08a" opacity="0.45"/>
      <g class="anim-sun-spin">
        <g stroke="#f59e0b" stroke-width="2.4" stroke-linecap="round">
          <line x1="128" y1="6" x2="128" y2="10"/><line x1="128" y1="38" x2="128" y2="42"/>
          <line x1="110" y1="24" x2="114" y2="24"/><line x1="142" y1="24" x2="146" y2="24"/>
          <line x1="115.3" y1="11.3" x2="118.1" y2="14.1"/><line x1="137.9" y1="33.9" x2="140.7" y2="36.7"/>
        </g>
      </g>
      <circle cx="128" cy="24" r="9.5" fill="url(#sun-grad)" stroke="#f59e0b" stroke-width="1"/>
      <!-- Soft mint grass mound & tiny closed red umbrella -->
      <path d="M12 92Q78 78 144 92Q138 101 78 101T12 92Z" fill="#bbf7d0" stroke="#62ce95" stroke-width="1.2"/>
      <path d="M123 92l6-24 5 2Z" fill="url(#umb-red)" stroke="#be123c" stroke-width="1.2" stroke-linejoin="round"/>
      <path d="M131 69l2-5q2-4 5 0" stroke="#475569" stroke-width="1.8" stroke-linecap="round"/>
      <!-- Big joyful mochi bean (~68px wide) -->
      <g transform="translate(76, 62)">
        <g class="anim-bean-hop-target">
          <!-- Raised cheering chubby paws -->
          <ellipse cx="-35" cy="-14" rx="7.8" ry="10.2" transform="rotate(-32 -35 -14)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.8"/>
          <ellipse cx="35" cy="-14" rx="7.8" ry="10.2" transform="rotate(32 35 -14)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.8"/>
          <!-- Chubby feet -->
          <ellipse cx="-14" cy="28" rx="9" ry="5.6" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.8"/>
          <ellipse cx="14" cy="28" rx="9" ry="5.6" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.8"/>
          <g class="anim-sprout-wiggle">
            <path d="M0-24.5V-32.5" stroke="#2f6b5a" stroke-width="2.5" stroke-linecap="round"/>
            <path d="M0-31.2c-8-8.2-16.5-3.2-11.5 2.4 3.4 2.8 7.8 1.5 11.5-2.4Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="1.3"/>
            <path d="M-1-31.6c-4.2-2.2-7.4-1.8-9.2-.2" stroke="#3f8264" stroke-width="1" fill="none" stroke-linecap="round"/>
            <path d="M0-31.2c8-8.2 16.5-3.2 11.5 2.4-3.4 2.8-7.8 1.5-11.5-2.4Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="1.3"/>
            <path d="M1-31.6c4.2-2.2 7.4-1.8 9.2-.2" stroke="#3f8264" stroke-width="1" fill="none" stroke-linecap="round"/>
          </g>
          <path d="M-34 1.5C-34.5-16-19.5-25.5 0-25.5S34.5-16 34 1.5c-.5 16.6-13.6 27-34 27S-33.5 18.1-34 1.5Z" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="2"/>
          <ellipse cx="-14" cy="-14.5" rx="10.2" ry="4.6" transform="rotate(-22 -14 -14.5)" fill="#f7fee7" opacity="0.82"/>
          <ellipse cx="21.5" cy="18" rx="3.4" ry="1.5" transform="rotate(-32 21.5 18)" fill="#fef9c3" opacity="0.88"/>
          <!-- Smiling curved happy eyes (◠ ◠) + peach blush + open cheer mouth -->
          <path d="M-21 .8q7.2-9 14.4 0M6.6 .8q7.2-9 14.4 0" stroke="#352926" stroke-width="3.2" fill="none" stroke-linecap="round"/>
          <ellipse cx="-22.5" cy="7.5" rx="6.5" ry="3.4" fill="#ffa6b7" opacity="0.86"/>
          <path d="M-24.8 6l-1.8 2.8M-20.8 6l-1.8 2.8" stroke="#f26d88" stroke-width="1.2" stroke-linecap="round"/>
          <ellipse cx="22.5" cy="7.5" rx="6.5" ry="3.4" fill="#ffa6b7" opacity="0.86"/>
          <path d="M20.8 6l-1.8 2.8M24.8 6l-1.8 2.8" stroke="#f26d88" stroke-width="1.2" stroke-linecap="round"/>
          <path d="M-8 8.2q8 10.5 16 0Z" fill="#f26d88" stroke="#352926" stroke-width="1.8" stroke-linejoin="round"/>
        </g>
      </g>
    </svg>`;
  }
  if (scene === "quiet") {
    // Hero quiet: extra fluffy cloud bed, unobstructed closed eyes & breathing bubble, chubby paws gripping striped blanket edge!
    return `<svg viewBox="0 0 156 104" width="156" height="104" aria-hidden="true">
      <path d="M22 20l1.8 4.2 4.2 1.8-4.2 1.8L22 32l-1.8-4.2L16 26l4.2-1.8Z" fill="#fde047" opacity="0.88"/>
      <g class="anim-cloud-bob">
        <!-- Fluffy pillowy cloud bed -->
        <path d="M18 90h118a19 19 0 0 0 2-37.8 26 26 0 0 0-48.6-6.2 18 18 0 0 0-30 2A19 19 0 0 0 18 90Z" fill="url(#cloud-soft)" stroke="#cbd5e1" stroke-width="1.4"/>
        <ellipse cx="44" cy="64" rx="18" ry="8" fill="#ffffff" opacity="0.72"/>
        <ellipse cx="110" cy="66" rx="16" ry="7" fill="#ffffff" opacity="0.65"/>
        <!-- Big sleepy pastel pistachio mochi bean (~68px wide), face completely uncovered -->
        <g transform="translate(76, 54)">
          <!-- Tilted twin veined sprout -->
          <g transform="translate(-8 -22) rotate(-18)">
            <g class="anim-sprout-wiggle">
              <path d="M0 0V-8" stroke="#2f6b5a" stroke-width="2.4" stroke-linecap="round"/>
              <path d="M0-6.8c-7.5-7.6-15.5-2.8-10.8 2.2 3.2 2.6 7.4 1.4 10.8-2.2Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="1.25"/>
              <path d="M-1-7c-3.8-2-6.8-1.6-8.4-.2" stroke="#3f8264" stroke-width="0.95" fill="none" stroke-linecap="round"/>
              <path d="M0-6.8c7.5-7.6 15.5-2.8 10.8 2.2-3.2 2.6-7.4 1.4-10.8-2.2Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="1.25"/>
              <path d="M1-7c3.8-2 6.8-1.6 8.4-.2" stroke="#3f8264" stroke-width="0.95" fill="none" stroke-linecap="round"/>
            </g>
          </g>
          <path d="M-34 2.5C-34.5-15-19.5-24.5 0-24.5S34.5-15 34 2.5c-.5 16-13.6 25.5-34 25.5S-33.5 18.5-34 2.5Z" fill="url(#bean-sleep-grad)" stroke="#2f6b5a" stroke-width="1.95"/>
          <ellipse cx="-14" cy="-13.5" rx="10" ry="4.6" transform="rotate(-22 -14 -13.5)" fill="#f7fee7" opacity="0.82"/>
          <!-- Unobstructed peaceful closed eye arcs -->
          <path d="M-20.5-1.5q6.5 6 13 0M7.5-1.5q6.5 6 13 0" stroke="#352926" stroke-width="2.8" fill="none" stroke-linecap="round"/>
          <!-- Peach blush + tiny diagonal lines -->
          <ellipse cx="-22.5" cy="5.5" rx="6.2" ry="3.2" fill="#ffa6b7" opacity="0.84"/>
          <path d="M-24.8 4.2l-1.8 2.6M-21 4.2l-1.8 2.6" stroke="#f26d88" stroke-width="1.15" stroke-linecap="round"/>
          <ellipse cx="22.5" cy="5.5" rx="6.2" ry="3.2" fill="#ffa6b7" opacity="0.84"/>
          <path d="M21 4.2l-1.8 2.6M24.8 4.2l-1.8 2.6" stroke="#f26d88" stroke-width="1.15" stroke-linecap="round"/>
          <!-- Cozy striped mint-blue blanket resting LOW below face -->
          <path d="M-36 16.5q36-9.5 72 0v17.5q-36 7-72 0Z" fill="#e0f2fe" stroke="#38bdf8" stroke-width="1.6" stroke-linejoin="round"/>
          <path d="M-19 13.5v22.2M0 12.2v24.4M19 13.5v22.2" stroke="#7dd3fc" stroke-width="4.2" opacity="0.65"/>
          <!-- Chubby little paws clearly peeking out and gripping top edge of blanket -->
          <circle cx="-15.5" cy="14" r="6.2" fill="url(#bean-sleep-grad)" stroke="#2f6b5a" stroke-width="1.65"/>
          <circle cx="15.5" cy="14" r="6.2" fill="url(#bean-sleep-grad)" stroke="#2f6b5a" stroke-width="1.65"/>
          <!-- Unobstructed translucent breathing sleep bubble next to mouth -->
          <g transform="translate(2 7.2)">
            <g class="anim-bubble">
              <circle cx="6.8" cy="0" r="7.5" fill="#bae6fd" stroke="#0284c7" stroke-width="1.4" opacity="0.86"/>
              <circle cx="4.4" cy="-2.6" r="1.9" fill="#ffffff" opacity="0.9"/>
            </g>
          </g>
        </g>
      </g>
      <text class="anim-zzz-1" x="116" y="34" font-size="16" font-weight="800" fill="#64748b">z</text>
      <text class="anim-zzz-2" x="130" y="19" font-size="18" font-weight="800" fill="#94a3b8">Z</text>
    </svg>`;
  }
  // Hero sun: big adorable pistachio-mochi bean (~70px wide) lounging on golden beach,
  // sunglasses slid slightly down nose showing playful brows/eyes, hugging iced drink, feet kicked up!
  return `<svg viewBox="0 0 156 104" width="156" height="104" aria-hidden="true">
    <!-- Compact spinning sun upper-left -->
    <circle class="anim-sun-glow" cx="26" cy="24" r="18" fill="#fef08a" opacity="0.46"/>
    <g class="anim-sun-spin">
      <g stroke="#f59e0b" stroke-width="2.8" stroke-linecap="round">
        <line x1="26" y1="5" x2="26" y2="9.5"/><line x1="26" y1="38.5" x2="26" y2="43"/>
        <line x1="7" y1="24" x2="11.5" y2="24"/><line x1="40.5" y1="24" x2="45" y2="24"/>
        <line x1="12.6" y1="10.6" x2="15.8" y2="13.8"/><line x1="36.2" y1="34.2" x2="39.4" y2="37.4"/>
        <line x1="39.4" y1="10.6" x2="36.2" y2="13.8"/><line x1="15.8" y1="34.2" x2="12.6" y2="37.4"/>
      </g>
    </g>
    <circle cx="26" cy="24" r="10.8" fill="url(#sun-grad)" stroke="#f59e0b" stroke-width="1.2"/>
    <!-- Gentle ocean wave horizon -->
    <path class="anim-wave" d="M2 70q26-5 52 0t52 0t52 0q-3 22-78 22T2 70Z" fill="url(#sea-grad)" opacity="0.88"/>
    <path d="M12 75q14-2 28 0M112 74q14-2 28 0" stroke="#e0f2fe" stroke-width="1.6" stroke-linecap="round" opacity="0.72" fill="none"/>
    <!-- Golden beach sand -->
    <path d="M2 82q76-18 152 0Q150 102 78 102T2 82Z" fill="url(#sand-grad)"/>
    <!-- Striped beach towel beneath bean -->
    <path d="M36 86l74-8 14 14-76 6Z" fill="#fff1f2" stroke="#fda4af" stroke-width="1.1"/>
    <path d="M52 84l14 12.5M72 82l14 12.5M92 80l14 12.5" stroke="#fb7185" stroke-width="3.2" opacity="0.82"/>
    <!-- Beach umbrella tucked neatly on far right -->
    <path d="M138 30l-9 50" stroke="#92400e" stroke-width="2.4" stroke-linecap="round"/>
    <g transform="translate(138, 30) rotate(18)">
      <path d="M-24 4C-15-14 15-14 24 4Z" fill="#fff1f2" stroke="#e11d48" stroke-width="1.1"/>
      <path d="M-10-8.5L-13.5 4h9.5l1.6-13.5Z" fill="url(#umb-red)"/>
      <path d="M8.5-9l2.6 13H20C18-1.5 13.5-6 8.5-9Z" fill="url(#umb-red)"/>
    </g>
    <!-- Big adorable sunbathing pistachio-mochi bean (~70px wide, 45% of hero width!) -->
    <g transform="translate(76, 60) rotate(-6)">
      <!-- Playfully kicked-up chubby feet -->
      <ellipse cx="-24" cy="25.5" rx="9.5" ry="5.8" transform="rotate(-22 -24 25.5)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.8"/>
      <ellipse cx="22" cy="27" rx="9.5" ry="5.8" transform="rotate(16 22 27)" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.8"/>
      <!-- Signature twin veined sprout -->
      <g class="anim-sprout-wiggle">
        <path d="M0-24.5V-32.5" stroke="#2f6b5a" stroke-width="2.5" stroke-linecap="round"/>
        <path d="M0-31.2c-8-8.2-16.5-3.2-11.5 2.4 3.4 2.8 7.8 1.5 11.5-2.4Z" fill="#b7f382" stroke="#2f6b5a" stroke-width="1.3"/>
        <path d="M-1-31.6c-4.2-2.2-7.4-1.8-9.2-.2" stroke="#3f8264" stroke-width="1" fill="none" stroke-linecap="round"/>
        <path d="M0-31.2c8-8.2 16.5-3.2 11.5 2.4-3.4 2.8-7.8 1.5-11.5-2.4Z" fill="#7dd87d" stroke="#2f6b5a" stroke-width="1.3"/>
        <path d="M1-31.6c4.2-2.2 7.4-1.8 9.2-.2" stroke="#3f8264" stroke-width="1" fill="none" stroke-linecap="round"/>
      </g>
      <!-- Plump pistachio-mochi body -->
      <path d="M-35 1.5C-35.5-16-20-25.5 0-25.5S35.5-16 35 1.5c-.5 16.6-14 27-35 27S-34.5 18.1-35 1.5Z" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="2"/>
      <ellipse cx="-14.5" cy="-14.5" rx="10.5" ry="4.8" transform="rotate(-22 -14.5 -14.5)" fill="#f7fee7" opacity="0.82"/>
      <ellipse cx="22.5" cy="18" rx="3.4" ry="1.5" transform="rotate(-32 22.5 18)" fill="#fef9c3" opacity="0.88"/>
      <!-- Playful eyebrows & sparkling upper eyes peeking above slid-down sunglasses -->
      <path d="M-19.5-11.2q5.2-3 9.8 0M9.7-11.2q4.6-3 9.8 0" stroke="#352926" stroke-width="1.9" fill="none" stroke-linecap="round"/>
      <circle cx="-13.5" cy="-5.2" r="4.2" fill="#352926"/><circle cx="-14.9" cy="-6.8" r="1.5" fill="#fff"/>
      <g class="wink"><circle cx="13.5" cy="-5.2" r="4.2" fill="#352926"/><circle cx="12.1" cy="-6.8" r="1.5" fill="#fff"/></g>
      <!-- Slightly slid-down rounded dark sunglasses -->
      <rect x="-21.5" y="-2.2" width="18" height="10.8" rx="4.6" fill="#2c3e50" stroke="#0f172a" stroke-width="1.4"/>
      <rect x="3.5" y="-2.2" width="18" height="10.8" rx="4.6" fill="#2c3e50" stroke="#0f172a" stroke-width="1.4"/>
      <line x1="-3.5" y1="2.2" x2="3.5" y2="2.2" stroke="#0f172a" stroke-width="2.4"/>
      <path d="M-17 5.8l5.8-6M8 5.8l5.8-6" stroke="#e0f2fe" stroke-width="2" stroke-linecap="round" opacity="0.84"/>
      <!-- Rosy peach blush + tiny diagonal lines -->
      <ellipse cx="-24.5" cy="9.8" rx="6" ry="3.2" fill="#ffa6b7" opacity="0.86"/>
      <path d="M-26.6 8.5l-1.6 2.6M-23 8.5l-1.6 2.6" stroke="#f26d88" stroke-width="1.15" stroke-linecap="round"/>
      <ellipse cx="24.5" cy="9.8" rx="6" ry="3.2" fill="#ffa6b7" opacity="0.86"/>
      <path d="M23 8.5l-1.6 2.6M26.6 8.5l-1.6 2.6" stroke="#f26d88" stroke-width="1.15" stroke-linecap="round"/>
      <!-- Happy relaxed smile -->
      <path d="M-6 10q5.5 5.6 11 0" stroke="#352926" stroke-width="2" fill="none" stroke-linecap="round"/>
      <!-- Chilled tropical drink hugged against belly -->
      <g transform="translate(13, 20.5) rotate(10)">
        <path d="M-8-6h16l-2.6 16.5h-10.8Z" fill="#fdba74" stroke="#c2410c" stroke-width="1.4"/>
        <ellipse cx="0" cy="-6" rx="8.2" ry="2.6" fill="#ffedd5" stroke="#c2410c" stroke-width="1.1"/>
        <rect x="-3.4" y="-3" width="4.8" height="4.4" rx="1" transform="rotate(14 -3.4 -3)" fill="#e0f2fe" opacity="0.9"/>
        <path d="M2.2-6l-2.8-4.5-8 3.2" stroke="#f43f5e" stroke-width="2.4" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
        <path d="M-8.5-6a5.4 5.4 0 0 1 5.4-5.4v5.4Z" fill="#a8ee8e" stroke="#2f6b5a" stroke-width="1.1"/>
      </g>
      <!-- Chubby round paws hugging the drink -->
      <circle cx="1" cy="20" r="5.6" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.7"/>
      <circle cx="24" cy="19" r="5.6" fill="url(#bean-grad)" stroke="#2f6b5a" stroke-width="1.7"/>
    </g>
  </svg>`;
}

function renderTimelineBars(entry, granularity) {
  const slots = Array.isArray(entry.timeline) ? entry.timeline : [];
  const barCls = granularity === "hour" ? "bar-hr" : "bar-day";
  return `<div class="bars ${granularity === "hour" ? "bars-hr" : "bars-day"}" aria-label="${escapeHtml(entry.display_name)} ${granularity === "hour" ? "近 24 小时" : "历史"}健康状态">${slots
    .map((slot, idx) => {
      const isLatest = idx === slots.length - 1;
      const pct = slot.health_rate !== null ? Math.round(slot.health_rate * 100) : null;
      const stCls =
        slot.status === "operational"
          ? "b-ok"
          : slot.status === "degraded"
            ? "b-warn"
            : slot.status === "outage"
              ? "b-err"
              : "b-none";
      return `<span class="bar-seg ${barCls} ${stCls}${isLatest ? " b-latest" : ""}" data-tip="${escapeHtml(slot.bucket)}" data-rate="${pct ?? ""}" data-n="${slot.effective_samples}" data-state="${slot.status}"></span>`;
    })
    .join("")}</div>`;
}

function renderWeatherRow(entry, granularity, selectedVersion) {
  const meta = getWeatherMeta(entry);
  const isInsufficient = entry.status === "high_risk" || entry.effective_samples < 5;
  const pct = !isInsufficient && entry.health_rate !== null ? Math.round(entry.health_rate * 100) : null;
  const change = comparison(entry);
  const regionText = entry.region === "domestic" ? "国内" : "海外";
  const errLabel = entry.top_error_code ? ERROR_LABELS[entry.top_error_code] || entry.top_error_code : "";
  const seen = Array.isArray(entry.versions_seen) ? entry.versions_seen : [];
  const versionSummary =
    selectedVersion !== "all"
      ? entry.total_count > 0
        ? `仅 v${escapeHtml(selectedVersion)}`
        : `v${escapeHtml(selectedVersion)} 暂无样本`
      : seen.length === 1
        ? `v${escapeHtml(seen[0])}`
        : seen.length > 1
          ? `v${escapeHtml(seen[0])} 等 ${seen.length} 版`
          : "等待上报";
  const subParts = [regionText];
  if (entry.status === "high_risk") subParts.push("暂不支持投稿");
  if (entry.since_label) subParts.push(escapeHtml(entry.since_label));
  if (entry.trend === "regressed" && errLabel) subParts.push(escapeHtml(errLabel));

  const rateFoot = isInsufficient
    ? "样本不足"
    : granularity === "hour"
      ? "近 24 小时"
      : `近 ${entry.timeline.length} 天`;

  return `<article class="w-row" data-region="${escapeHtml(entry.region)}" data-platform="${escapeHtml(entry.platform)}">
    <button type="button" class="w-row-btn" aria-expanded="false">
      <div class="w-plat">
        <span class="w-icon-wrap">${renderWeatherIcon(entry)}</span>
        <div class="w-plat-text">
          <div class="w-plat-line">
            <span class="plat-name">${escapeHtml(entry.display_name)}</span>
            <span class="badge ${meta.cls}">${meta.label}</span>
          </div>
          <div class="w-plat-sub">${subParts.join(" · ")}</div>
        </div>
      </div>
      <div class="w-metrics">
        ${renderTimelineBars(entry, granularity)}
        <div class="w-rate">
          <div class="rate-num">${pct !== null ? `${pct}%` : "—"}</div>
          <div class="rate-foot">${rateFoot}</div>
        </div>
      </div>
    </button>
    <div class="w-detail" hidden>
      <div><span class="dl">${change.period}</span><span class="dv">${change.rates}${change.delta ? `（${change.delta}）` : ""}</span></div>
      <div><span class="dl">窗口内常见错误</span><span class="dv">${errLabel ? escapeHtml(errLabel) : "无显著异常"}</span></div>
      <div><span class="dl">有效样本 / 总上报</span><span class="dv">${entry.effective_samples} / ${entry.total_count}</span></div>
      <div><span class="dl">版本 · 平均耗时</span><span class="dv">${versionSummary}${entry.avg_duration_ms !== null ? ` · ${(entry.avg_duration_ms / 1000).toFixed(1)}s` : ""}</span></div>
    </div>
  </article>`;
}

export function renderStatusHtml(payload) {
  const w = payload.window;
  const granularity = payload.granularity || (w === "24h" ? "hour" : "day");
  const selVer = payload.selected_version || "all";
  const availVers = Array.isArray(payload.available_versions) ? payload.available_versions : [];
  const latest = payload.latest_release || null;
  const clientVer = payload.client_version || null;
  const hasNewer = latest && clientVer && isNewerVersion(latest.version, clientVer);
  const s = payload.summary;

  const allEntries = PLATFORMS.map((p) => weatherEntry(payload.platforms[p.key])).sort(
    (a, b) => severityRank(a) - severityRank(b)
  );
  const regressed = allEntries.filter((e) => e.trend === "regressed");
  const sunny = allEntries.filter((e) => e.status === "operational");
  const quiet = allEntries.filter((e) => e.status === "no_data");
  const attention = allEntries.filter((e) => !["operational", "no_data"].includes(e.status));
  // A static risk warning is not evidence of community activity.
  const adverse = attention.filter((e) => e.status !== "high_risk");
  const outages = adverse.filter((e) => e.status === "outage");
  const recovered = sunny.filter((e) => e.trend === "recovered");
  const insufficient = quiet.length + attention.length - adverse.length;
  const windowLabel = w === "24h" ? "近 24 小时" : w === "7d" ? "近 7 天" : "近 14 天";
  const summaryParts = [
    sunny.length && `${sunny.length} 个晴朗`,
    outages.length && `${outages.length} 个异常`,
    adverse.length > outages.length && `${adverse.length - outages.length} 个波动`,
    insufficient && `${insufficient} 个样本不足`,
  ].filter(Boolean);

  let scene, heroTitle, heroSubHtml;
  const chipHtml = summaryParts.length
    ? `<div class="hero-sub hero-chips"><span class="sum-chip sum-win">${windowLabel}</span>${summaryParts
        .map((part) => `<span class="sum-chip">${part}</span>`)
        .join("")}</div>`
    : "";

  if (adverse.length) {
    scene = outages.length ? "storm" : "rain";
    heroTitle = regressed.length
      ? `有 ${regressed.length} 个平台变天了`
      : outages.length
        ? `有 ${outages.length} 个平台持续阴雨`
        : `有 ${adverse.length} 个平台飘了点阵雨`;
    heroSubHtml = chipHtml;
  } else if (!sunny.length) {
    scene = "quiet";
    heroTitle = "小豆打盹中，等待更多样本";
    heroSubHtml = `<p class="hero-sub">${windowLabel}，每个平台攒够 5 条有效样本就能播报。</p>`;
  } else if (recovered.length) {
    scene = "recovery";
    heroTitle = `有 ${recovered.length} 个平台雨过天晴啦`;
    heroSubHtml = chipHtml;
  } else {
    scene = "sun";
    heroTitle = `${sunny.length} 个平台晴空万里`;
    heroSubHtml = insufficient
      ? chipHtml
      : `<p class="hero-sub">${windowLabel}，所有平台的健康率都在 85% 以上。</p>`;
  }

  const scenePrompts = {
    sun: "点一下小豆，沾点好天气",
    recovery: "点一下小豆，庆祝放晴",
    rain: "点一下小豆，借你半把伞",
    storm: "点一下小豆，给它打打气",
    quiet: "点一下小豆，轻轻叫醒它",
  };

  const versionOptions = [
    `<option value="all"${selVer === "all" ? " selected" : ""}>全部版本</option>`,
    ...availVers.map((v) => {
      const tags = [];
      if (latest && v === latest.version) tags.push("最新");
      if (clientVer && v === clientVer) tags.push("当前本机");
      const label = `v${escapeHtml(v)}${tags.length ? `（${tags.join(" · ")}）` : ""}`;
      return `<option value="${escapeHtml(v)}"${selVer === v ? " selected" : ""}>${label}</option>`;
    }),
  ].join("");

  const scopeLabel = selVer === "all" ? "全部版本汇总" : `仅 v${escapeHtml(selVer)}`;
  const latestBanner = latest
    ? `最新正式版：<a href="${escapeHtml(latest.release_url)}" target="_blank" rel="noreferrer" class="ver-link">v${escapeHtml(latest.version)}</a> · `
    : "";

  const clientBanner = clientVer
    ? `<section class="client-bar">
        <div class="client-info">
          <span>你当前客户端版本：<strong class="mono">v${escapeHtml(clientVer)}</strong></span>
          ${
            hasNewer
              ? `<span class="badge st-warn">发现新版 v${escapeHtml(latest.version)}</span>`
              : latest && latest.version === clientVer
                ? `<span class="badge st-ok">已是最新正式版</span>`
                : ""
          }
        </div>
        <div class="client-links">
          <a href="${escapeHtml(buildPageHref({ windowKey: w, version: clientVer, client: clientVer }))}" class="${selVer === clientVer ? "active" : ""}">只看我的版本</a>
          ${
            latest && latest.version !== clientVer
              ? `<a href="${escapeHtml(buildPageHref({ windowKey: w, version: latest.version, client: clientVer }))}" class="${selVer === latest.version ? "active" : ""}">只看最新版 v${escapeHtml(latest.version)}</a>`
              : ""
          }
          <a href="${escapeHtml(buildPageHref({ windowKey: w, version: "all", client: clientVer }))}" class="${selVer === "all" ? "active" : ""}">全部版本</a>
        </div>
      </section>`
    : "";

  const regressedCards = regressed.length
    ? `<section class="alert-box">
        <div class="alert-head">
          <span class="alert-title"><span class="pulse-dot"></span>变天预警</span>
          <span class="alert-sub">选择平台查看详情</span>
        </div>
        <div class="alert-grid">
          ${regressed.map((e) => {
            const change = comparison(e);
            return `<button type="button" class="alert-card" data-jump="${escapeHtml(e.platform)}">
              <strong>${escapeHtml(e.display_name)}</strong>
              <span class="ac-flow">${change.rates}</span>
              <span class="ac-note">${change.period}</span>
              <span class="delta-err">${change.delta}</span>
            </button>`;
          }).join("")}
        </div>
      </section>`
    : "";

  const timelineAxisLabel = granularity === "hour" ? "近 24 小时" : `近 ${w === "7d" ? 7 : 14} 天`;

  const versionRows = payload.versions.length
    ? payload.versions
        .map(
          (v) => `<tr>
            <td class="mono"><a class="ver-link" href="${escapeHtml(buildPageHref({ windowKey: w, version: v.app_version, client: clientVer }))}">v${escapeHtml(v.app_version)}</a>${latest && v.app_version === latest.version ? ' <span class="badge st-ok">最新</span>' : ""}</td>
            <td>${escapeHtml(v.display_name)} <span class="muted mono">${escapeHtml(v.platform)}</span></td>
            <td class="num">${v.total_count}</td>
            <td class="num">${v.effective_samples}</td>
            <td class="num">${formatPct(v.health_rate)}</td>
            <td class="num">${formatPct(v.success_rate)}</td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="6" class="empty">当前时间窗口内暂无社区自愿上报的聚合数据（桌面端默认关闭上报，可在「设置」中自愿开启）。</td></tr>`;

  const crashRows = payload.recent_crashes.length
    ? payload.recent_crashes
        .map(
          (c) => `<tr>
            <td class="mono">${escapeHtml(c.day_bucket)}</td>
            <td class="mono">v${escapeHtml(c.app_version)}</td>
            <td>${escapeHtml(c.source)}${c.platform ? ` / ${escapeHtml(c.platform)}` : ""}</td>
            <td class="mono">${escapeHtml(c.error_code || "—")}</td>
            <td>${escapeHtml(c.summary)}</td>
            <td class="num">${c.occurrences}</td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="6" class="empty">近 7 天${selVer === "all" ? "" : ` v${escapeHtml(selVer)}`} 暂无脱敏异常摘要。</td></tr>`;

  const apiQs = new URLSearchParams({ window: w });
  if (selVer !== "all") apiQs.set("version", selVer);

  return `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>撒豆 · 平台气象台</title>
  <link rel="icon" href="/favicon.ico?v=3" sizes="any" />
  <link rel="icon" href="/favicon.png?v=3" type="image/png" sizes="64x64" />
  <link rel="icon" href="/favicon.svg?v=3" type="image/svg+xml" />
  <link rel="apple-touch-icon" href="/apple-touch-icon.png?v=3" sizes="180x180" />
  <style>
    :root {
      color-scheme: light dark;
      --bg: #faf9f5;
      --card: #ffffff;
      --soft: #f2f7f5;
      --text: #16242d;
      --muted: #4b6172;
      --border: #e2ebe7;
      --track: #e6efec;
      --ok: #0a7a5c;
      --ok-bg: rgba(16, 185, 129, 0.12);
      --warn: #945507;
      --warn-bg: rgba(245, 158, 11, 0.13);
      --err: #be2a4a;
      --err-bg: rgba(225, 29, 72, 0.09);
      --risk: #8f4f09;
      --risk-bg: rgba(245, 158, 11, 0.13);
      --none: #536675;
      --none-bg: rgba(100, 116, 139, 0.11);
      --bar-none: #d4e0e6;
      --accent: #183649;
      --accent-text: #ffffff;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #0f161f;
        --card: #16202c;
        --soft: #1d2a38;
        --text: #f1f6f9;
        --muted: #a2b6c7;
        --border: #28384a;
        --track: #223142;
        --ok: #4ad9a5;
        --ok-bg: rgba(52, 211, 153, 0.16);
        --warn: #fcd34d;
        --warn-bg: rgba(251, 191, 36, 0.16);
        --err: #ffa3b5;
        --err-bg: rgba(251, 113, 133, 0.16);
        --risk: #fcd34d;
        --risk-bg: rgba(251, 191, 36, 0.16);
        --none: #a8bacb;
        --none-bg: rgba(148, 163, 184, 0.15);
        --bar-none: #324457;
        --accent: #7dd3fc;
        --accent-text: #0c1926;
      }
    }
    * { box-sizing: border-box; }
    :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
    .w-row-btn:focus-visible { outline: 2px solid var(--ok); outline-offset: -3px; border-radius: 12px; }
    .privacy, footer { overflow-wrap: anywhere; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .wrap { max-width: 920px; margin: 0 auto; padding: 28px 18px 64px; }
    header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 14px; margin-bottom: 18px; }
    h1 { display: flex; align-items: center; gap: 9px; margin: 0; font-size: 22px; letter-spacing: -0.02em; }
    .brand-logo { width: 1.45em; height: 1.45em; flex: none; fill: #008B57; }
    @media (prefers-color-scheme: dark) {
      .brand-logo { fill: #67F89B; }
      .brand-logo ellipse { fill: #D1FC56; }
    }
    .sub { margin: 4px 0 0; font-size: 12px; color: var(--muted); }
    .wins { display: inline-flex; border: 1px solid var(--border); background: var(--card); border-radius: 10px; padding: 3px; gap: 2px; }
    .wins a { text-decoration: none; font-size: 12px; font-weight: 500; padding: 6px 12px; border-radius: 7px; color: var(--muted); white-space: nowrap; }
    .wins a.active { background: var(--accent); color: var(--accent-text); }

    .client-bar {
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
      margin-bottom: 16px; padding: 10px 14px; border-radius: 12px;
      border: 1px solid var(--border); background: var(--card); font-size: 12px;
    }
    .client-info, .client-links { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
    .client-links a {
      text-decoration: none; color: var(--muted); border: 1px solid var(--border);
      padding: 3px 10px; border-radius: 999px; font-size: 12px;
    }
    .client-links a.active { background: var(--accent); color: var(--accent-text); border-color: var(--accent); }

    /* Hero Broadcast Card */
    .hero {
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
      padding: 18px 5% 18px 28px; margin-bottom: 16px; border-radius: 20px;
      background: linear-gradient(112deg, var(--card) 14%, color-mix(in srgb, var(--sky) 19%, var(--card)) 62%, color-mix(in srgb, var(--sky2) 22%, var(--card)));
      border: 1px solid color-mix(in srgb, var(--sky) 36%, var(--border));
    }
    @media (prefers-color-scheme: dark) {
      .hero {
        background: linear-gradient(112deg, var(--card) 16%, color-mix(in srgb, var(--sky) 13%, var(--card)) 64%, color-mix(in srgb, var(--sky2) 15%, var(--card)));
        border-color: color-mix(in srgb, var(--sky) 28%, var(--border));
      }
    }
    .hero-sun { --sky: #7dd3fc; --sky2: #86efac; --signal: var(--ok); }
    .hero-recovery { --sky: #6ee7b7; --sky2: #93c5fd; --signal: var(--ok); }
    .hero-rain { --sky: #7dd3fc; --sky2: #bae6fd; --signal: var(--warn); }
    .hero-storm { --sky: #9db7e6; --sky2: #c7d6f5; --signal: var(--err); }
    .hero-quiet { --sky: #c4b5fd; --sky2: #bfdbfe; --signal: var(--muted); }
    .hero-body { min-width: 0; }
    .hero-title { margin: 7px 0; font-size: clamp(19px, 3vw, 26px); line-height: 1.32; text-wrap: balance; }
    .hero-sub { margin: 0; font-size: 14px; text-wrap: balance; }
    .hero-chips { display: flex; flex-wrap: wrap; gap: 6px 8px; margin-top: 4px; }
    .sum-chip {
      display: inline-flex; align-items: center; white-space: nowrap; font-size: 13px;
      padding: 2px 10px; border-radius: 999px; font-variant-numeric: tabular-nums;
      background: color-mix(in srgb, var(--card) 82%, transparent);
      border: 1px solid color-mix(in srgb, var(--border) 88%, transparent);
      color: var(--text);
    }
    .sum-win { color: var(--muted); }
    .fresh-pill, .egg-quip { font-size: 12px; color: var(--muted); }
    .fresh-pill { display: flex; align-items: center; gap: 7px; font-variant-numeric: tabular-nums; }
    .fresh-pill::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--signal); }
    .egg-quip { display: block; margin-top: 12px; }
    .mascot-btn {
      min-width: 0; border: 0; background: transparent; padding: 0; cursor: pointer; border-radius: 22px;
      flex: 0 0 31%; max-width: 220px; transition: transform 0.16s ease;
    }
    .mascot-btn svg { display: block; width: 100%; height: auto; aspect-ratio: 3 / 2; overflow: visible; }
    .mascot-btn:hover { transform: scale(1.05); }
    .mascot-btn:active { transform: scale(0.95); }

    /* Popped pistachio-mochi bean Easter egg */
    .bean-particle {
      position: fixed; width: 13px; height: 10px; border-radius: 999px;
      background: radial-gradient(circle at 35% 30%, #f1fcd3 0%, #a8ee8e 48%, #62ce95 100%);
      border: 1px solid #2f6b5a; pointer-events: none; z-index: 9999;
      animation: bean-pop 0.72s cubic-bezier(0.22, 0.85, 0.36, 1) forwards;
    }
    .bean-particle::after {
      content: ""; position: absolute; right: 2px; bottom: 1.5px; width: 3px; height: 1.5px;
      border-radius: 999px; background: #fef9c3; transform: rotate(-30deg);
    }
    @keyframes bean-pop {
      0% { transform: translate(0, 0) scale(1) rotate(0deg); opacity: 1; }
      100% { transform: translate(var(--dx), var(--dy)) scale(0.65) rotate(var(--rot)); opacity: 0; }
    }
    @keyframes mascot-bounce {
      0%, 100% { transform: scale(1, 1); }
      35% { transform: scale(1.08, 0.92); }
      65% { transform: scale(0.96, 1.05); }
    }
    @keyframes wink { 0%, 100% { transform: scaleY(1); } 45%, 65% { transform: scaleY(0.13); } }
    .mascot-btn.popping .wink { transform-box: fill-box; transform-origin: center; animation: wink 0.46s ease; }
    .mascot-btn.popping { animation: mascot-bounce 0.38s ease; }

    /* Sudden regression callout */
    .alert-box {
      background: var(--card); border: 1px solid var(--border); border-radius: 16px;
      padding: 14px 16px; margin-bottom: 18px;
    }
    .alert-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px; font-size: 12px; }
    .alert-title { display: inline-flex; align-items: center; gap: 7px; font-weight: 700; }
    .alert-sub { color: var(--muted); }
    .pulse-dot { width: 8px; height: 8px; border-radius: 999px; background: var(--err); animation: s-pulse 1.8s ease-in-out infinite; }
    .alert-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(235px,100%), 1fr)); gap: 8px; }
    .alert-card {
      display: grid; grid-template-columns: 1fr auto; gap: 5px 8px; align-items: center;
      text-align: left; border: 1px solid var(--border); background: var(--bg); color: var(--text);
      border-radius: 10px; padding: 10px 12px; cursor: pointer; font: inherit; font-size: 13px;
      font-variant-numeric: tabular-nums;
    }
    .alert-card:hover { border-color: var(--muted); background: var(--soft); }
    .ac-flow, .delta-err { text-align: right; font-weight: 600; }
    .ac-note, .delta-err { font-size: 12px; }
    .ac-note { color: var(--muted); }
    .delta-err { color: var(--err); }

    /* Toolbar */
    .toolbar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin: 18px 0 12px; }
    .r-tabs { display: inline-flex; background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 3px; gap: 2px; }
    .r-tab {
      border: 0; background: transparent; color: var(--muted); font: inherit; font-size: 12px; font-weight: 500;
      padding: 5px 12px; border-radius: 7px; cursor: pointer;
    }
    .r-tab[aria-pressed="true"] { background: var(--accent); color: var(--accent-text); font-weight: 600; }
    .axis-hint { font-size: 12px; color: var(--muted); }

    /* Grouped Weather List */
    .group { margin-bottom: 18px; }
    .group-title { margin: 0 0 8px 4px; font-size: 12px; font-weight: 600; color: var(--muted); }
    .list-card { background: var(--card); border: 1px solid var(--border); border-radius: 16px; overflow: hidden; }
    .w-row { border-bottom: 1px solid var(--border); }
    .w-row:last-child { border-bottom: none; }
    .w-icon { overflow: visible; }
    .w-row-btn {
      width: 100%; border: 0; background: transparent; color: var(--text); font: inherit;
      padding: 11px 16px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
      gap: 12px; cursor: pointer; text-align: left; transition: background 0.12s ease;
    }
    .w-row-btn:is(:hover,[aria-expanded="true"]) { background: var(--soft); }
    .mascot-btn.popping .anim-bean-hop-target,
    .w-row-btn:is(:hover,:focus-visible) .anim-bean-hop-target { transform-box: fill-box; transform-origin: center bottom; animation: bean-hop 0.45s ease; }
    .w-plat { display: flex; align-items: center; gap: 10px; min-width: 205px; }
    .w-icon-wrap { width: 60px; height: 48px; display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; }
    .w-plat-line { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
    .plat-name { font-size: 14px; font-weight: 600; }
    .w-plat-sub { font-size: 12px; color: var(--muted); margin-top: 1px; }
    .badge { font-size: 12px; font-weight: 600; padding: 1px 8px; border-radius: 999px; white-space: nowrap; }
    .st-ok { color: var(--ok); background: var(--ok-bg); }
    .st-warn { color: var(--warn); background: var(--warn-bg); }
    .st-err { color: var(--err); background: var(--err-bg); }
    .st-risk { color: var(--risk); background: var(--risk-bg); }
    .st-none { color: var(--none); background: var(--none-bg); }

    .w-metrics { display: flex; align-items: center; gap: 14px; margin-left: auto; max-width: 100%; }
    .bars { display: inline-flex; align-items: center; padding: 4px; }
    .bars-hr { gap: 3px; }
    .bars-day { gap: 4px; }
    .bar-seg { display: inline-block; border-radius: 999px; flex-shrink: 0; transition: transform 0.14s ease; cursor: pointer; }
    .bar-seg:is(:hover,.inspected) { transform: scaleY(1.24); outline: 1px solid var(--text); }
    .bar-hr { width: 5px; height: 22px; }
    .bar-day { width: 9px; height: 24px; }
    .b-ok { background: #1cb086; }
    .b-warn { background: #efa82f; }
    .b-err { background: #e2536e; }
    .b-none { background: var(--bar-none); }
    .b-latest { outline: 1.5px solid var(--text); outline-offset: 1px; }

    .w-rate { width: 66px; text-align: right; font-variant-numeric: tabular-nums; flex-shrink: 0; }
    .rate-num { font-size: 14px; font-weight: 700; line-height: 1.2; }
    .rate-foot { font-size: 12px; color: var(--muted); line-height: 1.2; margin-top: 2px; }

    .w-detail {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(158px, 1fr)); gap: 10px 16px;
      padding: 12px 16px 14px 86px; background: var(--soft); border-top: 1px solid var(--border); font-size: 12px;
    }
    .w-detail[hidden] { display: none; }
    .w-detail .dl { display: block; color: var(--muted); }
    .w-detail .dv { display: block; font-weight: 600; margin-top: 2px; font-variant-numeric: tabular-nums; }

    /* Quiet chips for no_data platforms */
    .quiet-grid { padding: 12px 14px; display: flex; flex-wrap: wrap; gap: 8px; }
    .quiet-chip {
      display: inline-flex; align-items: center; gap: 4px; padding: 4px 10px 4px 4px;
      border-radius: 999px; border: 1px solid var(--border); background: var(--bg);
      font-size: 12px; color: var(--muted);
    }
    .quiet-chip .w-icon { width: 38px; height: 30px; }

    /* Collapsible Developer & Privacy Drawer */
    details.dev-drawer {
      margin-top: 26px; background: var(--card); border: 1px solid var(--border);
      border-radius: 16px; overflow: hidden;
    }
    details.dev-drawer > summary {
      list-style: none; cursor: pointer; padding: 13px 16px; font-size: 12px; font-weight: 600;
      color: var(--muted); display: flex; justify-content: space-between; align-items: center; gap: 10px;
    }
    details.dev-drawer > summary::-webkit-details-marker { display: none; }
    details.dev-drawer > summary:hover { background: var(--soft); }
    details.dev-drawer[open] .chev { transform: rotate(90deg); }
    .chev { display: inline-block; transition: transform 0.16s ease; }
    .drawer-body { padding: 4px 16px 18px; border-top: 1px solid var(--border); }
    .drawer-controls { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; padding: 12px 0 4px; }
    .ver-form { display: inline-flex; align-items: center; gap: 8px; font-size: 12px; color: var(--muted); }
    .ver-select {
      height: 32px; border-radius: 8px; border: 1px solid var(--border); background: var(--card);
      color: var(--text); padding: 0 10px; font-size: 12px;
    }
    .ver-link { color: var(--text); text-decoration: none; font-weight: 600; }
    .ver-link:hover { text-decoration: underline; }
    .drawer-body h3 { font-size: 13px; margin: 16px 0 8px; }
    .table-wrap { overflow-x: auto; border: 1px solid var(--border); border-radius: 10px; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }
    th { font-weight: 600; color: var(--muted); background: var(--soft); white-space: nowrap; }
    tr:last-child td { border-bottom: none; }
    .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
    .muted { color: var(--muted); }
    .empty { text-align: center; color: var(--muted); padding: 18px; }
    .privacy {
      margin-top: 16px; padding: 12px 14px; border-radius: 10px; border: 1px solid var(--border);
      background: var(--soft); font-size: 12px; color: var(--muted);
    }
    .privacy strong, .privacy a { color: var(--text); }

    footer {
      margin-top: 18px; font-size: 12px; color: var(--muted);
      display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px;
    }
    footer a { color: var(--muted); }

    /* Tooltip */
    #tip {
      position: fixed; z-index: 9999; pointer-events: none; opacity: 0;
      transform: translate(-50%, -100%) translateY(-8px); transition: opacity 0.12s ease;
      background: var(--card); color: var(--text); border: 1px solid var(--border);
      border-radius: 10px; padding: 7px 10px; font-size: 12px; box-shadow: 0 8px 22px rgba(15, 23, 42, 0.14);
      width: max-content; max-width: calc(100vw - 20px);
    }
    #tip.show { opacity: 1; }

    /* Pure CSS hardware-accelerated weather & bean animations */
    @keyframes s-pulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: 0.45; transform: scale(1.25); } }
    @keyframes sun-spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
    @keyframes sun-glow { 0%, 100% { opacity: 0.28; transform: scale(0.95); } 50% { opacity: 0.52; transform: scale(1.06); } }
    @keyframes cloud-bob { 0%, 100% { transform: translateY(0px); } 50% { transform: translateY(-2.4px); } }
    @keyframes lightning-flash {
      0%, 66%, 100% { opacity: 0.62; }
      69% { opacity: 1; }
      72% { opacity: 0.48; }
      75% { opacity: 1; }
      82% { opacity: 0.62; }
    }
    @keyframes rain-fall {
      0% { transform: translate(0, 0); opacity: 0; }
      20% { opacity: 0.95; }
      100% { transform: translate(-3.5px, 10px); opacity: 0; }
    }
    @keyframes wind-sweep {
      0% { stroke-dashoffset: 0; }
      100% { stroke-dashoffset: -48; }
    }
    @keyframes bean-sway {
      0%, 100% { transform: rotate(0deg); }
      50% { transform: rotate(8deg); }
    }
    @keyframes bean-shiver {
      0%, 66%, 84%, 100% { transform: translate(0, 0) rotate(0deg); }
      69% { transform: translate(-1.8px, 0) rotate(-3deg); }
      72% { transform: translate(1.8px, 0) rotate(3deg); }
      75% { transform: translate(-1px, 0) rotate(-2deg); }
    }
    @keyframes bean-hop {
      0%, 100% { transform: translateY(0) scale(1, 1); }
      40% { transform: translateY(-4px) scale(0.95, 1.07); }
      75% { transform: translateY(0) scale(1.06, 0.94); }
    }
    @keyframes sprout-wiggle {
      0%, 100% { transform: rotate(-4deg); }
      50% { transform: rotate(8deg); }
    }
    @keyframes sweat-drop {
      0% { transform: translateY(0); opacity: 0; }
      22% { opacity: 0.95; }
      100% { transform: translateY(6px); opacity: 0; }
    }
    @keyframes sleep-bubble {
      0%, 100% { transform: scale(0.7); opacity: 0.72; }
      50% { transform: scale(1.16); opacity: 0.95; }
    }
    @keyframes leaf-blow {
      0% { transform: translate(-10px, 0) rotate(0deg); opacity: 0; }
      18% { opacity: 0.95; }
      85% { opacity: 0.9; }
      100% { transform: translate(34px, -4px) rotate(220deg); opacity: 0; }
    }
    @keyframes wave-drift {
      0%, 100% { transform: translateX(0); }
      50% { transform: translateX(-3px); }
    }
    @keyframes zzz-float {
      0% { transform: translate(0, 0) scale(0.8); opacity: 0; }
      30% { opacity: 0.95; }
      100% { transform: translate(3px, -8px) scale(1.08); opacity: 0; }
    }

    .anim-sun-spin { animation: sun-spin 18s linear infinite; transform-box: fill-box; transform-origin: center; }
    .anim-sun-glow { animation: sun-glow 3.2s ease-in-out infinite; transform-box: fill-box; transform-origin: center; }
    .anim-cloud-bob { animation: cloud-bob 3.6s ease-in-out infinite; }
    .anim-lightning { animation: lightning-flash 3.2s infinite; }
    .anim-rain { animation: rain-fall 1.25s linear infinite; }
    .anim-rain-1 { animation-delay: 0s; }
    .anim-rain-2 { animation-delay: 0.38s; }
    .anim-rain-3 { animation-delay: 0.78s; }
    .anim-wind-1 { animation: wind-sweep 2.1s linear infinite; }
    .anim-wind-2 { animation: wind-sweep 2.6s linear infinite reverse; }
    .anim-bean-sway { animation: bean-sway 2.2s ease-in-out infinite; transform-box: fill-box; transform-origin: left center; }
    .anim-bean-shiver { animation: bean-shiver 3.2s infinite; transform-box: fill-box; transform-origin: center bottom; }
    .anim-sprout-wiggle { animation: sprout-wiggle 3s ease-in-out infinite; transform-box: fill-box; transform-origin: center bottom; }
    .anim-sweat { animation: sweat-drop 1.8s ease-in infinite; }
    .anim-bubble { animation: sleep-bubble 2.8s ease-in-out infinite; transform-box: fill-box; transform-origin: left center; }
    .anim-leaf-blow { animation: leaf-blow 2.4s linear infinite; transform-box: fill-box; transform-origin: center; }
    .anim-wave { animation: wave-drift 4.2s ease-in-out infinite; }
    .anim-zzz-1 { animation: zzz-float 2.8s ease-out infinite; }
    .anim-zzz-2 { animation: zzz-float 2.8s ease-out 1.4s infinite; }

    /* Animate the lead scene at rest. Rows wake up individually. */
    .w-row-btn:not(:hover,:focus-visible) .w-icon *, .quiet-chip:not(:hover) .w-icon * {
      animation: none;
    }
    .anim-zzz-1, .anim-zzz-2 { transform-box: fill-box; transform-origin: center; }
    @media (max-width: 640px) {
      .wrap { padding: 16px 12px 36px; }
      header { gap: 10px; margin-bottom: 12px; }
      h1 { font-size: 20px; }
      .hero { gap: 4px; padding: 16px; border-radius: 16px; margin-bottom: 12px; }
      .hero-sub { font-size: 13px; }
      .hero-chips { gap: 4px; }
      .sum-chip { font-size: 12px; padding: 1px 6px; }
      .sum-win { display: none; }
      .axis-hint { display: none; }
      .mascot-btn { flex-basis: 38%; }
      .egg-quip { margin-top: 7px; }
      .alert-box { padding: 12px; }
      .alert-grid { gap: 0; }
      .alert-card { border: 0; border-radius: 0; padding: 8px 0; background: transparent; gap: 2px; }
      .alert-card + .alert-card { border-top: 1px solid var(--border); }
      .alert-head { margin-bottom: 2px; }
      .w-row-btn { gap: 5px; padding: 10px 12px; }
      .w-metrics { gap: 6px; }
      .bars-hr { gap: clamp(2px, 0.85vw, 4px); }
      .toolbar { gap: 8px; margin-top: 12px; }
      .toolbar::after { content: "点色条看详情"; color: var(--muted); font-size: 12px; }

      .drawer-controls, .ver-form { flex-wrap: wrap; }
      .ver-select { max-width: 100%; }
      details.dev-drawer > summary { display: block; }
      details.dev-drawer > summary > span + span { display: none; }
      .w-detail { padding-left: 16px; }
      .w-detail > div:first-child { grid-column: 1 / -1; }
      .w-metrics { width: 100%; justify-content: space-between; margin-left: 0; }
      .bar-hr { width: clamp(3px, 1.15vw, 5px); }
      .bar-day { width: clamp(6px, 2vw, 9px); }
    }
    @media (prefers-reduced-motion: reduce) {
      .mascot-btn:is(:hover,:active), .bar-seg:is(:hover,.inspected) { transform: none; }
      *, *::before, *::after { animation: none !important; transition: none !important; }
    }
  </style>
</head>
<body>
  <svg width="0" height="0" style="position:absolute;width:0;height:0;overflow:hidden" aria-hidden="true">
    <defs>
      <radialGradient id="bean-grad" cx="35%" cy="28%" r="68%">
        <stop offset="0%" stop-color="#f1fcd3"/><stop offset="48%" stop-color="#a8ee8e"/><stop offset="100%" stop-color="#62ce95"/>
      </radialGradient>
      <radialGradient id="bean-sleep-grad" cx="35%" cy="28%" r="68%">
        <stop offset="0%" stop-color="#f6fde0"/><stop offset="52%" stop-color="#bbf4a6"/><stop offset="100%" stop-color="#77d8a8"/>
      </radialGradient>
      <linearGradient id="coat-yellow" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#fef08a"/><stop offset="65%" stop-color="#facc15"/><stop offset="100%" stop-color="#eab308"/>
      </linearGradient>
      <radialGradient id="sun-grad" cx="38%" cy="35%" r="65%">
        <stop offset="0%" stop-color="#fef9c3"/><stop offset="55%" stop-color="#fde047"/><stop offset="100%" stop-color="#f59e0b"/>
      </radialGradient>
      <linearGradient id="sand-grad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#fef3c7"/><stop offset="100%" stop-color="#f7c96e"/>
      </linearGradient>
      <linearGradient id="sea-grad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#bae6fd"/><stop offset="100%" stop-color="#38bdf8"/>
      </linearGradient>
      <linearGradient id="cloud-storm" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#94a3b8"/><stop offset="100%" stop-color="#64748b"/>
      </linearGradient>
      <linearGradient id="cloud-rain" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#e2e8f0"/><stop offset="100%" stop-color="#94a3b8"/>
      </linearGradient>
      <linearGradient id="cloud-soft" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#ffffff"/><stop offset="100%" stop-color="#e6f2f5"/>
      </linearGradient>
      <linearGradient id="umb-red" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#fda4af"/><stop offset="100%" stop-color="#f43f5e"/>
      </linearGradient>
      <linearGradient id="umb-amber" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#fde68a"/><stop offset="100%" stop-color="#f59e0b"/>
      </linearGradient>
    </defs>
  </svg>
  <div class="wrap">
    <header>
      <div>
        <h1>
          <svg class="brand-logo" aria-hidden="true" viewBox="0 0 1000 1000">
            <path fill-rule="evenodd" d="${BEAN_BODY}"/>
            ${SEEDS.map(({ transform, rx, ry }) => `<ellipse transform="${transform}" rx="${rx}" ry="${ry}"/>`).join("")}
          </svg>
          撒豆 · 平台气象台
        </h1>
        <p class="sub">${latestBanner}统计口径：<strong>${scopeLabel}</strong> · 健康率已剔除登录过期与参数错误 · 最多保留 ${RETENTION_DAYS} 天</p>
      </div>
      <nav class="wins" aria-label="统计时间粒度">
        <a href="${escapeHtml(buildPageHref({ windowKey: "24h", version: selVer, client: clientVer }))}" class="${w === "24h" ? "active" : ""}"${w === "24h" ? ' aria-current="page"' : ""}>近 24 小时</a>
        <a href="${escapeHtml(buildPageHref({ windowKey: "7d", version: selVer, client: clientVer }))}" class="${w === "7d" ? "active" : ""}"${w === "7d" ? ' aria-current="page"' : ""}>近 7 天</a>
        <a href="${escapeHtml(buildPageHref({ windowKey: "14d", version: selVer, client: clientVer }))}" class="${w === "14d" ? "active" : ""}"${w === "14d" ? ' aria-current="page"' : ""}>近 14 天</a>
      </nav>
    </header>

    ${clientBanner}

    <section class="hero hero-${scene}">
      <div class="hero-body">
        <div class="fresh-pill" id="fresh-pill" data-ts="${escapeHtml(payload.generated_at)}">更新于 ${escapeHtml(payload.generated_at.slice(11, 16))} UTC</div>
        <h2 class="hero-title">${heroTitle}</h2>
        ${heroSubHtml}
        <span class="egg-quip" id="egg-quip" role="status">${scenePrompts[scene]}</span>
      </div>
      <button type="button" class="mascot-btn" id="mascot-btn" data-scene="${scene}" aria-label="点小豆子撒一把好运豆">
        ${renderHeroMascot(scene)}
      </button>
    </section>

    ${regressedCards}

    <div class="toolbar">
      <div class="r-tabs" role="group" aria-label="地区筛选">
        ${[["all", "全部"], ["domestic", "国内"], ["overseas", "海外"]].map(([region, label]) => {
          const count = allEntries.filter((e) => region === "all" || e.region === region).length;
          return `<button type="button" class="r-tab" aria-pressed="${region === "all"}" data-rf="${region}">${label} ${count}</button>`;
        }).join("")}
      </div>
      <span class="axis-hint">${timelineAxisLabel}健康率 · 悬停或用左右键查看</span>
    </div>

    ${
      attention.length
        ? `<section class="group" data-group>
            <h3 class="group-title">需要留意（<span data-count>${attention.length}</span>）</h3>
            <div class="list-card">${attention.map((e) => renderWeatherRow(e, granularity, selVer)).join("")}</div>
          </section>`
        : ""
    }

    ${
      sunny.length
        ? `<section class="group" data-group>
            <h3 class="group-title">晴朗平台（<span data-count>${sunny.length}</span>）</h3>
            <div class="list-card">${sunny.map((e) => renderWeatherRow(e, granularity, selVer)).join("")}</div>
          </section>`
        : ""
    }

    ${
      quiet.length
        ? `<section class="group" data-group>
            <h3 class="group-title">暂无足量观测样本（<span data-count>${quiet.length}</span>）</h3>
            <div class="list-card">
              <div class="quiet-grid">
                ${quiet
                  .map(
                    (e) =>
                      `<span class="quiet-chip" data-region="${escapeHtml(e.region)}">${renderWeatherIcon(e)}${escapeHtml(e.display_name)}</span>`
                  )
                  .join("")}
              </div>
            </div>
          </section>`
        : ""
    }

    <details class="dev-drawer"${selVer !== "all" ? " open" : ""}>
      <summary>
        <span><span class="chev">▸</span> 开发者明细（版本筛选 · 版本 × 平台成功率 · 崩溃摘要 · 隐私说明）</span>
        <span>${selVer === "all" ? "默认折叠" : `当前：仅 v${escapeHtml(selVer)}`}</span>
      </summary>
      <div class="drawer-body">
        <div class="drawer-controls">
          <form class="ver-form" method="GET" action="/">
            <input type="hidden" name="window" value="${escapeHtml(w)}" />
            ${clientVer ? `<input type="hidden" name="client" value="${escapeHtml(clientVer)}" />` : ""}
            <label for="ver-select">按客户端版本查看</label>
            <select id="ver-select" name="version" class="ver-select" onchange="this.form.submit()">
              ${versionOptions}
            </select>
          </form>
          <span class="muted" style="font-size:12px">近 7 天脱敏异常：${s.total_crashes_7d} 次 · 窗口总样本：${s.total_samples}</span>
        </div>

        <h3>版本 × 平台成功率明细（全部版本）</h3>
        <div class="table-wrap">
          <table>
            <thead>
              <tr><th>版本</th><th>平台</th><th class="num">总上报</th><th class="num">有效样本</th><th class="num">适配器健康率</th><th class="num">原始成功率</th></tr>
            </thead>
            <tbody>${versionRows}</tbody>
          </table>
        </div>

        <h3>近 7 天脱敏异常摘要（Top 20${selVer === "all" ? "" : ` · 仅 v${escapeHtml(selVer)}`}）</h3>
        <div class="table-wrap">
          <table>
            <thead>
              <tr><th>日期</th><th>版本</th><th>来源 / 平台</th><th>错误分类</th><th>脱敏摘要</th><th class="num">次数</th></tr>
            </thead>
            <tbody>${crashRows}</tbody>
          </table>
        </div>

        <section class="privacy">
          <strong>透明遥测与隐私承诺（参考 Go Telemetry / Syncthing / Home Assistant）</strong><br />
          本服务代码完全开源（MIT）：<a href="${WORKER_SOURCE_URL}" target="_blank" rel="noreferrer">${WORKER_SOURCE_URL}</a>。<br />
          不记录 IP、不含 Cookie / Token / 设备 ID / 稿件标题或正文，所有统计仅按小时聚合计数，数据保留 ${RETENTION_DAYS} 天后自动清理。
          桌面端默认<strong>关闭</strong>匿名上报，仅在「设置 → 平台实时状态与透明匿名共建」中由用户自愿开启后才会发送。
        </section>
      </div>
    </details>

    <footer>
      <span>JSON 接口：<a href="/api/v1/status?${escapeHtml(apiQs.toString())}">/api/v1/status?${escapeHtml(apiQs.toString())}</a></span>
      <span><a href="${GITHUB_REPO_URL}" target="_blank" rel="noreferrer">GitHub 仓库</a> · Built by MakerGain Labs</span>
    </footer>
  </div>
  <div id="tip" role="status"></div>
  <script>
    (function(){
      var fp = document.getElementById("fresh-pill");
      if (fp && fp.dataset.ts) {
        var d = new Date(fp.dataset.ts);
        if (!isNaN(d.getTime())) {
          fp.textContent = "更新于 " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
        }
      }
      var reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
      var quipsByScene = {
        sun: ["墨镜一戴，今天顺顺利利！", "好运豆已撒出，稿件起飞～", "天气这么好，喝口冰饮慢慢发！"],
        recovery: ["彩虹出来啦，收伞收伞！", "阴天翻篇，好运豆补货成功～", "刚放晴，先试水一颗稳稳的！"],
        rain: ["小阵雨不怕，小豆帮你挡一点。", "喝口热茶，等云飘过去再发～", "雨靴穿好了，稳稳踩过去！"],
        storm: ["哎呀打雷啦！先躲躲等放晴～", "小豆吓得抱紧伞，先发晴朗平台吧。", "拍拍小豆：风雨总会过去的！"],
        quiet: ["呼噜呼噜……再攒几条样本就醒！", "小豆翻了个身，梦里全是绿灯。", "嘘，再给它盖紧一点被子～"]
      };
      var qi = 0;
      var mb = document.getElementById("mascot-btn");
      var qt = document.getElementById("egg-quip");
      if (mb) {
        var sceneKey = mb.dataset.scene || "sun";
        var quips = quipsByScene[sceneKey] || quipsByScene.sun;
        mb.addEventListener("click", function () {
          if (qt) qt.textContent = quips[qi++ % quips.length];
          if (reduced.matches) return;
          mb.classList.remove("popping"); void mb.offsetWidth; mb.classList.add("popping");
          var r = mb.getBoundingClientRect();
          var cx = r.left + r.width / 2, cy = r.top + r.height / 2;
          for (var i = 0; i < 6; i++) {
            var b = document.createElement("span");
            b.className = "bean-particle";
            var ang = (-Math.PI * 0.85) + (i * Math.PI * 0.7 / 5) + (Math.random() - 0.5) * 0.25;
            var dist = 42 + Math.random() * 44;
            b.style.left = cx + "px"; b.style.top = cy + "px";
            b.style.setProperty("--dx", Math.cos(ang) * dist + "px");
            b.style.setProperty("--dy", Math.sin(ang) * dist + "px");
            b.style.setProperty("--rot", (Math.random() * 360 - 180) + "deg");
            document.body.appendChild(b);
            setTimeout(function (el) { el.remove(); }, 760, b);
          }
        });
      }
      function setOpen(btn, open) {
        btn.parentElement.querySelector(".w-detail").hidden = !open;
        btn.setAttribute("aria-expanded", String(open));
      }
      function filterRegion(region) {
        document.querySelectorAll(".r-tab").forEach(function (tab) {
          tab.setAttribute("aria-pressed", String(tab.dataset.rf === region));
        });
        document.querySelectorAll("[data-group]").forEach(function (group) {
          var count = 0;
          group.querySelectorAll("[data-region]").forEach(function (el) {
            var visible = region === "all" || el.dataset.region === region;
            el.style.display = visible ? "" : "none";
            if (visible) count++;
          });
          group.querySelector("[data-count]").textContent = count;
          group.hidden = !count;
        });
      }
      document.querySelectorAll(".r-tab").forEach(function (tab) {
        tab.addEventListener("click", function () { filterRegion(tab.dataset.rf); });
      });
      document.querySelectorAll("[data-jump]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var row = document.querySelector('.w-row[data-platform="' + btn.dataset.jump + '"]');
          if (!row) return;
          if (row.style.display === "none") filterRegion("all");
          var rb = row.querySelector(".w-row-btn");
          setOpen(rb, true);
          rb.focus({ preventScroll: true });
          row.scrollIntoView({ behavior: reduced.matches ? "auto" : "smooth", block: "center" });
        });
      });

      var tip = document.getElementById("tip");
      var inspected = null;
      var stWord = { operational: "正常", degraded: "波动", outage: "异常", no_data: "无样本" };
      function hideTip() {
        if (inspected) inspected.classList.remove("inspected");
        inspected = null;
        tip.classList.remove("show");
        tip.textContent = "";
      }
      function showTip(el) {
        hideTip();
        inspected = el;
        el.classList.add("inspected");
        var d = el.dataset;
        var when = d.tip.length === 10 ? d.tip + " UTC" :
          new Date(d.tip).toLocaleString([], { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
        var rate = d.rate ? d.rate + "% · " + d.n + " 条 · " : "";
        tip.textContent = when + " · " + rate + stWord[d.state];
        var rect = el.getBoundingClientRect();
        var margin = tip.offsetWidth / 2 + 10;
        tip.style.left = Math.max(margin, Math.min(innerWidth - margin, rect.left + rect.width / 2)) + "px";
        tip.style.top = (rect.top < tip.offsetHeight + 12 ? rect.bottom + tip.offsetHeight + 16 : rect.top) + "px";
        tip.classList.add("show");
      }
      document.querySelectorAll(".w-row-btn").forEach(function (btn) {
        btn.addEventListener("click", function (e) {
          var bar = e.target.closest("[data-tip]");
          if (bar) return showTip(bar);
          setOpen(btn, btn.getAttribute("aria-expanded") !== "true");
        });
        btn.addEventListener("keydown", function (e) {
          if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
          e.preventDefault();
          var bars = btn.querySelectorAll("[data-tip]");
          if (!bars.length) return;
          var index = Array.prototype.indexOf.call(bars, inspected);
          if (index < 0) index = e.key === "ArrowLeft" ? bars.length - 1 : 0;
          else index = Math.max(0, Math.min(bars.length - 1, index + (e.key === "ArrowLeft" ? -1 : 1)));
          showTip(bars[index]);
        });
        btn.addEventListener("blur", hideTip);
      });
      document.addEventListener("pointerover", function (e) {
        if (e.pointerType === "mouse" && e.target.matches("[data-tip]")) showTip(e.target);
      });
      document.addEventListener("pointerout", function (e) {
        if (e.pointerType === "mouse" && e.target === inspected) hideTip();
      });
      document.addEventListener("pointerdown", function (e) { if (!e.target.matches("[data-tip]")) hideTip(); });
      document.addEventListener("keydown", function (e) { if (e.key === "Escape") hideTip(); });
      window.addEventListener("scroll", hideTip, { passive: true });
      window.addEventListener("resize", hideTip);
    })();
  </script>
</body>
</html>`;
}

export async function purgeExpiredRows(env, now = new Date()) {
  const cutoffDate = new Date(now.getTime() - RETENTION_DAYS * 24 * 3600 * 1000);
  const cutoffHour = hourBucketUtc(cutoffDate);
  const cutoffDay = dayBucketUtc(cutoffDate);
  const [res1, res2] = await Promise.all([
    env.DB.prepare("DELETE FROM publish_hourly_stats WHERE hour_bucket < ?").bind(cutoffHour).run(),
    env.DB.prepare("DELETE FROM crash_groups WHERE day_bucket < ?").bind(cutoffDay).run(),
  ]);
  try {
    await env.DB.prepare("DELETE FROM risk_signal_daily WHERE day_bucket < ?").bind(cutoffDay).run();
  } catch {
    // 旧数据库还没有这张表
  }
  return { cutoffHour, cutoffDay, deletedStats: res1?.meta?.changes ?? 0, deletedCrashes: res2?.meta?.changes ?? 0 };
}

export async function handleRequest(request, env, now = new Date(), options = {}) {
  const url = new URL(request.url);
  const method = request.method.toUpperCase();
  const isHead = method === "HEAD";

  if (method === "OPTIONS") {
    return new Response(null, { status: 204, headers: CORS_HEADERS });
  }

  try {
    if ((method === "GET" || isHead) && url.pathname === "/health") {
      await env.DB.prepare("SELECT 1").first();
      return jsonResponse({ ok: true, service: "sadou-telemetry", db: "ok" }, 200, {}, isHead);
    }

    if (method === "POST" && url.pathname === "/api/v1/events/publish") {
      const limited = await checkIngestRateLimit(request, env, "pub", now);
      if (limited) return limited;
      return await handlePublishEvent(request, env, now);
    }

    if (method === "POST" && url.pathname === "/api/v1/events/risk") {
      const limited = await checkIngestRateLimit(request, env, "risk", now);
      if (limited) return limited;
      return await handleRiskEvent(request, env, now);
    }

    if (method === "POST" && url.pathname === "/api/v1/events/crash") {
      const limited = await checkIngestRateLimit(request, env, "crash", now);
      if (limited) return limited;
      return await handleCrashEvent(request, env, now);
    }

    if ((method === "GET" || isHead) && (url.pathname === "/api/v1/status" || url.pathname === "/")) {
      const windowParam = url.searchParams.get("window") || "24h";
      const versionParam = url.searchParams.get("version") || "all";
      const clientParam = url.searchParams.get("client") || "";
      const { payload, cacheHit } = await getCachedStatusPayload(
        env,
        windowParam,
        versionParam,
        clientParam,
        now,
        options
      );
      const cacheHeader = cacheHit ? "HIT" : "MISS";

      if (url.pathname === "/api/v1/status") {
        return jsonResponse(
          payload,
          200,
          {
            "Cache-Control": "public, max-age=60, s-maxage=60",
            "X-Sadou-Cache": cacheHeader,
          },
          isHead
        );
      }

      return new Response(isHead ? null : renderStatusHtml(payload), {
        status: 200,
        headers: {
          "Content-Type": "text/html; charset=utf-8",
          "Cache-Control": "public, max-age=60, s-maxage=60",
          "X-Content-Type-Options": "nosniff",
          "X-Sadou-Cache": cacheHeader,
        },
      });
    }

    return jsonResponse({ error: "Not found" }, 404, {}, isHead);
  } catch (err) {
    console.error(
      JSON.stringify({
        event: "worker_error",
        path: url.pathname,
        method,
        message: err instanceof Error ? err.message : String(err),
      })
    );
    return jsonResponse({ error: "Internal server error" }, 500, {}, isHead);
  }
}

export default {
  async fetch(request, env, _ctx) {
    return handleRequest(request, env, new Date());
  },
  async scheduled(_controller, env, ctx) {
    ctx.waitUntil(
      purgeExpiredRows(env, new Date()).catch((err) => {
        console.error(
          JSON.stringify({
            event: "purge_error",
            message: err instanceof Error ? err.message : String(err),
          })
        );
      })
    );
  },
};
