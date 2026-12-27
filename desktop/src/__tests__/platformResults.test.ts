import assert from "node:assert/strict";
import { test } from "node:test";
import type { PublishBatch } from "@/lib/api";
import { summarizePlatformResults } from "@/lib/platformResults";

const now = Date.parse("2026-12-27T04:00:00Z");
const batch = (jobs: Array<[string, string, string, boolean?]>) =>
  [
    {
      jobs: jobs.map(([platform, status, updated_at, dry]) => ({
        platform,
        status,
        updated_at,
        payload: { dry_run: Boolean(dry) },
      })),
    },
  ] as unknown as PublishBatch[];

test("platform results use the last real post and ignore rehearsals", () => {
  const res = summarizePlatformResults(
    batch([
      ["douyin", "failed", "2026-12-20T04:00:00Z"],
      ["douyin", "success", "2026-12-26T04:00:00Z"],
      ["weibo", "success", "2026-12-24T04:00:00Z"],
      ["weibo", "failed", "2026-12-26T04:00:00Z"],
      ["zhihu", "success", "2026-12-26T04:00:00Z", true],
    ]),
    (j) => Boolean(j.payload?.dry_run),
    now,
  );
  assert.deepEqual(res.douyin, { state: "stable", label: "稳定", detail: "昨天发布成功" });
  assert.equal(res.weibo.label, "最近有失败");
  assert.equal(res.weibo.detail, "上次成功是3 天前");
  assert.equal(res.zhihu, undefined);
});
