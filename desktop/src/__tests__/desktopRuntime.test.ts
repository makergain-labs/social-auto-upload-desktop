import assert from "node:assert/strict";
import test from "node:test";
import { detectRuntimeKind, getDesktopHost } from "@/lib/runtime";

async function withMockWindow(mock: Record<string, unknown> | undefined, fn: () => void | Promise<void>) {
  const prev = (globalThis as { window?: unknown }).window;
  if (mock === undefined) {
    delete (globalThis as { window?: unknown }).window;
  } else {
    (globalThis as { window?: unknown }).window = mock;
  }
  try {
    await fn();
  } finally {
    if (prev === undefined) {
      delete (globalThis as { window?: unknown }).window;
    } else {
      (globalThis as { window?: unknown }).window = prev;
    }
  }
}

test("detectRuntimeKind falls back to web when no native bridge exists", () => {
  return withMockWindow({}, () => {
    assert.equal(detectRuntimeKind(), "web");
    const host = getDesktopHost();
    assert.equal(host.runtime, "web");
    assert.equal(host.capabilities.nativeDragDropPaths, false);
    assert.equal(host.capabilities.keychain, false);
  });
});

test("detectRuntimeKind recognizes Tauri v2 as the primary native shell", () => {
  return withMockWindow({ __TAURI_INTERNALS__: {} }, () => {
    assert.equal(detectRuntimeKind(), "tauri");
    const host = getDesktopHost();
    assert.equal(host.runtime, "tauri");
    assert.equal(host.capabilities.nativeDragDropPaths, true);
    assert.equal(host.capabilities.keychain, true);
    assert.equal(host.capabilities.tray, true);
  });
});

test("only the desktop shell receives the publishing, harvest and reset icons", async () => {
  const calls: unknown[] = [];
  const invoke = async (name: string, args: unknown) => { calls.push([name, args]); };
  const moods = ["publishing", "harvest", "idle"] as const;
  for (const mock of [{}, { __TAURI_INTERNALS__: { invoke } }]) {
    await withMockWindow(mock, async () => {
      const host = getDesktopHost();
      for (const mood of moods) await host.setBrandMood(mood);
    });
  }
  assert.deepEqual(calls, moods.map((mood) => ["set_brand_mood", { mood }]));
});
