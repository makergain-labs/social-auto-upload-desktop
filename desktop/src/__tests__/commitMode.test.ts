import assert from "node:assert/strict";
import test from "node:test";
import { commitModeHints, effectiveCommitMode, normalizeCommitMode, schedulesOnPlatform } from "@/lib/commitMode";
import type { PlatformPolicyItem } from "@/lib/api";

test("manual is the default and official accounts are always manual", () => {
  assert.equal(normalizeCommitMode(null), "manual");
  assert.equal(normalizeCommitMode("auto"), "auto");
  assert.equal(effectiveCommitMode("auto", "wechat"), "manual");
  assert.equal(effectiveCommitMode("auto", "douyin"), "auto");
});

test("hints say who has to come back and when", () => {
  const manual = commitModeHints("manual", { scheduled: true, platforms: ["douyin", "weibo"], localPlatforms: ["weibo"] });
  assert.equal(manual.length, 2);
  assert.match(manual[0], /点完就可以关电脑/);
  assert.match(manual[1], /^微博要到点才能填/);
  const onlyLocal = commitModeHints("manual", { scheduled: true, platforms: ["weibo"], localPlatforms: ["weibo"] });
  assert.equal(onlyLocal.length, 1);
  assert.match(commitModeHints("auto", { platforms: ["wechat"] })[1], /只能手动发布/);
});

test("scheduling on the platform depends on the content type", () => {
  const policy = (extra: Partial<PlatformPolicyItem>) => extra as PlatformPolicyItem;
  assert.equal(schedulesOnPlatform(undefined, "video"), false);
  assert.equal(schedulesOnPlatform(policy({ supports_platform_schedule: true }), "video"), true);
  assert.equal(
    schedulesOnPlatform(policy({ supports_platform_schedule: true, scheduled_content_types: ["video"] }), "article"),
    false,
  );
});
