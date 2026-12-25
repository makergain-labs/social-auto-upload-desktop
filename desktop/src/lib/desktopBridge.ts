/**
 * Backward-compatible desktop bridge delegating to the Tauri v2 runtime layer.
 * Prefer importing ``getDesktopHost`` / ``detectRuntimeKind`` from ``@/lib/runtime``.
 */

import { detectRuntimeKind } from "./runtime";

export type {
  DaemonConnectionInfo,
  DesktopCapabilities,
  DesktopHost,
  DesktopRuntimeKind,
} from "./runtime";

export { detectRuntimeKind, getDesktopHost } from "./runtime";

export function isTauriNativeRuntime(): boolean {
  return detectRuntimeKind() === "tauri";
}

export function isDesktopRuntime(): boolean {
  return detectRuntimeKind() === "tauri";
}
