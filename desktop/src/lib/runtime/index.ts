import { createTauriHost } from "./tauriHost";
import { createWebHost } from "./webHost";
import type { DesktopHost, DesktopRuntimeKind } from "./types";

export * from "./types";

export function detectRuntimeKind(): DesktopRuntimeKind {
  if (typeof window !== "undefined" && "__TAURI_INTERNALS__" in window) return "tauri";
  return "web";
}

/** Resolve the active DesktopHost (Tauri v2 primary native shell or Web fallback). */
export function getDesktopHost(): DesktopHost {
  if (typeof window !== "undefined" && "__TAURI_INTERNALS__" in window) return createTauriHost();
  return createWebHost();
}
