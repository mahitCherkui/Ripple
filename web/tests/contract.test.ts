/**
 * Checks data files against the contract in lib/api-types.ts: always the
 * committed sample, and a real export too when `npm run sync-data` has put one
 * in public/data/v1. If the pipeline's exporter drifts, this fails first.
 */
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const PUBLIC = join(__dirname, "..", "public");
const SOURCES = [join(PUBLIC, "sample"), join(PUBLIC, "data", "v1")].filter((d) => existsSync(join(d, "stops.json")));

const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

type Check = (v: unknown, path: string) => string[];
const str: Check = (v, p) => (typeof v === "string" ? [] : [`${p}: expected string, got ${JSON.stringify(v)}`]);
const num: Check = (v, p) => (typeof v === "number" && Number.isFinite(v) ? [] : [`${p}: expected number, got ${JSON.stringify(v)}`]);
const bool: Check = (v, p) => (typeof v === "boolean" ? [] : [`${p}: expected boolean`]);
const iso: Check = (v, p) => (typeof v === "string" && ISO.test(v) ? [] : [`${p}: expected ISO-8601 UTC time, got ${JSON.stringify(v)}`]);
const date: Check = (v, p) => (typeof v === "string" && DATE.test(v) ? [] : [`${p}: expected YYYY-MM-DD`]);
const nullable = (c: Check): Check => (v, p) => (v === null ? [] : c(v, p));
const optional = (c: Check): Check => (v, p) => (v === undefined ? [] : c(v, p));
const oneOf = (...xs: unknown[]): Check => (v, p) => (xs.includes(v) ? [] : [`${p}: expected one of ${JSON.stringify(xs)}`]);
const arr = (c: Check): Check => (v, p) =>
  Array.isArray(v) ? v.flatMap((x, i) => c(x, `${p}[${i}]`)) : [`${p}: expected array`];
const obj = (shape: Record<string, Check>): Check => (v, p) => {
  if (!v || typeof v !== "object" || Array.isArray(v)) return [`${p}: expected object`];
  const o = v as Record<string, unknown>;
  return Object.entries(shape).flatMap(([k, c]) => c(o[k], `${p}.${k}`));
};

const stop = obj({ stop_id: str, stop_name: str, lat: num, lon: num });
const arrival = obj({
  trip_id: str,
  route_id: str,
  stop_id: str,
  headsign: str,
  scheduled: iso,
  ripple: nullable(obj({ predicted: iso, low: nullable(iso), high: nullable(iso) })),
  capmetro_predicted: nullable(iso),
  crash_ahead: nullable(obj({ incident_id: str, extra_min: nullable(num) })),
  suggestion: optional(nullable(obj({ route_id: str, stop_id: str, stop_name: str, walk_m: num, saves_min: num }))),
  model: optional(oneOf("trained", "physics")),
});
const arrivals = obj({
  stop_id: str,
  stop_name: str,
  generated_at: iso,
  data_age_s: num,
  data_late: optional(bool),
  arrivals: arr(arrival),
});
const incidents = obj({
  generated_at: iso,
  incidents: arr(
    obj({
      incident_id: str,
      issue: str,
      category: str,
      lat: num,
      lon: num,
      address: str,
      published: iso,
      status: str,
      expected_clear: nullable(obj({ median_min: num, low_min: num, high_min: num })),
      rider_delay_min: nullable(num),
    }),
  ),
});
const coord: Check = (v, p) => (Array.isArray(v) && v.length >= 2 && v.every((x) => typeof x === "number") ? [] : [`${p}: expected [lon, lat]`]);
const speeds = obj({
  type: oneOf("FeatureCollection"),
  features: arr(
    obj({
      type: oneOf("Feature"),
      geometry: obj({ type: oneOf("LineString"), coordinates: arr(coord) }),
      properties: obj({
        segment_id: str,
        route_id: str,
        name: optional(str),
        speed_mph: nullable(num),
        usual_mph: nullable(num),
        n_buses: num,
        minutes_since_last_bus: nullable(num),
        observed: bool,
      }),
    }),
  ),
});
const forecast = obj({
  segment_id: str,
  issued_at: iso,
  model: optional(str),
  horizons: arr(obj({ minutes: oneOf(15, 30, 60), low: num, mid: num, high: num })),
});
const scoreboard = obj({
  generated_at: iso,
  by_horizon: arr(
    obj({
      horizon_min: num,
      n: num,
      capmetro_mae_s: num,
      ripple_mae_s: nullable(num),
      capmetro_bias_s: num,
      coverage_80: optional(nullable(num)),
      physics_mae_s: optional(nullable(num)),
    }),
  ),
  days: arr(obj({ date, n: num, capmetro_mae_s: num, ripple_mae_s: nullable(num), coverage_80: optional(nullable(num)) })),
  coverage_80: nullable(num),
  note: str,
  test_period_from: optional(nullable(iso)),
  by_condition: optional(arr(obj({ condition: oneOf("normal", "crash"), n: num, capmetro_mae_s: num, ripple_mae_s: nullable(num) }))),
});

const health = obj({
  generated_at: iso,
  overall: oneOf("ok", "degraded"),
  feeds: arr(
    obj({
      feed: str,
      interval_s: num,
      last_snapshot_age_s: nullable(num),
      snapshots_last_hour: num,
      polls_expected_last_hour: num,
      longest_gap_last_hour_s: nullable(num),
      total_snapshots: num,
      status: oneOf("ok", "late", "down"),
    }),
  ),
  models: arr(obj({ model: str, age_h: nullable(num) })),
});

const impactBase = { incident_id: str, issue: str, address: str, start: iso, end: nullable(iso), segments_near: num };
const crashImpact = obj({
  data_span_utc: arr(iso),
  incidents_seen: num,
  measured: num,
  method: str,
  ranking_by_bus_minutes_lost: arr(
    obj({
      ...impactBase,
      status: oneOf("measured"),
      bus_minutes_lost: num,
      range: arr(num),
      segments: arr(obj({ segment_id: str, bus_minutes_lost: num, mean_gap_mph: num, pre_fit_rmse_mph: num, donors: num })),
    }),
  ),
  not_measured: arr(obj({ ...impactBase, status: str })),
});

const read = (p: string): unknown => JSON.parse(readFileSync(p, "utf8"));
const files = (dir: string) => (existsSync(dir) ? readdirSync(dir).filter((f) => f.endsWith(".json")) : []);

describe.each(SOURCES)("data in %s", (dir) => {
  it("stops.json", () => expect(arr(stop)(read(join(dir, "stops.json")), "stops")).toEqual([]));
  it("incidents.json", () => expect(incidents(read(join(dir, "incidents.json")), "incidents")).toEqual([]));
  it("speeds.geojson", () => expect(speeds(read(join(dir, "speeds.geojson")), "speeds")).toEqual([]));
  it.runIf(existsSync(join(dir, "health.json")))("health.json (optional)", () =>
    expect(health(read(join(dir, "health.json")), "health")).toEqual([]));
  it.runIf(existsSync(join(dir, "crash_impact.json")))("crash_impact.json (optional)", () =>
    expect(crashImpact(read(join(dir, "crash_impact.json")), "crash_impact")).toEqual([]));
  it("scoreboard.json", () => expect(scoreboard(read(join(dir, "scoreboard.json")), "scoreboard")).toEqual([]));

  it("arrivals/*.json", () => {
    const errs = files(join(dir, "arrivals")).flatMap((f) => arrivals(read(join(dir, "arrivals", f)), f));
    expect(errs.slice(0, 10)).toEqual([]);
  });

  it("forecast/*.json", () => {
    const errs = files(join(dir, "forecast")).flatMap((f) => forecast(read(join(dir, "forecast", f)), f));
    expect(errs.slice(0, 10)).toEqual([]);
  });

  // A real export can point at a crash that has just cleared, so only the sample must link up.
  it.runIf(dir.endsWith("sample"))("links up: every crash_ahead names a known incident", () => {
    const ids = new Set(
      (read(join(dir, "incidents.json")) as { incidents: { incident_id: string }[] }).incidents.map((i) => i.incident_id),
    );
    const dangling = files(join(dir, "arrivals")).flatMap((f) =>
      (read(join(dir, "arrivals", f)) as { arrivals: { crash_ahead: { incident_id: string } | null }[] }).arrivals
        .filter((a) => a.crash_ahead && !ids.has(a.crash_ahead.incident_id))
        .map((a) => `${f}: ${a.crash_ahead!.incident_id}`),
    );
    expect(dangling).toEqual([]);
  });
});

it("the committed sample is present", () => {
  expect(SOURCES[0]).toBe(join(PUBLIC, "sample"));
});
