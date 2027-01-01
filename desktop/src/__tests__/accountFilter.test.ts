import assert from "node:assert/strict";
import test from "node:test";
import { groupAccountsOnPlatform, matchesPlatform } from "@/lib/accountFilter";

const accounts = [
  { id: "a", platform: "douyin" },
  { id: "b", platform: "douyin" },
  { id: "c", platform: "bilibili" },
];
const food = { account_ids: ["a", "c"], excluded_platforms: [] as string[] };
const ids = (list: Array<{ id: string }>) => list.map((a) => a.id);

test("a group only gives its accounts on the chosen platform", () => {
  assert.deepEqual(ids(groupAccountsOnPlatform(accounts, food, null)), ["a", "c"]);
  assert.deepEqual(ids(groupAccountsOnPlatform(accounts, food, "douyin")), ["a"]);
  assert.deepEqual(ids(groupAccountsOnPlatform(accounts, food, "zhihu")), []);
});

test("platforms the group skips stay out even when that platform is chosen", () => {
  const skipping = { ...food, excluded_platforms: ["douyin"] };
  assert.deepEqual(ids(groupAccountsOnPlatform(accounts, skipping, "douyin")), []);
  assert.deepEqual(ids(groupAccountsOnPlatform(accounts, skipping, null)), ["c"]);
});

test("no platform chosen matches every account", () => {
  assert.equal(accounts.every((a) => matchesPlatform(a, null)), true);
  assert.deepEqual(ids(accounts.filter((a) => matchesPlatform(a, "bilibili"))), ["c"]);
});
