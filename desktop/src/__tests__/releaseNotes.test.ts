import assert from "node:assert/strict";
import test from "node:test";
import { releaseNotesBody } from "@/lib/releaseNotes";

test("the heading every release repeats is dropped, the changes stay", () => {
  assert.equal(releaseNotesBody("## 这一版的变化\n\n- 第一条\n- 第二条\n"), "- 第一条\n- 第二条");
  assert.equal(releaseNotesBody("## 这一版的变化\r\n\r\n- 第一条\r\n"), "- 第一条");
  assert.equal(releaseNotesBody("## 这一版的变化"), "");
});

test("other headings stay", () => {
  assert.equal(releaseNotesBody("## 修复\n- 一条"), "## 修复\n- 一条");
  assert.equal(releaseNotesBody("## 这一版的变化很多\n- 一条"), "## 这一版的变化很多\n- 一条");
});
