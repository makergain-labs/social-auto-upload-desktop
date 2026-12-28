import assert from "node:assert/strict";
import test from "node:test";
import { CONTENT_TYPES, describePlatforms } from "@/lib/platformTypes";

const able = (type: (typeof CONTENT_TYPES)[number], policies?: Parameters<typeof describePlatforms>[0]) =>
  describePlatforms(policies)
    .filter((p) => p.canPost(type))
    .map((p) => p.entry.key);

test("each content type finds the platforms that can post it", () => {
  for (const type of CONTENT_TYPES) assert.ok(able(type).length > 0, type);
  assert.ok(able("video").includes("douyin"));
  assert.ok(!able("video").includes("wechat"));
  assert.ok(able("article").includes("wechat"));
});

test("a platform that is switched off is never offered", () => {
  for (const type of CONTENT_TYPES) assert.ok(!able(type).includes("xiaohongshu"), type);
});

test("what the engine reports wins over the built-in list", () => {
  const policies = { douyin: { supported_content_types: ["video"], engine_supported: true } } as never;
  assert.ok(able("video", policies).includes("douyin"));
  assert.ok(!able("image_note", policies).includes("douyin"));
});
