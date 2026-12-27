import assert from "node:assert/strict";
import test from "node:test";
import { isStillStarting, START_GRACE_MS } from "@/lib/startup";

test("a slow first start is not an error", () => {
  assert.equal(isStillStarting("等待本地 Python 控制面启动超时", false, 9_000), true);
  assert.equal(isStillStarting("Failed to fetch", false, START_GRACE_MS), false);
});

test("a crashed service or a lost connection is reported at once", () => {
  assert.equal(isStillStarting("本地 Python 控制面已退出（状态: exit code: 1）", false, 500), false);
  assert.equal(isStillStarting("Failed to fetch", true, 500), false);
});
