import type { Arrival, ArrivalsResponse, Suggestion } from "./api-types";
import { minutesBetween, minutesUntil } from "./time";

/** Past this, Ripple's bus data is too old to trust and CapMetro's estimate is shown instead. */
export const STALE_AFTER_S = 120;

/** A rider walks about 80 meters a minute. */
const WALK_M_PER_MIN = 80;

export type EstimateSource = "ripple" | "capmetro" | "schedule";
export type FallbackReason = "stale" | "no-prediction" | null;

export interface MinuteRange {
  low: number;
  mid: number;
  high: number;
}

export interface Estimate {
  source: EstimateSource;
  /** Minutes from now until the bus arrives. low ≤ mid ≤ high, never negative. */
  eta: MinuteRange;
  /** Minutes late compared with the timetable (negative = early). */
  late: MinuteRange;
  /** Why Ripple's own prediction isn't the one shown. */
  fallback: FallbackReason;
  /** false when the estimate is a single time with no 80% range. */
  hasRange: boolean;
}

export function isStale(dataAgeS: number, dataLate?: boolean): boolean {
  return dataLate === true || dataAgeS > STALE_AFTER_S;
}

/**
 * Picks what to show a rider for one bus. Ripple's range is shown when its data is
 * fresh. Otherwise CapMetro's own estimate is shown, and failing that the timetable.
 */
export function estimate(a: Arrival, dataAgeS: number, now: number, dataLate?: boolean): Estimate {
  const stale = isStale(dataAgeS, dataLate);
  const late = (t: string) => Math.round(minutesBetween(a.scheduled, t));
  const eta = (t: string) => Math.max(0, minutesUntil(t, now));

  if (a.ripple && !stale) {
    const r = a.ripple;
    const mid = eta(r.predicted);
    const lo = r.low ?? r.predicted;
    const hi = r.high ?? r.predicted;
    return {
      source: "ripple",
      eta: { low: Math.min(eta(lo), mid), mid, high: Math.max(eta(hi), mid) },
      late: { low: late(lo), mid: late(r.predicted), high: late(hi) },
      fallback: null,
      hasRange: r.low !== null && r.high !== null,
    };
  }

  const fallback: FallbackReason = a.ripple && stale ? "stale" : "no-prediction";
  const t = a.capmetro_predicted ?? a.scheduled;
  const m = eta(t);
  const l = late(t);
  return {
    source: a.capmetro_predicted ? "capmetro" : "schedule",
    eta: { low: m, mid: m, high: m },
    late: { low: l, mid: l, high: l },
    fallback,
    hasRange: false,
  };
}

/** "Due", "in 7 min", "in 9 to 14 min". */
export function etaText(e: MinuteRange): string {
  if (e.high <= 0) return "Due";
  if (e.low === e.high) return `in ${e.high} min`;
  if (e.low <= 0) return `in up to ${e.high} min`;
  return `in ${e.low} to ${e.high} min`;
}

/** "on time", "9 to 14 min late", "2 min early", "on time to 4 min late". */
export function lateText(l: MinuteRange): string {
  const word = (n: number) => (n > 0 ? "late" : "early");
  const lo = l.low;
  const hi = l.high;
  if (Math.abs(lo) <= 1 && Math.abs(hi) <= 1) return "on time";
  if (lo === hi) return `${Math.abs(lo)} min ${word(lo)}`;
  if (lo > 1) return `${lo} to ${hi} min late`;
  if (hi < -1) return `${Math.abs(hi)} to ${Math.abs(lo)} min early`;
  if (hi > 1) return `on time to ${hi} min late`;
  return `on time to ${Math.abs(lo)} min early`;
}

export type Lateness = "early" | "on-time" | "late" | "very-late";

/** A coarse label for the middle estimate, used for the badge color + icon. */
export function lateness(l: MinuteRange): Lateness {
  if (l.mid < -1) return "early";
  if (l.mid <= 2) return "on-time";
  if (l.mid <= 8) return "late";
  return "very-late";
}

/**
 * How Ripple's middle estimate compares with CapMetro's, in whole minutes
 * (positive = Ripple expects the bus later). null when either is missing.
 */
export function differenceFromCapMetro(a: Arrival): number | null {
  if (!a.ripple || !a.capmetro_predicted) return null;
  return Math.round(minutesBetween(a.capmetro_predicted, a.ripple.predicted));
}

export function walkMinutes(s: Suggestion): number {
  return Math.max(1, Math.round(s.walk_m / WALK_M_PER_MIN));
}

export interface Row {
  arrival: Arrival;
  estimate: Estimate;
}

/**
 * The buses to list at a stop: soonest first, dropping any that have already left
 * (more than a minute past even the late end of their range).
 */
export function upcoming(res: ArrivalsResponse, now: number): Row[] {
  return res.arrivals
    .map((arrival) => ({ arrival, estimate: estimate(arrival, res.data_age_s, now, res.data_late) }))
    .filter(({ arrival: a, estimate: e }) => {
      const end =
        e.source === "ripple" && a.ripple ? (a.ripple.high ?? a.ripple.predicted) : (a.capmetro_predicted ?? a.scheduled);
      return minutesUntil(end, now) >= -1;
    })
    .sort((a, b) => a.estimate.eta.mid - b.estimate.eta.mid || a.arrival.trip_id.localeCompare(b.arrival.trip_id));
}
