import assert from "node:assert/strict";
import test from "node:test";
import {
  computeXBodyLength,
  normalizePlatformTitle,
  resolveTagsForPlatformClient,
  validateTencentShortTitle,
} from "@/lib/publishValidation";

test("normalizePlatformTitle normalizes Tencent corner quotes and trims", () => {
  assert.equal(normalizePlatformTitle("douyin", "  Hello World  "), "Hello World");
  assert.equal(normalizePlatformTitle("tencent", "「测试标题」"), "“测试标题”");
});

test("validateTencentShortTitle accepts valid titles and rejects invalid chars/lengths", () => {
  assert.equal(validateTencentShortTitle(""), null);
  assert.equal(validateTencentShortTitle("AI工具实测分享"), null);
  assert.ok(validateTencentShortTitle("短") !== null);
  assert.ok(validateTencentShortTitle("包含特殊符号@$") !== null);
});

test("computeXBodyLength joins title, description, and tags cleanly", () => {
  assert.equal(computeXBodyLength("hello", "", []), 5);
  assert.equal(computeXBodyLength("你好", "", []), 2);
  assert.ok(computeXBodyLength("hello", "world", ["ai"]) > 10);
});

test("resolveTagsForPlatformClient respects platform tag limits in auto_fit mode", () => {
  const policy = { key: "douyin", tag_max_count: 5, tag_max_chars: 12 } as never;
  const tags = ["t1", "t2", "t3", "t4", "t5", "t6", "t7", "t1"];
  const res = resolveTagsForPlatformClient("douyin", policy, tags, "auto_fit");
  assert.equal(res.applied.length, 5);
  assert.equal(res.skipped.length, 2);
  assert.equal(res.changed, true);
});
