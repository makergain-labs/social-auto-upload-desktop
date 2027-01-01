import assert from "node:assert/strict";
import test from "node:test";
import { hasUsableTime } from "@/components/batch/batchTypes";
import { planBatchTimes } from "@/lib/batchSchedule";

const HOUR = 3_600_000;
const baseMs = Date.parse("2027-01-01T04:00:00.000Z");
const base = { baseMs, perDay: 2, intervalMs: 6 * HOUR };

test("posts follow the daily rhythm in list order", () => {
  assert.deepEqual(
    [...planBatchTimes({ ...base, rowIds: ["a", "b", "c"] })],
    [
      ["a", "2027-01-01T04:00:00.000Z"],
      ["b", "2027-01-01T10:00:00.000Z"],
      ["c", "2027-01-02T04:00:00.000Z"],
    ],
  );
});

test("slots next to a kept time are skipped", () => {
  const keptMs = [baseMs, baseMs + 6 * HOUR + 29 * 60_000];
  assert.deepEqual(
    [...planBatchTimes({ ...base, rowIds: ["new1", "new2"], keptMs }).values()],
    ["2027-01-02T04:00:00.000Z", "2027-01-02T10:00:00.000Z"],
  );
});

test("a kept time 30 minutes away does not block a slot", () => {
  const times = planBatchTimes({ ...base, rowIds: ["new"], keptMs: [baseMs + 30 * 60_000] });
  assert.equal(times.get("new"), "2027-01-01T04:00:00.000Z");
});

test("nothing to plan gives no times", () => {
  assert.equal(planBatchTimes({ ...base, rowIds: [], keptMs: [baseMs] }).size, 0);
});

test("only a future time counts as already planned", () => {
  const later = new Date(Date.now() + HOUR).toISOString();
  const earlier = new Date(Date.now() - HOUR).toISOString();
  assert.equal(hasUsableTime({ timingMode: "scheduled", scheduledAt: later }), true);
  assert.equal(hasUsableTime({ timingMode: "scheduled", scheduledAt: earlier }), false);
  assert.equal(hasUsableTime({ timingMode: "scheduled", scheduledAt: null }), false);
  assert.equal(hasUsableTime({ timingMode: "scheduled", scheduledAt: "nonsense" }), false);
  assert.equal(hasUsableTime({ timingMode: "immediate", scheduledAt: later }), false);
});
