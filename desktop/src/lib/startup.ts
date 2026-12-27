/** How long a first start may take before it is reported as a problem. */
export const START_GRACE_MS = 90_000;

/** Whether a failed load just means the local service is not up yet. */
export function isStillStarting(message: string, loadedBefore: boolean, elapsedMs: number): boolean {
  // The desktop shell says 已退出 when the service process has ended: waiting will not help.
  return !loadedBefore && !message.includes("已退出") && elapsedMs < START_GRACE_MS;
}
