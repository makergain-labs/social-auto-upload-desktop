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
function createMockEnv() {
  const publishRows = new Map();
  const crashRows = new Map();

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
              const gKey = `${row.app_version}|${row.platform}|${row.content_type}`;
              const acc = grouped.get(gKey) || {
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

  return { env: { DB: db }, publishRows, crashRows };
}

function postJson(path, body, headers = {}) {
  return new Request(`https://sadou-status.makergain.com${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
}

test("has canonical 21 platforms", () => {
  assert.equal(PLATFORMS.length, 21);
  assert.equal(PLATFORMS.filter((p) => p.region === "domestic").length, 14);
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

test("status HTML page includes all 21 platforms and privacy disclosure", async () => {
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
