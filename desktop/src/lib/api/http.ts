/** Authenticated loopback HTTP & SSE transport backed by DesktopHost. */

import { getDesktopHost, isDesktopRuntime } from "../desktopBridge";
import type { DaemonConnection } from "./types";

let cachedConn: DaemonConnection | null = null;
let pendingConn: Promise<DaemonConnection> | null = null;

export async function getDaemonConnection(): Promise<DaemonConnection> {
  if (cachedConn) return cachedConn;
  const host = getDesktopHost();
  if (host.runtime === "tauri") {
    // The first page load asks many times at once: share one wait.
    pendingConn ??= host
      .getDaemonConnection()
      .then((conn) => (cachedConn = conn))
      .finally(() => {
        pendingConn = null;
      });
    return pendingConn;
  }
  const url = import.meta.env.VITE_DAEMON_URL as string | undefined;
  const token = import.meta.env.VITE_DAEMON_TOKEN as string | undefined;
  if (!url || !token) {
    throw new Error("未检测到桌面运行时，也未配置 VITE_DAEMON_URL / VITE_DAEMON_TOKEN");
  }
  const parsed = new URL(url);
  cachedConn = {
    host: parsed.hostname,
    port: Number(parsed.port || (parsed.protocol === "https:" ? 443 : 80)),
    token,
  };
  return cachedConn;
}

export function resetDaemonConnectionCache(): void {
  cachedConn = null;
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const doFetch = (conn: DaemonConnection) =>
    fetch(`http://${conn.host}:${conn.port}${path}`, {
      ...options,
      headers: {
        Authorization: `Bearer ${conn.token}`,
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(options.headers ?? {}),
      },
    });

  let conn = await getDaemonConnection();
  let res: Response;
  try {
    res = await doFetch(conn);
  } catch (err) {
    if (isDesktopRuntime() && err instanceof TypeError) {
      resetDaemonConnectionCache();
      conn = await getDaemonConnection();
      res = await doFetch(conn);
    } else {
      throw err;
    }
  }
  if (res.status === 401 && isDesktopRuntime()) {
    resetDaemonConnectionCache();
    conn = await getDaemonConnection();
    res = await doFetch(conn);
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const payload = (await res.json()) as { detail?: string };
      if (payload.detail) detail = payload.detail;
    } catch {
      // ignore non-JSON body
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export async function subscribeEvents(
  onEvent: (eventName: string, data: Record<string, unknown>) => void,
  onStatus: (connected: boolean) => void,
  signal: AbortSignal,
): Promise<void> {
  while (!signal.aborted) {
    try {
      const conn = await getDaemonConnection();
      const res = await fetch(`http://${conn.host}:${conn.port}/api/v1/events`, {
        headers: { Authorization: `Bearer ${conn.token}` },
        signal,
      });
      if (!res.ok || !res.body) {
        if (isDesktopRuntime()) resetDaemonConnectionCache();
        onStatus(false);
        await new Promise((r) => setTimeout(r, 2000));
        continue;
      }
      onStatus(true);
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let currentEvent = "message";

      while (!signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line || line.startsWith(":")) continue;
          if (line.startsWith("event:")) {
            currentEvent = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            try {
              const envelope = JSON.parse(line.slice(5).trim()) as {
                event?: string;
                data?: Record<string, unknown>;
              };
              onEvent(envelope.event ?? currentEvent, envelope.data ?? {});
            } catch {
              // ignore malformed chunk
            }
          }
        }
      }
    } catch {
      if (signal.aborted) return;
      if (isDesktopRuntime()) resetDaemonConnectionCache();
      onStatus(false);
      await new Promise((r) => setTimeout(r, 2000));
    }
  }
}
