/** The Go transit engine (engine/). Places go in POST bodies, never in URLs. */

export const ENGINE_URL = process.env.NEXT_PUBLIC_RIPPLE_ENGINE_URL ?? "http://localhost:8090/v1";

export interface Place {
  lat: number;
  lon: number;
  name: string;
}
export interface NetStop extends Place {
  id: string;
}
export interface NetRoute {
  id: string;
  name: string;
  color: string;
  lines: [number, number][][];
}
export interface Network {
  service_date: string;
  midnight: number;
  routes: NetRoute[];
  stops: NetStop[];
  trips: number;
}
export interface Bus {
  vehicle: string;
  trip: string;
  route: string;
  headsign: string;
  lat: number;
  lon: number;
  delay_s: number | null;
  age_s: number;
  waiting?: boolean;
}
export interface Vehicles {
  now: number;
  feed_age_s: number;
  buses: Bus[];
  late_share?: number;
  median_delay_s?: number;
  check?: { buses: number; forecast_error_s: number; same_delay_error_s: number };
}
export interface Leg {
  route: string;
  headsign: string;
  trip: string;
  board: string;
  alight: string;
  scheduled: number;
  expected: number;
  arrive: number;
  live: boolean;
  miss_probability: number;
  walk_before_s: number;
  path: [number, number][];
  next_options: number[];
  next_option_routes: string[];
}
export interface Plan {
  legs: Leg[];
  transfers: number;
  walk_s: number;
  egress_s: number;
  arrive_low: number;
  arrive: number;
  arrive_high: number;
  worst_tenth: number;
  transfer_risk: number;
  stranded: number;
  extra_if_missed_s: number;
  leave_by: number;
  on_time?: number;
  best_for?: string[];
  why?: string;
  recommended?: boolean;
}
export interface PlanReply {
  now: number;
  feed_age_s: number;
  walk_only_s: number;
  plans: Plan[];
}
export interface ArriveByReply {
  reached: boolean;
  confidence: number;
  deadline: number;
  curve: { leave: number; on_time: number }[] | null;
  plan?: Plan;
  leave_by?: number;
}
export interface Reach {
  cells: [number, number, number][] | null;
  cell_m: number;
  area_km2: Record<string, number>;
  stops: Record<string, number>;
}
export interface Hit {
  trip: string;
  route: string;
  headsign: string;
  probability: number;
  added_s: number;
  lost: number;
  cause: "direct" | "same_bus" | "bus_ahead";
  depth: number;
  from_trip?: string;
  first?: number;
  path: [number, number, number, number][];
}
export interface Report {
  runs: number;
  service_date: string;
  affected_trips: number;
  likely_affected: number;
  lost_trips: number;
  added_bus_minutes: number;
  missed_connections: number;
  missed_connections_range: [number, number];
  missed_connections_usual: number;
  planned_connections: number;
  recovery_min: number;
  recovery_min_high: number;
  wait_before_s: number;
  wait_after_s: number;
  reach_stops_before: number;
  reach_stops_after: number;
  trips_recomputed: number;
  trips_total: number;
  hits: Hit[];
  pairs: { from: string; to: string; extra_missed: number }[];
  routes: { route: string; on_time_before: number; on_time_after: number; wait_before_s: number; wait_after_s: number }[];
  curve: { t: number; added_min: number; buses: number }[];
  assumptions: string[];
  on_time?: boolean;
  delay_s?: number;
  route?: string;
}
export interface Bunching {
  watched: number;
  gap_variation: number;
  pairs: {
    route: string;
    headsign: string;
    trip: string;
    planned_gap_s: number;
    gap_s: number;
    probability_15min: number;
    stop: string;
    bunched_now: boolean;
    suggested_hold_s: number;
  }[];
}
export interface Reliability {
  routes: {
    route: string;
    arrivals: number;
    on_time: number;
    median_delay_s: number;
    p90_delay_s: number;
    delay_now_s?: number;
    buses_now?: number;
    days: { date: string; on_time: number; n: number }[];
  }[];
}

export async function engine<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${ENGINE_URL}${path}`, {
      signal,
      ...(body === undefined
        ? {}
        : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new Error("The transit engine isn't running. Start it with `make engine`.");
  }
  const data: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const msg = data && typeof data === "object" && "error" in data ? String(data.error) : "The engine could not answer.";
    throw new Error(msg);
  }
  return data as T;
}

const ZONE = "America/Chicago";

/** Unix seconds for a wall-clock date and time in Austin, whatever zone the browser is in. */
export function austinUnix(date: string, time: string): number {
  const wall = Date.parse(`${date}T${time}:00Z`) / 1000;
  const offset = (unix: number) => {
    const p = austinParts(unix);
    return Date.parse(`${p.date}T${p.time}:00Z`) / 1000 - unix;
  };
  // twice: the first guess can fall on the other side of a clock change
  return wall - offset(wall - offset(wall));
}

export function austinParts(unix: number): { date: string; time: string } {
  const d = new Date(unix * 1000);
  return {
    date: d.toLocaleDateString("en-CA", { timeZone: ZONE }),
    time: d.toLocaleTimeString("en-GB", { timeZone: ZONE, hour: "2-digit", minute: "2-digit" }),
  };
}

export const clock = (unix: number) =>
  new Date(unix * 1000).toLocaleTimeString("en-US", { timeZone: ZONE, hour: "numeric", minute: "2-digit" });

export const day = (unix: number) =>
  new Date(unix * 1000).toLocaleDateString("en-US", { timeZone: ZONE, weekday: "short", month: "short", day: "numeric" });

/** Probabilities never read as certain: 400 simulated futures cannot show 100%. */
export function pct(p: number): string {
  if (p >= 0.995) return ">99%";
  if (p > 0 && p < 0.005) return "<1%";
  return `${Math.round(p * 100)}%`;
}

export function late(s: number | null): string {
  if (s === null) return "No schedule match";
  const m = Math.round(Math.abs(s) / 60);
  if (m < 1) return "On time";
  return s > 0 ? `${m} min late` : `${m} min early`;
}

export type LateBand = 0 | 1 | 2 | 3;
/** 0 on time, 1 over two minutes late, 2 over five, 3 over ten. */
export function band(s: number | null): LateBand {
  if (s === null || s < 120) return 0;
  return s < 300 ? 1 : s < 600 ? 2 : 3;
}

/** Where a simulated bus is at time t, and how much later than it would have been. */
export function along(path: Hit["path"], t: number): { lon: number; lat: number; added: number } | null {
  const [first, last] = [path[0], path[path.length - 1]];
  if (!first || !last || t < first[0] || t > last[0]) return null;
  let i = path.findIndex((p) => p[0] >= t);
  if (i < 1) i = Math.min(1, path.length - 1);
  const [a, b] = [path[Math.max(0, i - 1)] ?? first, path[i] ?? last];
  const f = b[0] > a[0] ? (t - a[0]) / (b[0] - a[0]) : 0;
  return { lon: a[1] + f * (b[1] - a[1]), lat: a[2] + f * (b[2] - a[2]), added: a[3] };
}

/** CapMetro repeats the route number inside the sign; the badge already shows it. */
export const sign = (route: string, headsign: string) => headsign.replace(new RegExp(`^${route}[ -]+`), "");
