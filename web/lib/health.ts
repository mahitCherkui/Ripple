import type { FeedHealth } from "./api-types";

/** "vehicle_positions" → "Vehicle positions"; a few feeds get friendlier names. */
const NAMES: Record<string, string> = {
  vehicle_positions: "Bus positions",
  trip_updates: "CapMetro predictions",
  incidents: "City crash reports",
  road_conditions: "Road sensors",
  weather: "Airport weather",
  gtfs_static: "Schedule",
};

export function feedName(feed: string): string {
  if (NAMES[feed]) return NAMES[feed];
  const t = feed.replace(/[_-]+/g, " ").trim();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

/** Share of expected polls that arrived in the last hour, 0 to 1 (capped). */
export function uptime(f: FeedHealth): number | null {
  if (f.polls_expected_last_hour <= 0) return null;
  return Math.min(1, f.snapshots_last_hour / f.polls_expected_last_hour);
}

export const STATUS_ORDER = { down: 0, late: 1, ok: 2 } as const;

/** Worst first, so problems are at the top. */
export function sortFeeds(feeds: FeedHealth[]): FeedHealth[] {
  return [...feeds].sort((a, b) => STATUS_ORDER[a.status] - STATUS_ORDER[b.status] || a.feed.localeCompare(b.feed));
}
