/**
 * Spread several accounts of the same platform over time, so one post does not go out
 * from all of them at the same moment.
 */
export const STAGGER_GAP_MINUTES = 30;
const STAGGER_JITTER_MINUTES = 9;
const MINUTE_MS = 60_000;

export interface StaggerAccount {
  id: string;
  platform: string;
  /** Set when the user picked a time for this account; it is never moved. */
  ownTime?: string;
}

/**
 * Returns the new publish time of every account that has to move. The first account of each
 * platform keeps `baseMs` (which is "now" when publishing immediately) and is not returned.
 */
export function planStaggeredTimes({
  accounts,
  baseMs,
  minuteStep = {},
  random = Math.random,
}: {
  accounts: StaggerAccount[];
  baseMs: number;
  minuteStep?: Record<string, number | null | undefined>;
  random?: () => number;
}): Record<string, string> {
  const gapMs = STAGGER_GAP_MINUTES * MINUTE_MS;
  const planned: Record<string, string> = {};
  const taken = new Map<string, number[]>();
  for (const acc of accounts) {
    const own = acc.ownTime ? new Date(acc.ownTime).getTime() : Number.NaN;
    if (!Number.isNaN(own)) taken.set(acc.platform, [...(taken.get(acc.platform) ?? []), own]);
  }
  for (const acc of accounts) {
    if (acc.ownTime) continue;
    const used = taken.get(acc.platform) ?? [];
    const stepMs = Math.max(1, minuteStep[acc.platform] ?? 1) * MINUTE_MS;
    let at = baseMs;
    let clash = used.filter((t) => Math.abs(t - at) < gapMs);
    while (clash.length > 0) {
      const jitterMs = (1 + Math.floor(random() * STAGGER_JITTER_MINUTES)) * MINUTE_MS;
      at = Math.ceil((Math.max(...clash) + gapMs + jitterMs) / stepMs) * stepMs;
      const next = at;
      clash = used.filter((t) => Math.abs(t - next) < gapMs);
    }
    if (at !== baseMs) planned[acc.id] = new Date(at).toISOString();
    taken.set(acc.platform, [...used, at]);
  }
  return planned;
}
