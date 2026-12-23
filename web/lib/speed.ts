import type { SegmentProps } from "./api-types";

/**
 * How slow a street is, compared with its usual speed for this hour.
 * The map colors by this ratio, not by raw mph, because 15 mph is normal on
 * Guadalupe at 5 PM but a jam on MoPac.
 */
export type SlowdownBin = "normal" | "slower" | "slow" | "very-slow" | "crawling" | "unknown";

export const SLOWDOWN_BINS: { bin: Exclude<SlowdownBin, "unknown">; label: string; min: number }[] = [
  { bin: "normal", label: "Usual speed", min: 0.85 },
  { bin: "slower", label: "70–85% of usual", min: 0.7 },
  { bin: "slow", label: "55–70%", min: 0.55 },
  { bin: "very-slow", label: "40–55%", min: 0.4 },
  { bin: "crawling", label: "Under 40%", min: 0 },
];

export function speedRatio(p: Pick<SegmentProps, "speed_mph" | "usual_mph">): number | null {
  if (p.speed_mph === null || p.usual_mph === null || p.usual_mph <= 0) return null;
  return p.speed_mph / p.usual_mph;
}

export function slowdownBin(ratio: number | null): SlowdownBin {
  if (ratio === null || !Number.isFinite(ratio)) return "unknown";
  for (const b of SLOWDOWN_BINS) if (ratio >= b.min) return b.bin;
  return "crawling";
}

/**
 * Ordinal ramps for the map, one per theme, checked with the dataviz palette
 * validator (--ordinal) against each basemap. "Usual speed" is a neutral gray so
 * that color only appears where something is wrong. In light mode severity gets
 * darker; in dark mode it gets brighter, so the worst streets always stand out most.
 */
export const SLOWDOWN_COLORS: Record<"light" | "dark", Record<SlowdownBin, string>> = {
  light: {
    normal: "#9aa0a6",
    slower: "#e9803f",
    slow: "#d4561f",
    "very-slow": "#ad3716",
    crawling: "#761e0a",
    unknown: "#c8ccd0",
  },
  dark: {
    normal: "#6b7178",
    slower: "#b4361b",
    slow: "#d9502a",
    "very-slow": "#f07a43",
    crawling: "#f7b183",
    unknown: "#3d4248",
  },
};

/** Street name if the export has one (it comes with OSM segments), else the route and ID. */
export function segmentLabel(p: Pick<SegmentProps, "name" | "route_id" | "segment_id">): string {
  return p.name ?? `Route ${p.route_id} segment ${p.segment_id}`;
}

export type Confidence = "measured" | "aging" | "estimated";

/** A bus measured this street in the last 10 minutes, so the speed is fresh. */
export const FRESH_MIN = 10;

/**
 * How much to trust a street's speed. Most streets have no bus on them at any
 * moment, so Ripple fills them in, and the map has to show when it's guessing.
 */
export function confidence(p: Pick<SegmentProps, "observed" | "minutes_since_last_bus">): Confidence {
  if (!p.observed) return "estimated";
  if (p.minutes_since_last_bus === null || p.minutes_since_last_bus > FRESH_MIN) return "aging";
  return "measured";
}

export function confidenceText(p: Pick<SegmentProps, "observed" | "minutes_since_last_bus" | "n_buses">): string {
  const c = confidence(p);
  if (c === "estimated") return "Estimated from nearby streets. No bus has measured it recently.";
  const ago =
    p.minutes_since_last_bus === null ? "a while ago" : `${Math.round(p.minutes_since_last_bus)} min ago`;
  const buses = `${p.n_buses} bus${p.n_buses === 1 ? "" : "es"}`;
  return c === "measured" ? `Measured by ${buses}, last one ${ago}.` : `Last measured ${ago}, so it may be out of date.`;
}

/** "-6 mph" against usual, or null if unknown. */
export function mphBelowUsual(p: Pick<SegmentProps, "speed_mph" | "usual_mph">): number | null {
  if (p.speed_mph === null || p.usual_mph === null) return null;
  return Math.round(p.speed_mph - p.usual_mph);
}
