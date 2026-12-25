import assert from "node:assert/strict";
import test from "node:test";
import { detectRuntimeKind, getDesktopHost } from "@/lib/runtime";

function withMockWindow(mock: Record<string, unknown> | undefined, fn: () => void) {
  const prev = (globalThis as { window?: unknown }).window;
  if (mock === undefined) {
    delete (globalThis as { window?: unknown }).window;
  } else {
    (globalThis as { window?: unknown }).window = mock;
  }
  try {
    fn();
  } finally {
    if (prev === undefined) {
      delete (globalThis as { window?: unknown }).window;
    } else {
      (globalThis as { window?: unknown }).window = prev;
    }
  }
}

test("detectRuntimeKind falls back to web when no native bridge exists", () => {
  withMockWindow({}, () => {
    assert.equal(detectRuntimeKind(), "web");
    const host = getDesktopHost();
    assert.equal(host.runtime, "web");
    assert.equal(host.capabilities.nativeDragDropPaths, false);
    assert.equal(host.capabilities.keychain, false);
  });
});

test("detectRuntimeKind recognizes Tauri v2 as the primary native shell", () => {
  withMockWindow({ __TAURI_INTERNALS__: {} }, () => {
    assert.equal(detectRuntimeKind(), "tauri");
    const host = getDesktopHost();
    assert.equal(host.runtime, "tauri");
    assert.equal(host.capabilities.nativeDragDropPaths, true);
    assert.equal(host.capabilities.keychain, true);
    assert.equal(host.capabilities.tray, true);
  });
});
