const DAY_MS = 86_400_000;
/** New posts stay at least this far from the times that are kept. */
const KEEP_CLEAR_MS = 30 * 60_000;

/**
 * Publish times for `rowIds`, in order: `perDay` a day, `intervalMs` apart, starting at `baseMs`.
 * Slots next to a time in `keptMs` are skipped, so a new post never lands on an existing one.
 */
export function planBatchTimes({
  rowIds,
  baseMs,
  perDay,
  intervalMs,
  keptMs = [],
}: {
  rowIds: string[];
  baseMs: number;
  perDay: number;
  intervalMs: number;
  keptMs?: number[];
}): Map<string, string> {
  const times = new Map<string, string>();
  let slot = 0;
  for (const rowId of rowIds) {
    let at: number;
    do {
      at = baseMs + Math.floor(slot / perDay) * DAY_MS + (slot % perDay) * intervalMs;
      slot += 1;
    } while (keptMs.some((t) => Math.abs(t - at) < KEEP_CLEAR_MS));
    times.set(rowId, new Date(at).toISOString());
  }
  return times;
}
