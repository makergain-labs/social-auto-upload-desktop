import assert from "node:assert/strict";
import test from "node:test";
import type { LoginImportItem } from "@/lib/api/types";
import { importResultTitle, initialImportChoices, moveExportProblem, NEW_ACCOUNT, selectedImports } from "@/lib/loginImport";

const item = (platform: string, patch: Partial<LoginImportItem> = {}): LoginImportItem => ({
  platform,
  label: platform,
  logged_in: "yes",
  matched_account_id: null,
  needs_choice: false,
  accounts: [],
  ...patch,
});

test("认得出的自动勾选，认不出的必须先选账号", () => {
  const items = [
    item("weibo"),
    item("facebook", { matched_account_id: "acc_1" }),
    item("douyin", { needs_choice: true }),
    item("hupu", { logged_in: "maybe" }),
  ];
  const choices = initialImportChoices(items);
  assert.deepEqual(choices.weibo, { on: true, target: NEW_ACCOUNT });
  assert.deepEqual(choices.facebook, { on: true, target: "acc_1" });
  assert.deepEqual(choices.douyin, { on: false, target: "" });
  assert.equal(choices.hupu.on, false);
  assert.deepEqual(selectedImports(items, choices).map((i) => i.platform), ["weibo", "facebook"]);
  choices.douyin.on = true;
  assert.equal(selectedImports(items, choices).length, 2);
  choices.douyin.target = "acc_2";
  assert.equal(selectedImports(items, choices).length, 3);
});

test("结果标题和密码检查", () => {
  const r = (ok: boolean) => ({ accountId: "a", platform: "x", name: "x", ok, message: "" });
  assert.equal(importResultTitle([r(true), r(true)], false), "导入完成：2 个都能用");
  assert.equal(importResultTitle([r(true), r(false)], true), "搬家完成：1 个能用，1 个要处理");
  assert.equal(importResultTitle([r(false)], false), "导入完成：1 个都要处理");
  assert.match(moveExportProblem("1234567", "1234567") ?? "", /8 位/);
  assert.match(moveExportProblem("12345678", "12345679") ?? "", /不一样/);
  assert.equal(moveExportProblem("12345678", "12345678"), null);
});
