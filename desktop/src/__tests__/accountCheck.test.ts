import assert from "node:assert/strict";
import test from "node:test";
import { describeAutoCheck, summarizeAccountChecks } from "@/lib/accountCheck";

test("unclear checks are not counted as accounts that need login", () => {
  const { text, allOk } = summarizeAccountChecks([
    { ok: true, inconclusive: false },
    { ok: false, inconclusive: false },
    { ok: false, inconclusive: true },
  ]);
  assert.equal(allOk, false);
  assert.match(text, /共 3 个账号，已登录 1 个，需要登录 1 个，没查清 1 个/);
  assert.equal(summarizeAccountChecks([{ ok: true, inconclusive: false }]).text, "检测完成：共 1 个账号，已登录 1 个。");
});

test("the auto check line shows the latest check in Beijing time", () => {
  const now = "2027-01-02T12:00:00Z";
  assert.equal(describeAutoCheck([{ last_checked_at: null }], now), "账号登录每天自动检测");
  assert.equal(
    describeAutoCheck([{ last_checked_at: "2027-01-02T01:40:00+00:00" }, { last_checked_at: "2027-01-01T01:00:00Z" }], now),
    "账号登录每天自动检测，最近一次：今天 09:40",
  );
  assert.match(describeAutoCheck([{ last_checked_at: "2027-01-01T01:00:00Z" }], now), /01月01日 09:00/);
});
