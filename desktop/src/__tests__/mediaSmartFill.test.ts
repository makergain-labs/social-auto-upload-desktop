import assert from "node:assert/strict";
import test from "node:test";
import {
  classifyCoverRatio,
  detectFilenameRatioHint,
  naturalComparePaths,
  parseTitleAndTagsFromFilename,
} from "@/lib/mediaSmartFill";

test("classifyCoverRatio maps common video cover ratios", () => {
  assert.equal(classifyCoverRatio(1920, 1080), "16:9");
  assert.equal(classifyCoverRatio(1440, 1080), "4:3");
  assert.equal(classifyCoverRatio(1080, 1440), "3:4");
});

test("detectFilenameRatioHint detects explicit ratio tokens in filenames", () => {
  assert.equal(detectFilenameRatioHint("cover_16x9.jpg"), "16:9");
  assert.equal(detectFilenameRatioHint("poster-3-4.png"), "3:4");
  assert.equal(detectFilenameRatioHint("thumb_4x3.webp"), "4:3");
  assert.equal(detectFilenameRatioHint("plain.jpg"), null);
});

test("parseTitleAndTagsFromFilename strips numeric prefixes and extracts hashtags", () => {
  const parsed = parseTitleAndTagsFromFilename("01_环湖骑行攻略 #骑行 #户外.mp4");
  assert.ok(parsed.title.includes("环湖骑行攻略"));
  assert.deepEqual(parsed.tags, ["骑行", "户外"]);
});

test("underscores in file names become spaces in titles", () => {
  assert.equal(parseTitleAndTagsFromFilename("环湖骑行_第3集.mp4").title, "环湖骑行 第3集");
  assert.equal(parseTitleAndTagsFromFilename("demo__ep24_final #旅行_日记.mp4").title, "demo ep24 final");
});

test("naturalComparePaths orders numbered filenames numerically", () => {
  const items = ["ep10.mp4", "ep2.mp4", "ep1.mp4"].sort(naturalComparePaths);
  assert.deepEqual(items, ["ep1.mp4", "ep2.mp4", "ep10.mp4"]);
});
