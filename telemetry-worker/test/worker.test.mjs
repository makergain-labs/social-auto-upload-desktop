import test from "node:test";
import assert from "node:assert/strict";
import {
  PLATFORMS,
  handleRequest,
  redactSummary,
  classifyPlatformStatus,
  purgeExpiredRows,
} from "../src/worker.js";

/**
 * Minimal in-memory mock matching Cloudflare D1 prepared-statement semantics
 * for unit testing publish_hourly_stats and crash_groups aggregation.
 */
function createMockEnv(options = {}) {
  const publishRows = new Map();
  const crashRows = new Map();
  const riskRows = new Map();

  const db = {
    prepare(sql) {
      const normalized = sql.replace(/\s+/g, " ").trim();
      return {
        _params: [],
        bind(...params) {
          this._params = params;
          return this;
        },
        async first() {
          if (normalized === "SELECT 1") return { 1: 1 };
          return null;
        },
        async run() {
          if (normalized.startsWith("INSERT INTO publish_hourly_stats")) {
            const [
              hour_bucket,
              app_version,
              platform,
              content_type,
              os_arch,
              success_count,
              failed_count,
              unknown_count,
              err_user_input,
              err_auth_required,
              err_platform_risk,
              err_engine_bug,
              err_network,
              total_duration_ms,
            ] = this._params;
            const key = `${hour_bucket}|${app_version}|${platform}|${content_type}|${os_arch}`;
            const cur = publishRows.get(key) || {
              hour_bucket,
              app_version,
              platform,
              content_type,
              os_arch,
              total_count: 0,
              success_count: 0,
              failed_count: 0,
              unknown_count: 0,
              err_user_input: 0,
              err_auth_required: 0,
              err_platform_risk: 0,
              err_engine_bug: 0,
              err_network: 0,
              total_duration_ms: 0,
            };
            cur.total_count += 1;
            cur.success_count += success_count;
            cur.failed_count += failed_count;
            cur.unknown_count += unknown_count;
            cur.err_user_input += err_user_input;
            cur.err_auth_required += err_auth_required;
            cur.err_platform_risk += err_platform_risk;
            cur.err_engine_bug += err_engine_bug;
            cur.err_network += err_network;
            cur.total_duration_ms += total_duration_ms;
            publishRows.set(key, cur);
            return { meta: { changes: 1 } };
          }
          if (normalized.startsWith("INSERT INTO risk_signal_daily")) {
            if (options.withoutRiskTable) throw new Error("no such table: risk_signal_daily");
            const key = this._params.join("|");
            riskRows.set(key, (riskRows.get(key) || 0) + 1);
            return { meta: { changes: 1 } };
          }
          if (normalized.startsWith("INSERT INTO crash_groups")) {
            const [
              day_bucket,
              app_version,
              source,
              platform,
              error_code,
              fingerprint,
              summary,
              os_arch,
              last_seen_at,
            ] = this._params;
            const key = `${day_bucket}|${app_version}|${source}|${fingerprint}`;
            const cur = crashRows.get(key) || {
              day_bucket,
              app_version,
              source,
              platform,
              error_code,
              fingerprint,
              summary,
              os_arch,
              occurrences: 0,
              last_seen_at,
            };
            cur.occurrences += 1;
            cur.last_seen_at = last_seen_at;
            crashRows.set(key, cur);
            return { meta: { changes: 1 } };
          }
          if (normalized.startsWith("DELETE FROM publish_hourly_stats")) {
            const [cutoffHour] = this._params;
            let changes = 0;
            for (const [k, row] of publishRows.entries()) {
              if (row.hour_bucket < cutoffHour) {
                publishRows.delete(k);
                changes += 1;
              }
            }
            return { meta: { changes } };
          }
          if (normalized.startsWith("DELETE FROM crash_groups")) {
            const [cutoffDay] = this._params;
            let changes = 0;
            for (const [k, row] of crashRows.entries()) {
              if (row.day_bucket < cutoffDay) {
                crashRows.delete(k);
                changes += 1;
              }
            }
            return { meta: { changes } };
          }
          return { meta: { changes: 0 } };
        },
        async all() {
          if (normalized.includes("FROM publish_hourly_stats")) {
            const [cutoffHour] = this._params;
            const grouped = new Map();
            for (const row of publishRows.values()) {
              if (row.hour_bucket < cutoffHour) continue;
              const gKey = `${row.hour_bucket}|${row.app_version}|${row.platform}|${row.content_type}`;
              const acc = grouped.get(gKey) || {
                hour_bucket: row.hour_bucket,
                app_version: row.app_version,
                platform: row.platform,
                content_type: row.content_type,
                total_count: 0,
                success_count: 0,
                failed_count: 0,
                unknown_count: 0,
                err_user_input: 0,
                err_auth_required: 0,
                err_platform_risk: 0,
                err_engine_bug: 0,
                err_network: 0,
                total_duration_ms: 0,
              };
              acc.total_count += row.total_count;
              acc.success_count += row.success_count;
              acc.failed_count += row.failed_count;
              acc.unknown_count += row.unknown_count;
              acc.err_user_input += row.err_user_input;
              acc.err_auth_required += row.err_auth_required;
              acc.err_platform_risk += row.err_platform_risk;
              acc.err_engine_bug += row.err_engine_bug;
              acc.err_network += row.err_network;
              acc.total_duration_ms += row.total_duration_ms;
              grouped.set(gKey, acc);
            }
            return { results: Array.from(grouped.values()) };
          }
          if (normalized.includes("FROM crash_groups")) {
            const [cutoffDay] = this._params;
            const list = Array.from(crashRows.values())
              .filter((r) => r.day_bucket >= cutoffDay)
              .sort((a, b) => b.occurrences - a.occurrences || b.last_seen_at.localeCompare(a.last_seen_at))
              .slice(0, 20);
            return { results: list };
          }
          return { results: [] };
        },
      };
    },
  };

  return { env: { DB: db }, publishRows, crashRows, riskRows };
}

function postJson(path, body, headers = {}) {
  return new Request(`https://sadou-status.makergain.com${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
}

test("has canonical 23 platforms", () => {
  assert.equal(PLATFORMS.length, 23);
  assert.equal(PLATFORMS.filter((p) => p.region === "domestic").length, 16);
  assert.equal(PLATFORMS.filter((p) => p.region === "overseas").length, 7);
});

test("health endpoint returns 200 ok", async () => {
  const { env } = createMockEnv();
  const res = await handleRequest(new Request("https://sadou-status.makergain.com/health"), env);
  assert.equal(res.status, 200);
  const data = await res.json();
  assert.equal(data.ok, true);
  assert.equal(data.db, "ok");
});

test("publish event validation, dry_run rejection, and 4KB limit", async () => {
  const { env } = createMockEnv();

  const dryRes = await handleRequest(
    postJson("/api/v1/events/publish", {
      platform: "douyin",
      content_type: "video",
      outcome: "success",
      dry_run: true,
    }),
    env
  );
  assert.equal(dryRes.status, 400);

  const badPlat = await handleRequest(
    postJson("/api/v1/events/publish", {
      platform: "not_a_platform",
      content_type: "video",
      outcome: "success",
    }),
    env
  );
  assert.equal(badPlat.status, 400);

  const huge = await handleRequest(
    postJson("/api/v1/events/publish", {
      platform: "douyin",
      content_type: "video",
      outcome: "success",
      padding: "x".repeat(5000),
    }),
    env
  );
  assert.equal(huge.status, 413);
});

test("status classification excludes auth_required and user_input from outage false positives", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");

  // 5 successes + 10 auth_required on douyin => health_rate = 100%, raw success_rate = 33.3%
  for (let i = 0; i < 5; i++) {
    const r = await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.1.0",
        os_arch: "macos-arm64",
        platform: "douyin",
        content_type: "video",
        outcome: "success",
        duration_ms: 12000,
      }),
      env,
      now
    );
    assert.equal(r.status, 202);
  }
  for (let i = 0; i < 10; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.1.0",
        os_arch: "macos-arm64",
        platform: "douyin",
        content_type: "video",
        outcome: "failed",
        error_code: "auth_required",
        duration_ms: 3000,
      }),
      env,
      now
    );
  }

  // 2 successes + 4 engine_bug on bilibili => health_rate = 33.3% => outage
  for (let i = 0; i < 2; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.1.0",
        platform: "bilibili",
        content_type: "video",
        outcome: "success",
      }),
      env,
      now
    );
  }
  for (let i = 0; i < 4; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.1.0",
        platform: "bilibili",
        content_type: "video",
        outcome: "failed",
        error_code: "engine_bug",
      }),
      env,
      now
    );
  }

  // 4 successes on kuaishou (<5) => no_data
  for (let i = 0; i < 4; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.1.0",
        platform: "kuaishou",
        content_type: "video",
        outcome: "success",
      }),
      env,
      now
    );
  }

  const res = await handleRequest(
    new Request("https://sadou-status.makergain.com/api/v1/status?window=24h"),
    env,
    now
  );
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("access-control-allow-origin"), "*");
  const data = await res.json();

  assert.equal(data.platforms.douyin.status, "operational");
  assert.equal(data.platforms.douyin.health_rate, 1);
  assert.equal(data.platforms.douyin.effective_samples, 5);
  assert.equal(data.platforms.douyin.total_count, 15);
  assert.ok(data.platforms.douyin.success_rate < 0.35);

  assert.equal(data.platforms.bilibili.status, "outage");
  assert.equal(data.platforms.bilibili.top_error_code, "engine_bug");

  assert.equal(data.platforms.kuaishou.status, "no_data");
  assert.equal(data.platforms.xiaohongshu.status, "high_risk");
  assert.equal(data.versions.length, 3);
});

test("crash endpoint double-redacts secrets/paths and deduplicates by fingerprint", async () => {
  const { env, crashRows } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");

  const payload = {
    app_version: "0.1.0",
    os_arch: "macos-arm64",
    source: "runner",
    platform: "douyin",
    error_code: "engine_bug",
    summary: "Bearer abcdef12345 failed at /Users/alice/video.mp4 https://example.com/a?token=secret123 password=qwerty",
  };

  const r1 = await handleRequest(postJson("/api/v1/events/crash", payload), env, now);
  const r2 = await handleRequest(postJson("/api/v1/events/crash", payload), env, now);
  assert.equal(r1.status, 202);
  assert.equal(r2.status, 202);
  assert.equal(crashRows.size, 1);

  const row = Array.from(crashRows.values())[0];
  assert.equal(row.occurrences, 2);
  assert.ok(!row.summary.includes("abcdef12345"));
  assert.ok(!row.summary.includes("/Users/alice"));
  assert.ok(!row.summary.includes("secret123"));
  assert.ok(!row.summary.includes("qwerty"));
  assert.ok(row.summary.includes("<REDACTED>"));
  assert.ok(row.summary.includes("<USER_HOME>"));
});

test("redactSummary strips Windows paths and cookie values", () => {
  const s = redactSummary("C:\\Users\\Bob\\file.mp4 cookie=foo_bar; api_key=sk-999");
  assert.ok(!s.includes("Bob"));
  assert.ok(!s.includes("foo_bar"));
  assert.ok(!s.includes("sk-999"));
});

test("classifyPlatformStatus handles degraded boundary", () => {
  assert.equal(classifyPlatformStatus({ highRisk: false, effectiveSamples: 10, healthRate: 0.72 }), "degraded");
  assert.equal(classifyPlatformStatus({ highRisk: false, effectiveSamples: 10, healthRate: 0.85 }), "operational");
  assert.equal(classifyPlatformStatus({ highRisk: false, effectiveSamples: 10, healthRate: 0.59 }), "outage");
});

test("status HTML page includes all 23 platforms and privacy disclosure", async () => {
  const { env } = createMockEnv();
  const res = await handleRequest(
    new Request("https://sadou-status.makergain.com/"),
    env,
    new Date("2026-12-20T12:00:00Z"),
    { latestRelease: { version: "0.2.0", release_url: "https://example.com/r/0.2.0" } }
  );
  assert.equal(res.status, 200);
  assert.match(res.headers.get("content-type") || "", /text\/html/);
  const html = await res.text();
  assert.match(html, /<h1>\s*<svg class="brand-logo"[^>]*>[\s\S]*?<\/svg>\s*撒豆 · 平台气象台/);
  for (const file of ["favicon.svg", "favicon.png", "favicon.ico", "apple-touch-icon.png"]) {
    assert.ok(html.includes(`href="/${file}?v=3"`));
  }
  for (const p of PLATFORMS) {
    assert.ok(html.includes(p.display_name), `missing ${p.display_name}`);
  }
  assert.ok(html.includes("telemetry-worker"));
  assert.ok(html.includes("不记录 IP"));
  assert.ok(html.includes('id="ver-select"'));
  assert.ok(html.includes("v0.2.0"));
});

test("HEAD requests return 200 with empty body on /, /health, and /api/v1/status", async () => {
  const { env } = createMockEnv();
  for (const path of ["/", "/health", "/api/v1/status"]) {
    const res = await handleRequest(
      new Request(`https://sadou-status.makergain.com${path}`, { method: "HEAD" }),
      env,
      new Date("2026-12-20T12:00:00Z"),
      { latestRelease: null }
    );
    assert.equal(res.status, 200, `HEAD ${path} failed`);
    assert.equal(await res.text(), "");
  }
});

test("version filter separates old outage from fixed release and renders client banner", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");

  // v0.1.0 douyin: 1 ok + 5 engine_bug => outage
  await handleRequest(
    postJson("/api/v1/events/publish", {
      app_version: "0.1.0",
      platform: "douyin",
      content_type: "video",
      outcome: "success",
    }),
    env,
    now
  );
  for (let i = 0; i < 5; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.1.0",
        platform: "douyin",
        content_type: "video",
        outcome: "failed",
        error_code: "engine_bug",
      }),
      env,
      now
    );
  }
  // v0.2.0 douyin: 6 ok => operational
  for (let i = 0; i < 6; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.2.0",
        platform: "douyin",
        content_type: "video",
        outcome: "success",
      }),
      env,
      now
    );
  }

  const latest = { version: "0.2.0", release_url: "https://example.com/r/0.2.0" };

  const res02 = await handleRequest(
    new Request("https://sadou-status.makergain.com/api/v1/status?window=24h&version=0.2.0"),
    env,
    now,
    { latestRelease: latest }
  );
  const d02 = await res02.json();
  assert.equal(d02.selected_version, "0.2.0");
  assert.deepEqual(d02.available_versions, ["0.2.0", "0.1.0"]);
  assert.equal(d02.platforms.douyin.status, "operational");
  assert.deepEqual(d02.platforms.douyin.versions_seen, ["0.2.0"]);

  const res01 = await handleRequest(
    new Request("https://sadou-status.makergain.com/api/v1/status?window=24h&version=0.1.0"),
    env,
    now,
    { latestRelease: latest }
  );
  const d01 = await res01.json();
  assert.equal(d01.platforms.douyin.status, "outage");
  assert.deepEqual(d01.platforms.douyin.versions_seen, ["0.1.0"]);

  const htmlRes = await handleRequest(
    new Request("https://sadou-status.makergain.com/?window=24h&version=0.2.0&client=0.1.0"),
    env,
    now,
    { latestRelease: latest }
  );
  const html = await htmlRes.text();
  assert.ok(html.includes("你当前客户端版本"));
  assert.ok(html.includes("发现新版 v0.2.0"));
  assert.ok(html.includes("仅 v0.2.0"));
  assert.ok(html.includes("只看我的版本"));
  assert.ok(html.includes("只看最新版 v0.2.0"));
});

test("purgeExpiredRows removes records older than 90 days", async () => {
  const { env, publishRows, crashRows } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");
  const old = new Date("2026-08-01T12:00:00Z");

  await handleRequest(
    postJson("/api/v1/events/publish", {
      platform: "douyin",
      content_type: "video",
      outcome: "success",
    }),
    env,
    old
  );
  await handleRequest(
    postJson("/api/v1/events/publish", {
      platform: "douyin",
      content_type: "video",
      outcome: "success",
    }),
    env,
    now
  );
  await handleRequest(
    postJson("/api/v1/events/crash", {
      source: "daemon",
      summary: "old error",
    }),
    env,
    old
  );
  await handleRequest(
    postJson("/api/v1/events/crash", {
      source: "daemon",
      summary: "fresh error",
    }),
    env,
    now
  );

  const purged = await purgeExpiredRows(env, now);
  assert.equal(purged.deletedStats, 1);
  assert.equal(purged.deletedCrashes, 1);
  assert.equal(publishRows.size, 1);
  assert.equal(crashRows.size, 1);
});

test("INGEST_LIMITER blocks abusive POSTs with 429, Retry-After, zero D1 writes, and hashed key", async () => {
  const { env, publishRows, crashRows } = createMockEnv();
  const seenKeys = [];
  let allow = false;
  env.INGEST_LIMITER = {
    async limit({ key }) {
      seenKeys.push(key);
      return { success: allow };
    },
  };

  const blockedPub = await handleRequest(
    postJson(
      "/api/v1/events/publish",
      { platform: "douyin", content_type: "video", outcome: "success" },
      { "cf-connecting-ip": "203.0.113.42" }
    ),
    env
  );
  assert.equal(blockedPub.status, 429);
  assert.equal(blockedPub.headers.get("retry-after"), "60");
  assert.equal(publishRows.size, 0);

  const blockedCrash = await handleRequest(
    postJson(
      "/api/v1/events/crash",
      { source: "runner", summary: "boom" },
      { "cf-connecting-ip": "203.0.113.42" }
    ),
    env
  );
  assert.equal(blockedCrash.status, 429);
  assert.equal(blockedCrash.headers.get("retry-after"), "60");
  assert.equal(crashRows.size, 0);

  // Key must be hashed (never raw IP).
  assert.equal(seenKeys.length, 2);
  for (const k of seenKeys) {
    assert.match(k, /^[a-f0-9]{24}$/);
    assert.ok(!k.includes("203.0.113.42"));
  }

  allow = true;
  const okPub = await handleRequest(
    postJson(
      "/api/v1/events/publish",
      { platform: "douyin", content_type: "video", outcome: "success" },
      { "cf-connecting-ip": "203.0.113.42" }
    ),
    env
  );
  assert.equal(okPub.status, 202);
  assert.equal(publishRows.size, 1);
});

test("status API and HTML responses include X-Sadou-Cache header", async () => {
  const { env } = createMockEnv();
  const r1 = await handleRequest(
    new Request("https://sadou-status.makergain.com/api/v1/status?window=24h"),
    env,
    new Date("2026-12-20T12:00:00Z"),
    { latestRelease: null }
  );
  assert.equal(r1.status, 200);
  assert.equal(r1.headers.get("x-sadou-cache"), "MISS");

  const r2 = await handleRequest(
    new Request("https://sadou-status.makergain.com/"),
    env,
    new Date("2026-12-20T12:00:00Z"),
    { latestRelease: null }
  );
  assert.equal(r2.status, 200);
  assert.equal(r2.headers.get("x-sadou-cache"), "MISS");
});

test("24h returns 24 hourly buckets, 14d returns 14 daily buckets, and 30d clamps to 14d", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");

  await handleRequest(
    postJson("/api/v1/events/publish", {
      app_version: "0.2.0",
      platform: "douyin",
      content_type: "video",
      outcome: "success",
    }),
    env,
    now
  );

  const r24 = await handleRequest(
    new Request("https://sadou-status.makergain.com/api/v1/status?window=24h"),
    env,
    now,
    { latestRelease: null }
  );
  const d24 = await r24.json();
  assert.equal(d24.window, "24h");
  assert.equal(d24.granularity, "hour");
  assert.equal(d24.retention_days, 14);
  assert.equal(d24.platforms.douyin.timeline.length, 24);
  assert.equal(d24.platforms.douyin.timeline[23].effective_samples, 1);

  const r14 = await handleRequest(
    new Request("https://sadou-status.makergain.com/api/v1/status?window=14d"),
    env,
    now,
    { latestRelease: null }
  );
  const d14 = await r14.json();
  assert.equal(d14.window, "14d");
  assert.equal(d14.granularity, "day");
  assert.equal(d14.platforms.douyin.timeline.length, 14);

  const r30 = await handleRequest(
    new Request("https://sadou-status.makergain.com/api/v1/status?window=30d"),
    env,
    now,
    { latestRelease: null }
  );
  const d30 = await r30.json();
  assert.equal(d30.window, "14d");
  assert.equal(d30.granularity, "day");
  assert.equal(d30.platforms.douyin.timeline.length, 14);
});

test("detects regressed and recovered platforms and renders weather alert", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");
  const prevDay = new Date("2026-12-17T12:00:00Z");

  // tencent: 6 successes 3 days ago -> 1 success + 5 engine_bug in last 24h => regressed
  for (let i = 0; i < 6; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.2.0",
        platform: "tencent",
        content_type: "video",
        outcome: "success",
      }),
      env,
      prevDay
    );
  }
  await handleRequest(
    postJson("/api/v1/events/publish", {
      app_version: "0.2.0",
      platform: "tencent",
      content_type: "video",
      outcome: "success",
    }),
    env,
    now
  );
  for (let i = 0; i < 5; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.2.0",
        platform: "tencent",
        content_type: "video",
        outcome: "failed",
        error_code: "engine_bug",
      }),
      env,
      now
    );
  }

  // weibo: 1 success + 5 failures 3 days ago -> 6 successes in last 24h => recovered
  await handleRequest(
    postJson("/api/v1/events/publish", {
      app_version: "0.2.0",
      platform: "weibo",
      content_type: "video",
      outcome: "success",
    }),
    env,
    prevDay
  );
  for (let i = 0; i < 5; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.2.0",
        platform: "weibo",
        content_type: "video",
        outcome: "failed",
        error_code: "platform_risk",
      }),
      env,
      prevDay
    );
  }
  for (let i = 0; i < 6; i++) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        app_version: "0.2.0",
        platform: "weibo",
        content_type: "video",
        outcome: "success",
      }),
      env,
      now
    );
  }

  const res = await handleRequest(
    new Request("https://sadou-status.makergain.com/api/v1/status?window=24h"),
    env,
    now,
    { latestRelease: null }
  );
  const data = await res.json();
  assert.equal(data.platforms.tencent.trend, "regressed");
  assert.ok(data.platforms.tencent.delta_rate < -0.5);
  assert.equal(data.platforms.weibo.trend, "recovered");
  assert.equal(data.summary.regressed, 1);
  assert.equal(data.summary.recovered, 1);

  const htmlRes = await handleRequest(
    new Request("https://sadou-status.makergain.com/"),
    env,
    now,
    { latestRelease: null }
  );
  const html = await htmlRes.text();
  assert.ok(html.includes("变天预警"));
  assert.ok(html.includes("刚刚变天"));
  assert.ok(html.includes("雨过天晴"));
});

test("purgeExpiredRows enforces 14-day retention boundary", async () => {
  const { env, publishRows, crashRows } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");
  const expired = new Date("2026-12-05T11:00:00Z"); // 15 days ago
  const retained = new Date("2026-12-07T12:00:00Z"); // 13 days ago

  for (const dt of [expired, retained]) {
    await handleRequest(
      postJson("/api/v1/events/publish", {
        platform: "douyin",
        content_type: "video",
        outcome: "success",
      }),
      env,
      dt
    );
    await handleRequest(
      postJson("/api/v1/events/crash", {
        source: "daemon",
        summary: `err-${dt.toISOString()}`,
      }),
      env,
      dt
    );
  }

  const purged = await purgeExpiredRows(env, now);
  assert.equal(purged.deletedStats, 1);
  assert.equal(purged.deletedCrashes, 1);
  assert.equal(publishRows.size, 1);
  assert.equal(crashRows.size, 1);
});

async function seedEvents(env, dt, platform, count, outcome = "success", errorCode = undefined, version = "0.2.0") {
  for (let i = 0; i < count; i++) {
    const body = {
      app_version: version,
      platform,
      content_type: "video",
      outcome,
    };
    if (errorCode) body.error_code = errorCode;
    await handleRequest(postJson("/api/v1/events/publish", body), env, dt);
  }
}

test("empty data and static high_risk under 5 samples render quiet hero without headline rate", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");

  // 0 samples everywhere => quiet hero
  const emptyHtml = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/"), env, now, { latestRelease: null })
  ).text();
  assert.ok(emptyHtml.includes("hero-quiet"));
  assert.ok(emptyHtml.includes("小豆打盹中，等待更多样本"));
  assert.ok(emptyHtml.includes('aria-current="page">近 24 小时'));

  // xiaohongshu with 2 effective samples (<5) => static high_risk, quiet hero, no 50% headline rate
  await seedEvents(env, now, "xiaohongshu", 1, "success");
  await seedEvents(env, now, "xiaohongshu", 1, "failed", "platform_risk");

  const apiRes = await handleRequest(
    new Request("https://sadou-status.makergain.com/api/v1/status?window=24h"),
    env,
    now,
    { latestRelease: null }
  );
  const api = await apiRes.json();
  assert.equal(api.platforms.xiaohongshu.status, "high_risk");
  assert.equal(api.platforms.xiaohongshu.effective_samples, 2);

  const html = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/"), env, now, { latestRelease: null })
  ).text();
  assert.ok(html.includes('class="hero hero-quiet"'));
  assert.ok(!html.includes('class="hero hero-storm"'));
  assert.ok(!html.includes('class="hero hero-rain"'));

  const xhsIdx = html.indexOf('data-platform="xiaohongshu"');
  assert.ok(xhsIdx >= 0);
  const xhsSlice = html.slice(xhsIdx, html.indexOf("</article>", xhsIdx));
  assert.ok(xhsSlice.includes("样本不足"));
  assert.ok(xhsSlice.includes('<div class="rate-num">—</div>'));
  assert.ok(!xhsSlice.includes('<div class="rate-num">50%</div>'));
});

test("degraded-only platform renders rain scene without storm alarm", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");

  await seedEvents(env, now, "douyin", 7, "success");
  await seedEvents(env, now, "douyin", 3, "failed", "engine_bug");

  const api = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/api/v1/status?window=24h"), env, now, {
      latestRelease: null,
    })
  ).json();
  assert.equal(api.platforms.douyin.status, "degraded");
  assert.equal(api.platforms.douyin.trend, "persistent");

  const html = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/"), env, now, { latestRelease: null })
  ).text();
  assert.ok(html.includes('class="hero hero-rain"'));
  assert.ok(!html.includes('class="hero hero-storm"'));
  assert.ok(html.includes("有 1 个平台飘了点阵雨"));
  assert.ok(html.includes("局部阵雨"));
  assert.ok(html.includes("70%"));
});

test("intra-24h 6h cliff uses consistent comparison delta even with non-empty prior-day baseline and 1-decimal precision", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");
  const prevDay = new Date("2026-12-17T12:00:00Z");
  const earlier18h = new Date("2026-12-20T00:00:00Z"); // 12h ago (inside earlier 18h)
  const latest6h = new Date("2026-12-20T10:00:00Z");   // 2h ago (inside recent 6h)

  // douyin: prior days healthy (6/6), earlier 18h healthy (20/20), latest 6h drops (1/4 = 25%), full 24h stays operational (21/24 = 87.5%)
  await seedEvents(env, prevDay, "douyin", 6, "success");
  await seedEvents(env, earlier18h, "douyin", 20, "success");
  await seedEvents(env, latest6h, "douyin", 1, "success");
  await seedEvents(env, latest6h, "douyin", 3, "failed", "engine_bug");

  // bilibili: prior days 100% (6/6), last 24h 11/15 = 73.33% => "100% → 73.3%" and "-26.7 个百分点"
  await seedEvents(env, prevDay, "bilibili", 6, "success");
  await seedEvents(env, now, "bilibili", 11, "success");
  await seedEvents(env, now, "bilibili", 4, "failed", "engine_bug");

  const api = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/api/v1/status?window=24h"), env, now, {
      latestRelease: null,
    })
  ).json();

  assert.equal(api.platforms.douyin.status, "operational");
  assert.equal(api.platforms.douyin.trend, "regressed");
  assert.equal(api.platforms.douyin.baseline_kind, "hours");
  assert.equal(api.platforms.douyin.baseline_rate, 1);
  assert.equal(api.platforms.douyin.comparison_rate, 0.25);
  assert.equal(api.platforms.douyin.delta_rate, -0.75);

  assert.equal(api.platforms.bilibili.trend, "regressed");
  assert.equal(api.platforms.bilibili.baseline_rate, 1);
  assert.equal(api.platforms.bilibili.comparison_rate, 0.7333);
  assert.equal(api.platforms.bilibili.delta_rate, -0.2667);

  const html = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/"), env, now, { latestRelease: null })
  ).text();
  assert.ok(html.includes("有 2 个平台变天了"));
  assert.ok(html.includes("此前 18 小时 → 近 6 小时"));
  assert.ok(html.includes("100% → 25%"));
  assert.ok(html.includes("-75 个百分点"));
  assert.ok(html.includes("100% → 73.3%"));
  assert.ok(html.includes("-26.7 个百分点"));
});

test("14d overall operational but recent drop appears only once under attention group", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");
  const prevDay = new Date("2026-12-17T12:00:00Z");

  // tencent: 30/30 3 days ago + 1/6 in last 24h => 14d status stays operational (31/36 = 86.1%), trend = regressed
  await seedEvents(env, prevDay, "tencent", 30, "success");
  await seedEvents(env, now, "tencent", 1, "success");
  await seedEvents(env, now, "tencent", 5, "failed", "engine_bug");

  const api = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/api/v1/status?window=14d"), env, now, {
      latestRelease: null,
    })
  ).json();
  assert.equal(api.platforms.tencent.status, "operational");
  assert.equal(api.platforms.tencent.trend, "regressed");
  assert.equal(api.platforms.tencent.comparison_rate, 0.1667);
  assert.equal(api.platforms.tencent.delta_rate, -0.8333);

  const html = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/?window=14d"), env, now, {
      latestRelease: null,
    })
  ).text();
  const occurrences = html.split('data-platform="tencent"').length - 1;
  assert.equal(occurrences, 1);
  assert.ok(html.includes('aria-current="page">近 14 天'));
  assert.ok(html.includes("100% → 16.7%"));
  assert.ok(html.includes("-83.3 个百分点"));
});

test("recovered-only platform renders recovery hero without alert box", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");
  const prevDay = new Date("2026-12-17T12:00:00Z");

  await seedEvents(env, prevDay, "weibo", 1, "success");
  await seedEvents(env, prevDay, "weibo", 5, "failed", "platform_risk");
  await seedEvents(env, now, "weibo", 6, "success");

  const api = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/api/v1/status?window=24h"), env, now, {
      latestRelease: null,
    })
  ).json();
  assert.equal(api.platforms.weibo.status, "operational");
  assert.equal(api.platforms.weibo.trend, "recovered");
  assert.ok(api.platforms.weibo.delta_rate > 0.8);

  const html = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/"), env, now, { latestRelease: null })
  ).text();
  assert.ok(html.includes("hero-recovery"));
  assert.ok(html.includes("有 1 个平台雨过天晴啦"));
  assert.ok(!html.includes("变天预警"));
});

test("7d window returns 7 daily buckets and sets aria-current on 7d nav link", async () => {
  const { env } = createMockEnv();
  const now = new Date("2026-12-20T12:00:00Z");

  await seedEvents(env, now, "douyin", 6, "success");

  const api = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/api/v1/status?window=7d"), env, now, {
      latestRelease: null,
    })
  ).json();
  assert.equal(api.window, "7d");
  assert.equal(api.granularity, "day");
  assert.equal(api.platforms.douyin.timeline.length, 7);

  const html = await (
    await handleRequest(new Request("https://sadou-status.makergain.com/?window=7d"), env, now, {
      latestRelease: null,
    })
  ).text();
  assert.ok(html.includes(">近 24 小时</a>"));
  assert.ok(html.includes('aria-current="page">近 7 天</a>'));
  assert.ok(html.includes(">近 14 天</a>"));
  assert.ok(html.includes("近 7 天健康率"));
});

test("publish mode and risk signals only accept the fixed list and stay out of older clients' way", async () => {
  const { env, publishRows, riskRows } = createMockEnv();
  const now = new Date("2026-12-29T12:00:00Z");
  const base = { platform: "douyin", content_type: "video", outcome: "success", app_version: "0.1.0" };
  const post = (path, body, target = env) => handleRequest(postJson(path, body), target, now);

  // 旧版本不带新字段：照常统计，不写风控表
  assert.equal((await post("/api/v1/events/publish", base)).status, 202);
  assert.equal(riskRows.size, 0);

  assert.equal((await post("/api/v1/events/publish", { ...base, publish_mode: "manual", risk_signal: null })).status, 202);
  assert.equal((await post("/api/v1/events/publish", { ...base, publish_mode: "auto", risk_signal: "sms_code" })).status, 202);
  assert.deepEqual([...riskRows.keys()], [
    "2026-12-29|0.1.0|douyin|video|manual|none",
    "2026-12-29|0.1.0|douyin|video|auto|sms_code",
  ]);

  assert.equal((await post("/api/v1/events/publish", { ...base, risk_signal: "我的账号被封了" })).status, 400);
  assert.equal((await post("/api/v1/events/publish", { ...base, publish_mode: "robot" })).status, 400);

  const risk = { platform: "douyin", content_type: "video", publish_mode: "manual", risk_signal: "no_views", app_version: "0.1.0" };
  const before = [...publishRows.values()][0].total_count;
  assert.equal((await post("/api/v1/events/risk", risk)).status, 202);
  assert.equal([...publishRows.values()][0].total_count, before);
  assert.equal((await post("/api/v1/events/risk", { ...risk, risk_signal: "free text" })).status, 400);
  assert.equal((await post("/api/v1/events/risk", { ...risk, publish_mode: undefined })).status, 400);
});

test("publish events still count when the risk table has not been created yet", async () => {
  const { env, publishRows } = createMockEnv({ withoutRiskTable: true });
  const res = await handleRequest(
    postJson("/api/v1/events/publish", {
      platform: "douyin",
      content_type: "video",
      outcome: "failed",
      error_code: "platform_risk",
      publish_mode: "auto",
      risk_signal: "rate_limited",
    }),
    env,
    new Date("2026-12-29T12:00:00Z")
  );
  assert.equal(res.status, 202);
  assert.equal(publishRows.size, 1);
});
