import assert from "node:assert/strict";
import test from "node:test";
import { matchBatchMedia, matchBulkCoversToRows } from "@/lib/batchMediaMatcher";

test("matchBatchMedia matches videos with same-stem covers and captions", () => {
  const out = matchBatchMedia({
    videos: [
      {
        id: "v1",
        dir: "/tmp/ep",
        folderName: "ep",
        sortKey: "/tmp/ep/01_demo.mp4",
        filename: "01_demo.mp4",
        suggestedTitle: "demo",
      },
      {
        id: "v2",
        dir: "/tmp/ep",
        folderName: "ep",
        sortKey: "/tmp/ep/02_intro.mp4",
        filename: "02_intro.mp4",
        suggestedTitle: "intro",
      },
    ],
    images: [
      {
        id: "i1",
        dir: "/tmp/ep",
        filename: "01_demo_16x9.jpg",
        path: "/tmp/ep/01_demo_16x9.jpg",
        width: 1920,
        height: 1080,
      },
      {
        id: "i2",
        dir: "/tmp/ep",
        filename: "02_intro.png",
        path: "/tmp/ep/02_intro.png",
        width: 1080,
        height: 1440,
      },
    ],
    captions: [
      {
        id: "c1",
        dir: "/tmp/ep",
        filename: "01_demo.txt",
        text: "第一期简介",
      },
    ],
    autoSmartFill: true,
  });
  assert.equal(out.orderedResults.length, 2);
  assert.equal(out.orderedResults[0].coverMap["16:9"], "/tmp/ep/01_demo_16x9.jpg");
  assert.equal(out.orderedResults[0].description, "第一期简介");
  assert.equal(out.orderedResults[1].coverMap["3:4"], "/tmp/ep/02_intro.png");
});

test("matchBulkCoversToRows maps bulk covers to rows by stem", () => {
  const res = matchBulkCoversToRows(
    [
      {
        id: "img1",
        dir: "/tmp",
        filename: "beta_16x9.jpg",
        path: "/tmp/beta_16x9.jpg",
        width: 1920,
        height: 1080,
      },
    ],
    [
      { rowId: "r1", filename: "alpha.mp4", title: "Alpha" },
      { rowId: "r2", filename: "beta.mp4", title: "Beta" },
    ],
  );
  assert.equal(res.assignments.length, 1);
  assert.equal(res.assignments[0].rowId, "r2");
  assert.equal(res.assignments[0].ratio, "16:9");
  assert.equal(res.assignments[0].image.path, "/tmp/beta_16x9.jpg");
});
