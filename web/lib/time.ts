import type { ISOTime } from "./api-types";

export const AUSTIN_TZ = "America/Chicago";

const clockFmt = new Intl.DateTimeFormat("en-US", {
  timeZone: AUSTIN_TZ,
  hour: "numeric",
  minute: "2-digit",
});

/** "5:16 PM", in Austin time whatever the viewer's own time zone. */
export function formatClock(t: ISOTime | number): string {
  return clockFmt.format(typeof t === "number" ? t : Date.parse(t));
}

const dayFmt = new Intl.DateTimeFormat("en-US", {
  timeZone: "UTC",
  month: "short",
  day: "numeric",
});

/** "Dec 3" from "2026-12-03" (a calendar date, so no zone shift). */
export function formatDay(date: string): string {
  return dayFmt.format(Date.parse(`${date}T12:00:00Z`));
}

/** Whole minutes from `now` until `t` (negative if past), rounded toward the nearest. */
export function minutesUntil(t: ISOTime, now: number): number {
  return Math.round((Date.parse(t) - now) / 60_000);
}

/** Minutes between two ISO times, b − a. */
export function minutesBetween(a: ISOTime, b: ISOTime): number {
  return (Date.parse(b) - Date.parse(a)) / 60_000;
}

/** "just now", "45 s ago", "3 min ago", "2 h ago". */
export function formatAge(seconds: number): string {
  if (seconds < 10) return "just now";
  if (seconds < 90) return `${Math.round(seconds)} s ago`;
  const min = Math.round(seconds / 60);
  if (min < 90) return `${min} min ago`;
  return `${Math.round(min / 60)} h ago`;
}

/** "42 s" or "1 min 30 s" for an error measured in seconds. */
export function formatSeconds(s: number): string {
  const r = Math.round(s);
  if (Math.abs(r) < 60) return `${r} s`;
  const m = Math.trunc(r / 60);
  const rest = Math.abs(r % 60);
  return rest === 0 ? `${m} min` : `${m} min ${rest} s`;
}

/** "25 min", "1 h 10 min". */
export function formatDuration(min: number): string {
  const m = Math.round(min);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  const rest = m % 60;
  return rest === 0 ? `${h} h` : `${h} h ${rest} min`;
}
