/**
 * Every schedule in the app is shown and entered in Beijing time, whatever the
 * computer's own time zone is. Beijing has no daylight saving, so a fixed offset is exact.
 */
const BEIJING_OFFSET_MS = 8 * 3600_000;

export interface BeijingParts {
  date: string;
  hour: string;
  minute: string;
}

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function partsOf(ms: number): BeijingParts {
  const shifted = new Date(ms + BEIJING_OFFSET_MS);
  return {
    date: `${shifted.getUTCFullYear()}-${pad2(shifted.getUTCMonth() + 1)}-${pad2(shifted.getUTCDate())}`,
    hour: pad2(shifted.getUTCHours()),
    minute: pad2(shifted.getUTCMinutes()),
  };
}

export function toBeijingParts(iso: string | null): BeijingParts {
  const target = iso ? new Date(iso).getTime() : Date.now() + 2 * 3600_000 + 5 * 60_000;
  return partsOf(Number.isNaN(target) ? Date.now() + 2 * 3600_000 : target);
}

export function fromBeijingParts(
  date: string,
  hour: string,
  minute: string,
  second = 0,
): string | null {
  const m = date.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return null;
  const [year, month, day] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const hh = Number.parseInt(hour, 10);
  const mm = Number.parseInt(minute, 10);
  if (!(hh >= 0 && hh <= 23 && mm >= 0 && mm <= 59 && second >= 0 && second <= 59)) return null;
  const calendar = new Date(Date.UTC(year, month - 1, day));
  if (
    calendar.getUTCFullYear() !== year ||
    calendar.getUTCMonth() !== month - 1 ||
    calendar.getUTCDate() !== day
  ) {
    return null;
  }
  return new Date(Date.UTC(year, month - 1, day, hh, mm, second) - BEIJING_OFFSET_MS).toISOString();
}

/** Beijing calendar date, `offsetDays` days from today. */
export function beijingDate(offsetDays = 0, nowMs = Date.now()): string {
  return partsOf(nowMs + offsetDays * 86400_000).date;
}

export function formatBeijingDisplay(iso: string | null): string {
  if (!iso) return "未设置时间";
  const { date, hour, minute } = toBeijingParts(iso);
  return `${date} ${hour}:${minute}`;
}
