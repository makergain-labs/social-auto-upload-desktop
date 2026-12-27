import assert from "node:assert/strict";
import test from "node:test";
import { planStaggeredTimes, STAGGER_GAP_MINUTES } from "@/lib/stagger";

const baseMs = Date.parse("2026-12-28T12:00:00Z");
const gapMs = STAGGER_GAP_MINUTES * 60_000;

test("accounts on the same platform are at least the gap apart, others do not move", () => {
  const plan = planStaggeredTimes({
    baseMs,
    accounts: [
      { id: "a", platform: "douyin" },
      { id: "b", platform: "douyin" },
      { id: "k", platform: "kuaishou" },
      { id: "c", platform: "douyin" },
    ],
  });
  assert.deepEqual(Object.keys(plan).sort(), ["b", "c"]);
  const b = Date.parse(plan.b);
  const c = Date.parse(plan.c);
  assert.ok(b - baseMs > gapMs);
  assert.ok(c - b > gapMs);
});

test("a time the user picked is kept and avoided", () => {
  const own = new Date(baseMs + 40 * 60_000).toISOString();
  const plan = planStaggeredTimes({
    baseMs,
    random: () => 0,
    accounts: [
      { id: "a", platform: "douyin" },
      { id: "b", platform: "douyin" },
      { id: "mine", platform: "douyin", ownTime: own },
    ],
  });
  assert.equal(plan.mine, undefined);
  assert.equal(plan.a, undefined);
  assert.ok(Date.parse(plan.b) - Date.parse(own) >= gapMs);
});

test("the platform's minute step is respected", () => {
  const plan = planStaggeredTimes({
    baseMs,
    random: () => 0.5,
    minuteStep: { tiktok: 5 },
    accounts: [
      { id: "a", platform: "tiktok" },
      { id: "b", platform: "tiktok" },
    ],
  });
  assert.equal(new Date(plan.b).getUTCMinutes() % 5, 0);
});
