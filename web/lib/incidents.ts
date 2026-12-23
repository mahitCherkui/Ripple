import type { Incident, MeasuredImpact } from "./api-types";
import { formatDuration, minutesBetween } from "./time";

export type DelayUnit = "rider" | "bus";

/**
 * Which delay measure to rank by. Rider delay is what the plan asks for. Until the
 * export has it, the measured bus-minutes from crash_impact.json are used instead.
 * The two units are never mixed in one ranking.
 */
export function delayUnit(list: Incident[]): DelayUnit {
  return list.some((i) => i.rider_delay_min !== null) ? "rider" : "bus";
}

export function delayValue(i: Incident, unit: DelayUnit, impacts: Map<string, MeasuredImpact>): number | null {
  if (unit === "rider") return i.rider_delay_min;
  return impacts.get(i.incident_id)?.bus_minutes_lost ?? null;
}

/**
 * Ranks crashes by delay, most first. Crashes whose delay isn't estimated yet go
 * after the ones that are, newest first. The exporter already sorts this way;
 * sorting again keeps the page right if it doesn't.
 */
export function rankIncidents(
  list: Incident[],
  impacts: Map<string, MeasuredImpact> = new Map(),
  unit: DelayUnit = delayUnit(list),
): Incident[] {
  return [...list].sort((a, b) => {
    const da = delayValue(a, unit, impacts);
    const db = delayValue(b, unit, impacts);
    if (da !== null && db !== null && da !== db) return db - da;
    if (da === null && db !== null) return 1;
    if (db === null && da !== null) return -1;
    return Date.parse(b.published) - Date.parse(a.published);
  });
}

/** "about 340 bus-minutes lost (likely 120–560)", or says when the range reaches zero. */
export function busMinutesText(m: MeasuredImpact): string {
  const v = Math.round(m.bus_minutes_lost).toLocaleString("en-US");
  const [lo, hi] = m.range.map((x) => Math.round(x));
  if (lo! <= 0) return `about ${v} bus-minutes lost, not clearly above normal variation`;
  return `about ${v} bus-minutes lost (likely ${lo!.toLocaleString("en-US")}–${hi!.toLocaleString("en-US")})`;
}

/** "about 1,200 rider-minutes" (≈ 20 rider-hours). */
export function riderDelayText(min: number | null): string {
  if (min === null) return "Delay not estimated yet";
  if (min >= 600) return `about ${Math.round(min / 60).toLocaleString("en-US")} rider-hours of delay`;
  return `about ${Math.round(min).toLocaleString("en-US")} rider-minutes of delay`;
}

/**
 * "Likely clear in 20 to 45 min", from the duration model's range, counted from
 * when the crash was posted. Once the low end has passed, it says so.
 */
export function clearText(i: Incident, now: number): string {
  const c = i.expected_clear;
  if (!c) return "Clear time not estimated yet";
  const elapsed = minutesBetween(i.published, new Date(now).toISOString());
  const lo = Math.max(0, c.low_min - elapsed);
  const hi = c.high_min - elapsed;
  if (hi <= 0) return "Taking longer than usual to clear";
  if (lo <= 0) return `Could clear any time, likely within ${formatDuration(hi)}`;
  return `Likely clear in ${formatDuration(lo)} to ${formatDuration(hi)}`;
}

/** "TRAFFIC HAZARD" → "Traffic hazard". The city's feed shouts. */
export function tidy(text: string): string {
  const t = text.trim().replace(/[_-]+/g, " ").replace(/\s+/g, " ").toLowerCase();
  return t.charAt(0).toUpperCase() + t.slice(1);
}
