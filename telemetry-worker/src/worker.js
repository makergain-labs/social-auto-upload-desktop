/**
 * Sadou Transparent Telemetry & 21-Platform Live Status Worker
 * Source: https://github.com/makergain-labs/social-auto-upload-desktop/tree/main/telemetry-worker
 * License: MIT
 *
 * Privacy guarantees:
 * - CF-Connecting-IP is ONLY hashed transiently in memory with a daily salt for edge rate limiting
 *   (never logged, never returned, never persisted to D1). Zero cookies or user/machine IDs.
 * - Strict payload size cap (4096 bytes) read via streaming byte reader.
 * - 60s edge cache (caches.default) for status queries to protect D1 read quota.
 * - Only stores aggregated hourly counters (publish_hourly_stats) and deduplicated, double-redacted
 *   crash summaries (crash_groups). Automatically purges rows older than 90 days.
 */

export const MAX_BODY_BYTES = 4096;
export const GITHUB_REPO_URL = "https://github.com/makergain-labs/social-auto-upload-desktop";
export const WORKER_SOURCE_URL = `${GITHUB_REPO_URL}/tree/main/telemetry-worker`;
export const GITHUB_LATEST_RELEASE_API =
  "https://api.github.com/repos/makergain-labs/social-auto-upload-desktop/releases/latest";
const RELEASE_CACHE_KEY = "https://sadou-status.makergain.com/__cache/latest-release";
const STATUS_CACHE_PREFIX = "https://sadou-status.makergain.com/__cache/status-v2";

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
];

export const PLATFORM_MAP = new Map(PLATFORMS.map((p) => [p.key, p]));
export const VALID_CONTENT_TYPES = new Set(["video", "image_note", "article"]);
export const VALID_OUTCOMES = new Set(["success", "failed", "unknown"]);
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
  "30d": 24 * 30,
};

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
  const windowKey = Object.hasOwn(WINDOW_HOURS, windowParam) ? windowParam : "24h";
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
  if (healthRate >= 0.85) return "operational";
  if (healthRate >= 0.6) return "degraded";
  return "outage";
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

export async function buildStatusPayload(env, windowParam = "24h", now = new Date(), options = {}) {
  const windowKey = Object.hasOwn(WINDOW_HOURS, windowParam) ? windowParam : "24h";
  const hours = WINDOW_HOURS[windowKey];
  const cutoffDate = new Date(now.getTime() - hours * 3600 * 1000);
  const cutoffHour = hourBucketUtc(cutoffDate);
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
      `SELECT app_version, platform, content_type,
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
       GROUP BY app_version, platform, content_type`
    )
      .bind(cutoffHour)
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
    if (r.app_version && r.app_version !== "unknown") {
      availableSet.add(sanitizeVersion(r.app_version));
    }
  }
  if (selectedVersion !== "all") {
    availableSet.add(selectedVersion);
  }
  const availableVersions = Array.from(availableSet).sort(compareVersionsDesc);

  const platformBuckets = {};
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
  }

  const versionMap = new Map();

  for (const r of rows) {
    const platKey = r.platform;
    if (!platformBuckets[platKey]) continue;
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

    // Always accumulate full cross-version matrix.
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

    // Filter top platform cards & KPI summary by selectedVersion.
    if (selectedVersion !== "all" && rowVersion !== selectedVersion) continue;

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

  const platforms = {};
  const summary = {
    operational: 0,
    degraded: 0,
    outage: 0,
    no_data: 0,
    high_risk: 0,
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

    summary[status] += 1;
    summary.total_samples += b.total_count;
    summary.effective_samples += effectiveSamples;
    summary.total_success += b.success_count;

    platforms[p.key] = {
      platform: b.platform,
      display_name: b.display_name,
      region: b.region,
      high_risk: b.high_risk,
      status,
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

  return {
    schema_version: 1,
    service: "sadou-telemetry",
    window: windowKey,
    selected_version: selectedVersion,
    available_versions: availableVersions,
    latest_release: latestRelease,
    client_version: clientVersion,
    since: cutoffHour,
    generated_at: now.toISOString(),
    privacy: {
      ip_logged: false,
      cookies_collected: false,
      user_ids_collected: false,
      content_collected: false,
      retention_days: 90,
      source_url: WORKER_SOURCE_URL,
    },
    summary,
    platforms,
    versions,
    recent_crashes: recentCrashes,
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

function buildPageHref({ windowKey, version, client }) {
  const qs = new URLSearchParams();
  qs.set("window", windowKey);
  if (version && version !== "all") qs.set("version", version);
  if (client) qs.set("client", client);
  return `/?${qs.toString()}`;
}

const STATUS_META = {
  operational: { label: "正常", cls: "st-ok" },
  degraded: { label: "波动", cls: "st-warn" },
  outage: { label: "异常", cls: "st-err" },
  high_risk: { label: "高风控", cls: "st-risk" },
  no_data: { label: "暂无样本", cls: "st-none" },
};

const ERROR_LABELS = {
  user_input: "参数/素材",
  auth_required: "登录过期",
  platform_risk: "平台风控",
  engine_bug: "适配器异常",
  network: "网络超时",
};

function renderPlatformCard(entry, selectedVersion) {
  const meta = STATUS_META[entry.status] || STATUS_META.no_data;
  const pct = entry.health_rate !== null ? Math.round(entry.health_rate * 100) : null;
  const barWidth = pct !== null ? Math.max(4, Math.min(100, pct)) : 0;
  const errLabel = entry.top_error_code ? ERROR_LABELS[entry.top_error_code] || entry.top_error_code : "";
  const seen = Array.isArray(entry.versions_seen) ? entry.versions_seen : [];
  let versionNote = "等待社区上报";
  if (selectedVersion !== "all") {
    versionNote = entry.total_count > 0 ? `仅 v${escapeHtml(selectedVersion)}` : `v${escapeHtml(selectedVersion)} 暂无样本`;
  } else if (seen.length === 1) {
    versionNote = `基于 v${escapeHtml(seen[0])}`;
  } else if (seen.length > 1) {
    versionNote = `基于 v${escapeHtml(seen[0])} 等 ${seen.length} 个版本`;
  } else if (entry.avg_duration_ms !== null) {
    versionNote = `均耗 ${(entry.avg_duration_ms / 1000).toFixed(1)}s`;
  }
  return `<article class="card">
    <div class="card-top">
      <div>
        <div class="plat-name">${escapeHtml(entry.display_name)}</div>
        <div class="plat-key">${escapeHtml(entry.platform)}</div>
      </div>
      <span class="badge ${meta.cls}">${meta.label}</span>
    </div>
    <div class="metric-row">
      <span class="rate">${pct !== null ? `${pct}%` : "—"}</span>
      <span class="samples">有效样本 ${entry.effective_samples} / 总计 ${entry.total_count}</span>
    </div>
    <div class="bar-track"><div class="bar-fill ${meta.cls}" style="width:${barWidth}%"></div></div>
    <div class="card-foot">
      <span>${versionNote}</span>
      <span>${errLabel ? `主要错误：${escapeHtml(errLabel)}` : entry.avg_duration_ms !== null ? `均耗 ${(entry.avg_duration_ms / 1000).toFixed(1)}s` : "无显著错误"}</span>
    </div>
  </article>`;
}

export function renderStatusHtml(payload) {
  const w = payload.window;
  const selVer = payload.selected_version || "all";
  const availVers = Array.isArray(payload.available_versions) ? payload.available_versions : [];
  const latest = payload.latest_release || null;
  const clientVer = payload.client_version || null;
  const hasNewer = latest && clientVer && isNewerVersion(latest.version, clientVer);

  const domestic = PLATFORMS.filter((p) => p.region === "domestic").map((p) => payload.platforms[p.key]);
  const overseas = PLATFORMS.filter((p) => p.region === "overseas").map((p) => payload.platforms[p.key]);
  const s = payload.summary;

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

  const latestBanner = latest
    ? `当前最新正式版：<a href="${escapeHtml(latest.release_url)}" target="_blank" rel="noreferrer" class="ver-link">v${escapeHtml(latest.version)}</a> · `
    : "";
  const scopeLabel = selVer === "all" ? "全部版本汇总" : `仅 v${escapeHtml(selVer)}`;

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
  <title>撒豆自动投稿 · 21 平台实时状态页</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg: #f7f8fa;
      --card: #ffffff;
      --text: #111827;
      --muted: #6b7280;
      --border: #e5e7eb;
      --track: #edf0f3;
      --ok: #059669;
      --ok-bg: rgba(5, 150, 105, 0.12);
      --warn: #d97706;
      --warn-bg: rgba(217, 119, 6, 0.14);
      --err: #e11d48;
      --err-bg: rgba(225, 29, 72, 0.12);
      --risk: #b45309;
      --risk-bg: rgba(245, 158, 11, 0.14);
      --none: #64748b;
      --none-bg: rgba(100, 116, 139, 0.12);
      --accent: #111827;
      --accent-text: #ffffff;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #0b0e14;
        --card: #121721;
        --text: #f3f4f6;
        --muted: #9ca3af;
        --border: #242b38;
        --track: #1f2633;
        --ok: #34d399;
        --ok-bg: rgba(52, 211, 153, 0.14);
        --warn: #fbbf24;
        --warn-bg: rgba(251, 191, 36, 0.14);
        --err: #fb7185;
        --err-bg: rgba(251, 113, 133, 0.16);
        --risk: #fbbf24;
        --risk-bg: rgba(251, 191, 36, 0.14);
        --none: #94a3b8;
        --none-bg: rgba(148, 163, 184, 0.14);
        --accent: #f3f4f6;
        --accent-text: #111827;
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .wrap { max-width: 1120px; margin: 0 auto; padding: 32px 20px 64px; }
    header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 16px; margin-bottom: 18px; }
    h1 { margin: 0; font-size: 24px; letter-spacing: -0.02em; }
    .sub { margin: 6px 0 0; font-size: 13px; color: var(--muted); }
    .controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .ver-form { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); }
    .ver-select {
      height: 34px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--card);
      color: var(--text);
      padding: 0 10px;
      font-size: 12px;
      font-weight: 500;
    }
    .ver-link { color: var(--text); text-decoration: none; font-weight: 600; }
    .ver-link:hover { text-decoration: underline; }
    .wins { display: inline-flex; border: 1px solid var(--border); background: var(--card); border-radius: 10px; padding: 3px; gap: 2px; }
    .wins a { text-decoration: none; font-size: 12px; font-weight: 500; padding: 5px 12px; border-radius: 7px; color: var(--muted); }
    .wins a.active { background: var(--accent); color: var(--accent-text); }
    .client-bar {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 18px;
      padding: 10px 14px;
      border-radius: 12px;
      border: 1px solid var(--border);
      background: var(--card);
      font-size: 12px;
    }
    .client-info { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .client-links { display: flex; flex-wrap: wrap; gap: 6px; }
    .client-links a {
      text-decoration: none;
      color: var(--muted);
      border: 1px solid var(--border);
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 500;
    }
    .client-links a.active { background: var(--accent); color: var(--accent-text); border-color: var(--accent); }
    .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 28px; }
    .kpi { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }
    .kpi-label { font-size: 12px; color: var(--muted); }
    .kpi-val { font-size: 22px; font-weight: 700; margin-top: 4px; font-variant-numeric: tabular-nums; }
    h2 { font-size: 16px; margin: 28px 0 12px; display: flex; align-items: center; gap: 8px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 12px; }
    .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 15px; display: flex; flex-direction: column; gap: 10px; }
    .card-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
    .plat-name { font-size: 14px; font-weight: 600; }
    .plat-key { font-size: 11px; color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
    .badge { font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; white-space: nowrap; }
    .st-ok { color: var(--ok); background: var(--ok-bg); }
    .st-warn { color: var(--warn); background: var(--warn-bg); }
    .st-err { color: var(--err); background: var(--err-bg); }
    .st-risk { color: var(--risk); background: var(--risk-bg); }
    .st-none { color: var(--none); background: var(--none-bg); }
    .metric-row { display: flex; justify-content: space-between; align-items: baseline; }
    .rate { font-size: 20px; font-weight: 700; font-variant-numeric: tabular-nums; }
    .samples { font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; }
    .bar-track { height: 6px; border-radius: 999px; background: var(--track); overflow: hidden; }
    .bar-fill { height: 100%; border-radius: 999px; }
    .bar-fill.st-ok { background: var(--ok); }
    .bar-fill.st-warn { background: var(--warn); }
    .bar-fill.st-err { background: var(--err); }
    .bar-fill.st-risk { background: var(--risk); }
    .bar-fill.st-none { background: var(--none); }
    .card-foot { display: flex; justify-content: space-between; gap: 8px; font-size: 11px; color: var(--muted); }
    .table-wrap { overflow-x: auto; background: var(--card); border: 1px solid var(--border); border-radius: 12px; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { padding: 10px 12px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }
    th { font-weight: 600; color: var(--muted); background: var(--track); white-space: nowrap; }
    tr:last-child td { border-bottom: none; }
    .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; }
    .muted { color: var(--muted); }
    .empty { text-align: center; color: var(--muted); padding: 24px; }
    .privacy { margin-top: 32px; padding: 16px 18px; border-radius: 12px; border: 1px solid var(--border); background: var(--card); font-size: 12px; color: var(--muted); }
    .privacy strong { color: var(--text); }
    .privacy a { color: var(--text); }
    footer { margin-top: 20px; font-size: 11px; color: var(--muted); display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; }
    footer a { color: var(--muted); }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>撒豆自动投稿 · 21 平台实时状态页</h1>
        <p class="sub">${latestBanner}统计口径：<strong>${scopeLabel}</strong> · 健康率已剔除「登录过期 / 参数错误」· 更新于 ${escapeHtml(payload.generated_at)}</p>
      </div>
      <div class="controls">
        <form class="ver-form" method="GET" action="/">
          <input type="hidden" name="window" value="${escapeHtml(w)}" />
          ${clientVer ? `<input type="hidden" name="client" value="${escapeHtml(clientVer)}" />` : ""}
          <label for="ver-select">版本</label>
          <select id="ver-select" name="version" class="ver-select" onchange="this.form.submit()">
            ${versionOptions}
          </select>
        </form>
        <nav class="wins" aria-label="统计时间窗口">
          <a href="${escapeHtml(buildPageHref({ windowKey: "24h", version: selVer, client: clientVer }))}" class="${w === "24h" ? "active" : ""}">近 24 小时</a>
          <a href="${escapeHtml(buildPageHref({ windowKey: "7d", version: selVer, client: clientVer }))}" class="${w === "7d" ? "active" : ""}">近 7 天</a>
          <a href="${escapeHtml(buildPageHref({ windowKey: "30d", version: selVer, client: clientVer }))}" class="${w === "30d" ? "active" : ""}">近 30 天</a>
        </nav>
      </div>
    </header>

    ${clientBanner}

    <section class="kpis">
      <div class="kpi"><div class="kpi-label">正常平台</div><div class="kpi-val" style="color:var(--ok)">${s.operational}</div></div>
      <div class="kpi"><div class="kpi-label">波动平台</div><div class="kpi-val" style="color:var(--warn)">${s.degraded}</div></div>
      <div class="kpi"><div class="kpi-label">异常平台</div><div class="kpi-val" style="color:var(--err)">${s.outage}</div></div>
      <div class="kpi"><div class="kpi-label">暂无足量样本</div><div class="kpi-val">${s.no_data + s.high_risk}</div></div>
      <div class="kpi"><div class="kpi-label">窗口总样本</div><div class="kpi-val">${s.total_samples}</div></div>
      <div class="kpi"><div class="kpi-label">近 7 天脱敏异常</div><div class="kpi-val">${s.total_crashes_7d}</div></div>
    </section>

    <h2>国内平台（14）</h2>
    <section class="grid">${domestic.map((p) => renderPlatformCard(p, selVer)).join("")}</section>

    <h2>海外平台（7）</h2>
    <section class="grid">${overseas.map((p) => renderPlatformCard(p, selVer)).join("")}</section>

    <h2>版本 × 平台成功率明细（全部版本）</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>版本</th><th>平台</th><th class="num">总上报</th><th class="num">有效样本</th><th class="num">适配器健康率</th><th class="num">原始成功率</th></tr>
        </thead>
        <tbody>${versionRows}</tbody>
      </table>
    </div>

    <h2>近 7 天脱敏异常摘要（Top 20${selVer === "all" ? "" : ` · 仅 v${escapeHtml(selVer)}`}）</h2>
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
      不记录 IP、不含 Cookie / Token / 设备 ID / 稿件标题或正文，所有统计仅按小时聚合计数，数据保留 90 天后自动清理。
      桌面端默认<strong>关闭</strong>匿名上报，仅在「设置 → 平台实时状态与透明匿名共建」中由用户自愿开启后才会发送。
    </section>

    <footer>
      <span>JSON 接口：<a href="/api/v1/status?${escapeHtml(apiQs.toString())}">/api/v1/status?${escapeHtml(apiQs.toString())}</a></span>
      <span><a href="${GITHUB_REPO_URL}" target="_blank" rel="noreferrer">GitHub 仓库</a> · Built by MakerGain Labs</span>
    </footer>
  </div>
</body>
</html>`;
}

export async function purgeExpiredRows(env, now = new Date()) {
  const cutoffDate = new Date(now.getTime() - 90 * 24 * 3600 * 1000);
  const cutoffHour = hourBucketUtc(cutoffDate);
  const cutoffDay = dayBucketUtc(cutoffDate);
  const [res1, res2] = await Promise.all([
    env.DB.prepare("DELETE FROM publish_hourly_stats WHERE hour_bucket < ?").bind(cutoffHour).run(),
    env.DB.prepare("DELETE FROM crash_groups WHERE day_bucket < ?").bind(cutoffDay).run(),
  ]);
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
