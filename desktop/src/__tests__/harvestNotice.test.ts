import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { watchHarvestView } from "@/lib/harvestNotice";

function setup(t: TestContext, restored = false) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const win = Object.assign(new EventTarget(), { setTimeout, clearTimeout });
  const doc = Object.assign(new EventTarget(), { hidden: false, hasFocus: () => true });
  Object.assign(globalThis, { window: win, document: doc });
  const viewed = t.mock.fn();
  const stop = watchHarvestView(restored, viewed);
  t.after(() => {
    stop();
    Reflect.deleteProperty(globalThis, "window");
    Reflect.deleteProperty(globalThis, "document");
  });
  return { win, doc, viewed, stop };
}

test("success alone never clears gold, even in an idle foreground window", (t) => {
  const { win, viewed } = setup(t);
  t.mock.timers.tick(86_400_000);
  assert.equal(viewed.mock.callCount(), 0);
  win.dispatchEvent(new Event("focus"));
  t.mock.timers.tick(2999);
  assert.equal(viewed.mock.callCount(), 0);
  t.mock.timers.tick(1);
  assert.equal(viewed.mock.callCount(), 1);
});

test("hiding or switching away interrupts viewing and requires a fresh return", (t) => {
  const { win, doc, viewed } = setup(t);
  win.dispatchEvent(new Event("focus"));
  t.mock.timers.tick(2000);
  win.dispatchEvent(new Event("blur"));
  t.mock.timers.tick(60_000);
  win.dispatchEvent(new Event("focus"));
  doc.hidden = true;
  doc.dispatchEvent(new Event("visibilitychange"));
  t.mock.timers.tick(60_000);
  assert.equal(viewed.mock.callCount(), 0);
  doc.hidden = false;
  doc.dispatchEvent(new Event("visibilitychange"));
  t.mock.timers.tick(3000);
  assert.equal(viewed.mock.callCount(), 1);
});

test("an unread notice restored on launch is acknowledged after viewing", (t) => {
  const { viewed } = setup(t, true);
  t.mock.timers.tick(3000);
  assert.equal(viewed.mock.callCount(), 1);
});

test("replacing a notice or starting a new upload cancels the old acknowledgement", (t) => {
  const { win, viewed, stop } = setup(t);
  win.dispatchEvent(new Event("focus"));
  stop();
  win.dispatchEvent(new Event("focus"));
  t.mock.timers.tick(60_000);
  assert.equal(viewed.mock.callCount(), 0);
});
