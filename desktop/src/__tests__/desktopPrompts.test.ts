import assert from "node:assert/strict";
import test from "node:test";
import { hasDistantLocalSchedule } from "@/components/DesktopPrompts";
import type { PublishBatch } from "@/lib/api";

const NOW = Date.parse("2026-12-28T04:00:00Z");
const batch = (payload: Record<string, unknown>, extra: Record<string, unknown> = {}) =>
  [
    {
      scheduled_at: null,
      content_type: "video",
      jobs: [{ platform: "weibo", status: "queued", payload: { publish_mode: "scheduled", ...payload }, ...extra }],
    },
  ] as unknown as PublishBatch[];
const later = "2026-12-29T04:00:00Z";

test("autostart is only worth asking about for posts this PC sends much later", () => {
  assert.equal(hasDistantLocalSchedule(batch({ schedule_strategy: "local", scheduled_at: later }), {}, NOW), true);
  assert.equal(hasDistantLocalSchedule(batch({ schedule_strategy: "platform", scheduled_at: later }), {}, NOW), false);
  assert.equal(
    hasDistantLocalSchedule(batch({ schedule_strategy: "local", scheduled_at: "2026-12-28T04:30:00Z" }), {}, NOW),
    false,
  );
  assert.equal(
    hasDistantLocalSchedule(batch({ schedule_strategy: "local", scheduled_at: later, dry_run: true }), {}, NOW),
    false,
  );
  assert.equal(
    hasDistantLocalSchedule(batch({ schedule_strategy: "local", scheduled_at: later }, { status: "success" }), {}, NOW),
    false,
  );
});
