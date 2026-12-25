import assert from "node:assert/strict";
import test from "node:test";
import {
  APPLE_EASE,
  APPLE_EXIT_EASE,
  MOTION_SPRINGS,
  MOTION_TRANSITIONS,
  popoverMotionProps,
} from "../lib/motion";

test("motion curves use valid cubic-bezier tuples", () => {
  assert.equal(APPLE_EASE.length, 4);
  assert.equal(APPLE_EXIT_EASE.length, 4);
  for (const curve of [APPLE_EASE, APPLE_EXIT_EASE]) {
    assert.ok(curve[0] >= 0 && curve[0] <= 1);
    assert.ok(curve[2] >= 0 && curve[2] <= 1);
  }
});

test("all springs have positive stiffness, damping, and mass", () => {
  for (const [name, spring] of Object.entries(MOTION_SPRINGS)) {
    assert.equal(spring.type, "spring", `${name} must be a spring`);
    assert.ok(spring.stiffness > 0, `${name}.stiffness must be > 0`);
    assert.ok(spring.damping > 0, `${name}.damping must be > 0`);
    assert.ok(spring.mass > 0, `${name}.mass must be > 0`);
  }
});

test("all durations are restrained and positive", () => {
  for (const [name, tr] of Object.entries(MOTION_TRANSITIONS)) {
    assert.ok(tr.duration > 0 && tr.duration <= 0.6, `${name}.duration (${tr.duration}) out of range`);
  }
});

test("popoverMotionProps aligns transformOrigin and direction with placement", () => {
  const bottom = popoverMotionProps("bottom");
  assert.equal(bottom.transformOrigin, "top center");
  assert.ok(bottom.initial.y < 0);
  assert.equal(bottom.animate.y, 0);

  const top = popoverMotionProps("top");
  assert.equal(top.transformOrigin, "bottom center");
  assert.ok(top.initial.y > 0);
  assert.equal(top.animate.y, 0);
});
