import assert from "node:assert/strict";
import test from "node:test";
import {
  beijingDate,
  formatBeijingDisplay,
  fromBeijingParts,
  toBeijingParts,
} from "@/lib/beijingTime";

// The computer's own zone must never matter.
for (const zone of ["America/Los_Angeles", "UTC", "Asia/Shanghai", "Pacific/Auckland"]) {
  test(`schedule times stay in Beijing time on a ${zone} computer`, () => {
    const before = process.env.TZ;
    process.env.TZ = zone;
    try {
      assert.equal(fromBeijingParts("2026-12-28", "20", "00"), "2026-12-28T12:00:00.000Z");
      assert.deepEqual(toBeijingParts("2026-12-28T12:00:00.000Z"), {
        date: "2026-12-28",
        hour: "20",
        minute: "00",
      });
      assert.equal(formatBeijingDisplay("2026-12-27T16:30:00Z"), "2026-12-28 00:30");
      assert.equal(beijingDate(1, Date.parse("2026-12-31T17:00:00Z")), "2027-01-02");
    } finally {
      if (before === undefined) delete process.env.TZ;
      else process.env.TZ = before;
    }
  });
}

test("impossible dates and times are rejected", () => {
  assert.equal(fromBeijingParts("2026-02-30", "10", "00"), null);
  assert.equal(fromBeijingParts("2026-02-28", "24", "00"), null);
  assert.equal(fromBeijingParts("2026/02/28", "10", "00"), null);
});
