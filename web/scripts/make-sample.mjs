#!/usr/bin/env node
/**
 * Writes the made-up sample data in public/sample/, in the exact shapes the
 * pipeline exports (see lib/api-types.ts). It lets the site run with no pipeline.
 *
 * The scene is the plan's own example: a crash closes a lane on Guadalupe at
 * 5:10 PM and it's now 5:16 PM. Street lines are drawn by hand along real Austin
 * corridors and are only roughly placed. Stop IDs are fake (S1xxx). Every number
 * is invented, and the site labels the sample as such on every page.
 *
 * Seeded, so running it twice gives identical files.  Usage: npm run sample
 */
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const OUT = join(dirname(fileURLToPath(import.meta.url)), "..", "public", "sample");
const NOW = Date.parse("2026-12-17T23:16:00Z"); // 5:16 PM in Austin
const CRASH_AT = Date.parse("2026-12-17T23:10:00Z");

// ------------------------------------------------------------ seeded random
let seed = 20261217;
function rand() {
  // mulberry32
  seed |= 0;
  seed = (seed + 0x6d2b79f5) | 0;
  let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
}
const between = (a, b) => a + (b - a) * rand();
const pick = (xs) => xs[Math.floor(rand() * xs.length)];
const round = (x, d = 1) => Math.round(x * 10 ** d) / 10 ** d;
const iso = (ms) => new Date(Math.round(ms / 1000) * 1000).toISOString().replace(".000Z", "Z");
const atMin = (min) => iso(NOW + min * 60_000);

// ------------------------------------------------------------ geography
/** [lon, lat] corridors, hand-placed along real streets. Approximate. */
const STREETS = [
  { name: "Guadalupe St", route: "801", usual: 14, line: [[-97.7441, 30.2722], [-97.7426, 30.283], [-97.7418, 30.2875], [-97.7417, 30.294], [-97.7395, 30.3045], [-97.7362, 30.315]] },
  { name: "N Lamar Blvd", route: "1", usual: 22, line: [[-97.7527, 30.2686], [-97.7522, 30.278], [-97.751, 30.287], [-97.747, 30.299], [-97.744, 30.306], [-97.736, 30.318]] },
  { name: "Congress Ave", route: "1", usual: 15, line: [[-97.7461, 30.256], [-97.745, 30.262], [-97.7431, 30.2683], [-97.7404, 30.2735]] },
  { name: "S Congress Ave", route: "801", usual: 21, line: [[-97.751, 30.24], [-97.748, 30.248], [-97.7461, 30.256]] },
  { name: "Martin Luther King Jr Blvd", route: "18", usual: 20, line: [[-97.753, 30.283], [-97.74, 30.2818], [-97.73, 30.2808], [-97.718, 30.2795]] },
  { name: "Dean Keeton St", route: "3", usual: 17, line: [[-97.744, 30.2888], [-97.736, 30.288], [-97.728, 30.2875]] },
  { name: "Cesar Chavez St", route: "4", usual: 24, line: [[-97.753, 30.265], [-97.743, 30.2635], [-97.732, 30.261], [-97.72, 30.256]] },
  { name: "Riverside Dr", route: "20", usual: 23, line: [[-97.748, 30.26], [-97.74, 30.256], [-97.73, 30.249], [-97.72, 30.242]] },
  { name: "E 7th St", route: "4", usual: 18, line: [[-97.74, 30.2665], [-97.73, 30.264], [-97.715, 30.261]] },
  { name: "Red River St", route: "10", usual: 16, line: [[-97.736, 30.265], [-97.735, 30.275], [-97.733, 30.285]] },
  { name: "I-35 Frontage Rd", route: "10", usual: 27, line: [[-97.738, 30.256], [-97.735, 30.265], [-97.73, 30.276], [-97.725, 30.287], [-97.72, 30.298]] },
  { name: "W 45th St", route: "7", usual: 21, line: [[-97.75, 30.307], [-97.74, 30.3055], [-97.73, 30.304]] },
];

const CRASHES = [
  { id: "SAMPLE-0001", issue: "COLLISION", category: "crash", lon: -97.7419, lat: 30.2868, address: "Guadalupe St & W 24th St", published: CRASH_AT, severity: 0.62, reach: 900, delay: 1340, clear: [20, 38, 65] },
  { id: "SAMPLE-0002", issue: "Stalled Vehicle", category: "hazard", lon: -97.7452, lat: 30.3043, address: "N Lamar Blvd & W 38th St", published: NOW - 22 * 60_000, severity: 0.3, reach: 500, delay: 310, clear: [10, 22, 45] },
  { id: "SAMPLE-0003", issue: "TRAFFIC HAZARD", category: "hazard", lon: -97.7268, lat: 30.2812, address: "I-35 Svrd Nb & E MLK Jr Blvd", published: NOW - 4 * 60_000, severity: 0.15, reach: 350, delay: null, clear: null },
];

const R = 6_371_000;
const rad = Math.PI / 180;
function meters([lon1, lat1], [lon2, lat2]) {
  const dLat = (lat2 - lat1) * rad;
  const dLon = (lon2 - lon1) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}
const lerp = (a, b, t) => [round(a[0] + (b[0] - a[0]) * t, 6), round(a[1] + (b[1] - a[1]) * t, 6)];

/** Cuts a polyline into pieces of about `target` meters, the plan's 200–400 m segments. */
function cut(line, target = 320) {
  const pts = [line[0]];
  for (let i = 1; i < line.length; i++) {
    const a = line[i - 1];
    const b = line[i];
    const n = Math.max(1, Math.round(meters(a, b) / 80));
    for (let k = 1; k <= n; k++) pts.push(lerp(a, b, k / n));
  }
  const segs = [];
  let cur = [pts[0]];
  let len = 0;
  for (let i = 1; i < pts.length; i++) {
    len += meters(pts[i - 1], pts[i]);
    cur.push(pts[i]);
    if (len >= target || i === pts.length - 1) {
      segs.push({ coords: cur, length: len });
      cur = [pts[i]];
      len = 0;
    }
  }
  return segs;
}

const mid = (coords) => coords[Math.floor(coords.length / 2)];

/** How much a crash slows a point: worst at the crash, fading out to `reach` meters. */
function crashFactor(pt, minutesAhead = 0) {
  let f = 1;
  for (const c of CRASHES) {
    const d = meters(pt, [c.lon, c.lat]);
    if (d > c.reach) continue;
    // Effect fades as the crash is expected to clear.
    const clearing = c.clear ? Math.max(0, 1 - minutesAhead / (c.clear[1] * 1.6)) : 1;
    f *= 1 - c.severity * (1 - d / c.reach) * clearing;
  }
  return f;
}

// ------------------------------------------------------------ speeds + forecasts
const features = [];
const forecasts = [];
let segNo = 0;
for (const s of STREETS) {
  for (const seg of cut(s.line)) {
    segNo += 1;
    const id = `SEG${String(segNo).padStart(4, "0")}`;
    const m = mid(seg.coords);
    const usual = round(s.usual * between(0.88, 1.12));
    const rush = between(0.84, 1.03); // ordinary 5 PM wobble
    const f = crashFactor(m);
    const speed = round(Math.max(2, usual * rush * f));
    const nearCrash = f < 0.95;
    const observed = nearCrash || rand() < 0.62;
    const since = observed ? round(nearCrash ? between(0.5, 4) : between(1, 24), 0) : null;
    features.push({
      type: "Feature",
      geometry: { type: "LineString", coordinates: seg.coords },
      properties: {
        segment_id: id,
        route_id: s.route,
        name: s.name,
        speed_mph: speed,
        usual_mph: usual,
        n_buses: observed ? Math.max(1, Math.round(between(0.6, nearCrash ? 4 : 3))) : 0,
        minutes_since_last_bus: since,
        observed,
      },
    });
    forecasts.push({
      segment_id: id,
      issued_at: iso(NOW),
      horizons: [15, 30, 60].map((h) => {
        const midH = Math.max(2, usual * (rush + (1 - rush) * (h / 90)) * crashFactor(m, h));
        const spread = (observed ? 1.6 : 3.2) + (h / 60) * usual * 0.18;
        return { minutes: h, low: round(Math.max(1, midH - spread)), mid: round(midH), high: round(midH + spread * 0.8) };
      }),
    });
  }
}

// ------------------------------------------------------------ stops + arrivals
const STOP_SPOTS = [
  ["Guadalupe & 24th", 0, 0.37],
  ["Guadalupe & 21st", 0, 0.24],
  ["Guadalupe & 29th", 0, 0.52],
  ["Guadalupe & 38th", 0, 0.72],
  ["Guadalupe & 12th", 0, 0.05],
  ["N Lamar & 24th", 1, 0.37],
  ["N Lamar & 6th", 1, 0.02],
  ["N Lamar & 38th", 1, 0.72],
  ["Congress & 6th", 2, 0.55],
  ["Congress & 11th", 2, 0.9],
  ["S Congress & Oltorf", 3, 0.3],
  ["MLK & San Jacinto", 4, 0.48],
  ["MLK & Chicon", 4, 0.92],
  ["Dean Keeton & Speedway", 5, 0.4],
  ["Cesar Chavez & Trinity", 6, 0.38],
  ["Riverside & Congress", 7, 0.05],
  ["Riverside & Pleasant Valley", 7, 0.85],
  ["E 7th & Chicon", 8, 0.55],
  ["Red River & 15th", 9, 0.5],
  ["I-35 & Dean Keeton", 10, 0.72],
  ["45th & Duval", 11, 0.62],
];

function pointAlong(line, t) {
  const lens = [];
  let total = 0;
  for (let i = 1; i < line.length; i++) {
    const l = meters(line[i - 1], line[i]);
    lens.push(l);
    total += l;
  }
  let want = total * t;
  for (let i = 1; i < line.length; i++) {
    if (want <= lens[i - 1]) return lerp(line[i - 1], line[i], want / lens[i - 1]);
    want -= lens[i - 1];
  }
  return line[line.length - 1];
}

const HEADSIGNS = {
  801: ["Tech Ridge", "Southpark Meadows"],
  1: ["North Lamar Transit Center", "Downtown"],
  18: ["MLK Station", "UT"],
  3: ["Burnet", "East Campus"],
  4: ["Montopolis", "Downtown"],
  20: ["Airport", "Downtown"],
  10: ["Red River North", "South First"],
  7: ["Duval", "Pleasant Valley"],
};

const stops = [];
const arrivalsByStop = {};
STOP_SPOTS.forEach(([name, si, t], i) => {
  const street = STREETS[si];
  const [lon, lat] = pointAlong(street.line, t);
  const stop_id = `S${1001 + i}`;
  stops.push({ stop_id, stop_name: name, lat: round(lat, 6), lon: round(lon, 6) });

  const crashNear = CRASHES.find((c) => c.delay && meters([lon, lat], [c.lon, c.lat]) < 2600 && c.severity > 0.25);
  const routes = [street.route, ...(si === 0 ? ["803"] : []), ...(si === 4 ? ["335"] : [])];
  const arrivals = [];
  for (const route of routes) {
    const headway = route === "801" || route === "803" ? 12 : pick([15, 20, 30]);
    let sched = between(-3, headway - 3);
    let k = 0;
    while (sched < 50) {
      k += 1;
      const base = between(-1.2, 3.5); // ordinary lateness
      // Buses that still have to pass the crash get stuck behind it.
      const hit = crashNear && rand() < 0.75 && sched < 40 ? crashNear.severity * between(13, 19) : 0;
      const actual = sched + base + hit;
      const eta = Math.max(0.5, actual);
      const half = 1 + eta * 0.07 + hit * 0.22;
      const ripple = { predicted: atMin(actual), low: atMin(actual - half * 0.8), high: atMin(actual + half) };
      // CapMetro's estimate tracks schedule adherence, so it's slow to see a fresh crash.
      const capmetro = atMin(sched + base + hit * 0.25 + between(-0.6, 0.6));
      const hasCapmetro = rand() < 0.96;
      // Like the real exporter: with no CapMetro estimate, only the physics model runs, and it gives no range.
      const model = hasCapmetro ? "trained" : "physics";
      arrivals.push({
        trip_id: `T${route}-${stop_id}-${k}`,
        route_id: route,
        stop_id,
        headsign: pick(HEADSIGNS[route] ?? ["Downtown", "Northbound"]),
        scheduled: atMin(sched),
        ripple: rand() < 0.94 ? (model === "physics" ? { predicted: ripple.predicted, low: null, high: null } : ripple) : null,
        capmetro_predicted: hasCapmetro ? capmetro : null,
        model,
        crash_ahead: hit ? { incident_id: crashNear.id, extra_min: Math.round(hit) } : null,
        ...(hit && si === 0 && k === 1
          ? { suggestion: { route_id: "1", stop_id: "S1006", stop_name: "N Lamar & 24th", walk_m: 820, saves_min: Math.max(3, Math.round(hit * 0.5)) } }
          : {}),
      });
      sched += headway * between(0.9, 1.1);
    }
  }
  arrivalsByStop[stop_id] = {
    stop_id,
    stop_name: name,
    generated_at: iso(NOW),
    // One stop shows what happens when the bus feed is late.
    data_age_s: name === "Riverside & Pleasant Valley" ? 214 : Math.round(between(6, 40)),
    data_late: name === "Riverside & Pleasant Valley",
    arrivals,
  };
});

// ------------------------------------------------------------ incidents
const incidents = {
  generated_at: iso(NOW),
  incidents: CRASHES.map((c) => ({
    incident_id: c.id,
    issue: c.issue,
    category: c.category,
    lat: c.lat,
    lon: c.lon,
    address: c.address,
    published: iso(c.published),
    status: "ACTIVE",
    expected_clear: c.clear ? { low_min: c.clear[0], median_min: c.clear[1], high_min: c.clear[2] } : null,
    rider_delay_min: c.delay,
  })),
};

// ------------------------------------------------------------ scoreboard
const days = [];
for (let d = 28; d >= 1; d--) {
  const date = new Date(Date.parse("2026-12-17T12:00:00Z") - d * 86_400_000);
  const weekend = [0, 6].includes(date.getUTCDay());
  const crashy = rand() < 0.3;
  const capmetro = between(92, 128) + (crashy ? between(15, 35) : 0) - (weekend ? 12 : 0);
  // Ripple helps most on crash days, and loses on some ordinary ones.
  const ripple = capmetro * (crashy ? between(0.72, 0.86) : between(0.86, 1.08));
  days.push({
    date: date.toISOString().slice(0, 10),
    n: Math.round(weekend ? between(1400, 2100) : between(3800, 5200)),
    capmetro_mae_s: round(capmetro, 0),
    ripple_mae_s: round(ripple, 0),
    coverage_80: round(between(0.74, 0.86), 3),
  });
}
const scoreboard = {
  generated_at: iso(NOW),
  by_horizon: [
    { horizon_min: 5, n: 41210, capmetro_mae_s: 64, ripple_mae_s: 58, capmetro_bias_s: -22, coverage_80: 0.812, physics_mae_s: 71 },
    { horizon_min: 10, n: 38870, capmetro_mae_s: 103, ripple_mae_s: 89, capmetro_bias_s: -41, coverage_80: 0.797, physics_mae_s: 112 },
    { horizon_min: 20, n: 31455, capmetro_mae_s: 172, ripple_mae_s: 149, capmetro_bias_s: -74, coverage_80: 0.776, physics_mae_s: 181 },
  ],
  days,
  coverage_80: 0.794,
  test_period_from: iso(Date.parse("2026-11-19T06:00:00Z")),
  by_condition: [
    { condition: "normal", n: 104320, capmetro_mae_s: 101, ripple_mae_s: 96 },
    { condition: "crash", n: 7215, capmetro_mae_s: 241, ripple_mae_s: 168 },
  ],
  note: "Sample data made up for the website. These are not results.",
};

// ------------------------------------------------------------ write
rmSync(OUT, { recursive: true, force: true });
const write = (rel, data) => {
  const p = join(OUT, rel);
  mkdirSync(dirname(p), { recursive: true });
  writeFileSync(p, JSON.stringify(data) + "\n");
};
write("stops.json", stops);
for (const [id, body] of Object.entries(arrivalsByStop)) write(`arrivals/${id}.json`, body);
write("incidents.json", incidents);
write("speeds.geojson", { type: "FeatureCollection", features });
for (const f of forecasts) write(`forecast/${f.segment_id}.json`, f);
write("scoreboard.json", scoreboard);
const feed = (feed, interval_s, got, status, age, gap) => ({
  feed,
  interval_s,
  last_snapshot_age_s: age,
  snapshots_last_hour: got,
  polls_expected_last_hour: Math.round(3600 / interval_s),
  longest_gap_last_hour_s: gap,
  total_snapshots: Math.round(got * 30 + between(0, 50)),
  status,
});
// Past crashes, measured the way the pipeline does (synthetic control), in bus-minutes.
const past = (id, issue, address, hoursAgo, durMin, lost, lo, hi, segs) => ({
  incident_id: id,
  issue,
  address,
  start: iso(NOW - hoursAgo * 3_600_000),
  end: iso(NOW - hoursAgo * 3_600_000 + durMin * 60_000),
  segments_near: segs + 2,
  status: "measured",
  bus_minutes_lost: lost,
  range: [lo, hi],
  segments: Array.from({ length: segs }, (_, k) => ({
    segment_id: `SEG${String(10 + k).padStart(4, "0")}`,
    bus_minutes_lost: round(lost / segs, 1),
    mean_gap_mph: round(between(-6, -1.5)),
    pre_fit_rmse_mph: round(between(0.8, 2.2)),
    donors: Math.round(between(6, 14)),
  })),
});
write("crash_impact.json", {
  data_span_utc: [iso(NOW - 26 * 3_600_000), iso(NOW)],
  incidents_seen: 11,
  measured: 4,
  method: "synthetic control, donors at least 1 mile away",
  ranking_by_bus_minutes_lost: [
    past("SAMPLE-0907", "COLLISION", "N Lamar Blvd & W 29th St", 20, 48, 412.5, 236.1, 588.0, 4),
    past("SAMPLE-0911", "Crash Urgent", "E Riverside Dr & S Pleasant Valley Rd", 7, 35, 188.2, 61.4, 301.9, 3),
    past("SAMPLE-0902", "COLLISION", "Guadalupe St & W MLK Jr Blvd", 23, 22, 96.0, 18.3, 170.8, 2),
    past("SAMPLE-0915", "Stalled Vehicle", "Congress Ave & E 11th St", 3, 18, 31.7, -22.5, 84.1, 2),
  ],
  not_measured: [
    ...["not_enough_data_before", "not_enough_data_before", "no_bus_segments_near", "still_active", "still_active", "still_active", "no_donors"].map(
      (status, k) => ({
        incident_id: `SAMPLE-09${20 + k}`,
        issue: "COLLISION",
        address: "Austin",
        start: iso(NOW - (k + 1) * 3_600_000),
        end: status === "still_active" ? null : iso(NOW - k * 3_600_000),
        segments_near: status === "no_bus_segments_near" ? 0 : 2,
        status,
      }),
    ),
  ],
});
write("health.json", {
  generated_at: iso(NOW),
  overall: "degraded",
  feeds: [
    feed("vehicle_positions", 15, 238, "ok", 9, 31),
    feed("trip_updates", 60, 60, "ok", 22, 61),
    feed("incidents", 300, 12, "ok", 140, 301),
    feed("road_conditions", 300, 9, "late", 1260, 1500),
    feed("weather", 600, 6, "ok", 310, 602),
  ],
  models: [
    { model: "arrival_trained", age_h: 1.4 },
    { model: "crash_duration", age_h: 1.4 },
    { model: "speed_forecast", age_h: 1.4 },
  ],
});
console.log(`sample: ${stops.length} stops, ${features.length} segments, ${incidents.incidents.length} incidents, ${days.length} days → ${OUT}`);
