import assert from "node:assert/strict";
import test from "node:test";
import { blockedNotices } from "@/lib/blockedPosts";
import type { BlockedPost } from "@/lib/api/types";

const post = (over: Partial<BlockedPost>): BlockedPost => ({
  job_id: "j",
  batch_id: "b",
  account_id: "a",
  platform: "youtube",
  title: "第 24 集",
  scheduled_at: "2027-01-02T01:00:00+00:00",
  deadline: "2027-01-02T01:15:00+00:00",
  overdue: false,
  ...over,
});
const label = () => "YouTube";

test("before the time it names the clock time, after it the last moment", () => {
  const [soon] = blockedNotices([post({})], label);
  assert.equal(soon.title, "YouTube 的后台窗口还开着");
  assert.match(soon.detail, /^09:00 有 1 条投稿/);
  const [late] = blockedNotices([post({ overdue: true }), post({ job_id: "k" })], label);
  assert.equal(late.title, "1 条投稿在等 YouTube 的后台窗口关掉");
  assert.match(late.detail, /最晚等到 01\/02 09:15/);
});

test("one notice per account, no last moment for posts without a time", () => {
  const list = blockedNotices(
    [post({ overdue: true, scheduled_at: null, deadline: null }), post({ account_id: "c" })],
    label,
  );
  assert.deepEqual(list.map((n) => [n.accountId, n.overdue]), [["a", true], ["c", false]]);
  assert.doesNotMatch(list[0].detail, /最晚/);
});
