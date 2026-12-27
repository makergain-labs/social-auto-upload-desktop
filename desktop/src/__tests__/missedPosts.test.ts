import assert from "node:assert/strict";
import test from "node:test";
import { findMissedPosts } from "@/lib/missedPosts";
import type { PublishBatch } from "@/lib/api";

const NOW = Date.parse("2026-12-28T07:00:00Z"); // 15:00 in Beijing
const MISSED = "已错过原定本机定时时间（x），为避免错峰已暂停，请重新设定时间后提交";
let seq = 0;
const post = (scheduled_at: string, job: Record<string, unknown> = {}) =>
  ({
    id: `b${++seq}`,
    scheduled_at: null,
    jobs: [
      {
        id: `j${seq}`,
        account_id: "a",
        platform: "weibo",
        status: "failed",
        error_detail: MISSED,
        payload: { publish_mode: "scheduled", scheduled_at },
        ...job,
      },
    ],
  }) as unknown as PublishBatch;
const times = (batches: PublishBatch[]) => findMissedPosts(batches, NOW).map((p) => p.newTime);

test("several missed days are not piled onto one day", () => {
  assert.deepEqual(
    times([post("2026-12-28T04:00:00Z"), post("2026-12-26T04:00:00Z"), post("2026-12-27T04:00:00Z")]),
    ["2026-12-29T04:00:00.000Z", "2026-12-30T04:00:00.000Z", "2026-12-31T04:00:00.000Z"],
  );
});

test("other accounts can use the same time", () => {
  assert.deepEqual(times([post("2026-12-28T04:00:00Z"), post("2026-12-28T04:00:00Z", { account_id: "b" })]), [
    "2026-12-29T04:00:00.000Z",
    "2026-12-29T04:00:00.000Z",
  ]);
});

test("posts already planned keep their slot", () => {
  const planned = post("2026-12-29T04:30:00Z", { status: "queued", error_detail: null });
  assert.deepEqual(times([planned, post("2026-12-28T04:00:00Z")]), ["2026-12-30T04:00:00.000Z"]);
});

test("a time later today is used only with enough notice", () => {
  assert.deepEqual(times([post("2026-12-27T12:00:00Z")]), ["2026-12-28T12:00:00.000Z"]);
  assert.deepEqual(times([post("2026-12-27T08:00:00Z")]), ["2026-12-29T08:00:00.000Z"]);
});

test("other failures, rehearsals and dismissed posts are left alone", () => {
  assert.deepEqual(
    times([
      post("2026-12-28T04:00:00Z", { error_detail: "网络错误" }),
      post("2026-12-28T04:00:00Z", { attention_dismissed: true }),
      post("2026-12-28T04:00:00Z", { payload: { dry_run: true, scheduled_at: "2026-12-28T04:00:00Z" } }),
    ]),
    [],
  );
});
