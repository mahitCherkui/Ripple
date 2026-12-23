"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { LateLegend } from "@/components/EngineMap";
import { PlacePicker } from "@/components/PlacePicker";
import { along, austinParts, austinUnix, band, clock, engine, pct, type Report } from "@/lib/engine";
import { useNetwork } from "@/lib/useNetwork";

const EngineMap = dynamic(() => import("@/components/EngineMap"), { ssr: false });

interface Kind {
  name: string;
  route?: boolean;
  place?: "needed" | "optional";
  value?: { label: string; min: number; max: number; step: number; start: number; unit: string; scale?: number };
}
const KINDS: Record<string, Kind> = {
  late_bus: { name: "A bus runs late", route: true, value: { label: "Minutes late", min: 5, max: 60, step: 5, start: 15, unit: "min", scale: 60 } },
  breakdown: { name: "A bus breaks down", route: true },
  route_cancelled: { name: "A route is cancelled", route: true },
  reduced_service: { name: "A route runs less often", route: true, value: { label: "Drop one trip in every", min: 2, max: 6, step: 1, start: 2, unit: "trips" } },
  extra_buses: { name: "Extra buses on a route", route: true, value: { label: "Extra trips", min: 1, max: 12, step: 1, start: 4, unit: "trips" } },
  stop_closure: { name: "Stops are closed", place: "needed" },
  road_closure: { name: "Roads are closed", place: "needed", value: { label: "Detour adds", min: 1, max: 20, step: 1, start: 5, unit: "min", scale: 60 } },
  traffic: { name: "Heavy traffic", place: "optional", value: { label: "Trips take", min: 1.1, max: 2.5, step: 0.1, start: 1.5, unit: "× as long" } },
  demand: { name: "More riders", place: "optional", value: { label: "Riders", min: 1.5, max: 5, step: 0.5, start: 3, unit: "× usual" } },
};
interface Item {
  id: number;
  kind: string;
  route: string;
  value: number;
  hours: number;
  time: string;
  radius: number;
  spot: { lat: number; lon: number } | null;
}
const DOWNTOWN = { lat: 30.2672, lon: -97.7431 };
const STADIUM = { lat: 30.2836, lon: -97.7325 };
const item = (kind: string, more: Partial<Item> = {}): Item => ({ id: Math.random(), kind, route: "801", value: KINDS[kind]?.value?.start ?? 0, hours: 2, time: "08:00", radius: 600, spot: null, ...more });
const PRESETS: [string, () => Item[]][] = [
  ["Rush-hour breakdown", () => [item("breakdown", { time: "07:45" })]],
  ["Game day", () => [item("demand", { spot: STADIUM, radius: 1500, time: "16:00", hours: 4 }), item("traffic", { spot: STADIUM, radius: 2000, time: "16:00", hours: 4, value: 1.6 })]],
  ["Downtown closure", () => [item("road_closure", { spot: DOWNTOWN, radius: 500, time: "08:00", hours: 6 })]],
  ["Ice storm", () => [item("traffic", { value: 1.7, time: "06:00", hours: 6 })]],
];
const PLANS = [
  { key: "none", name: "No response", spare: false, hold: false },
  { key: "spare", name: "Spare bus after 20 min", spare: true, hold: false },
  { key: "hold", name: "Hold buses that bunch up", spare: false, hold: true },
] as const;

const signed = (n: number, unit = "") => `${n > 0 ? "+" : ""}${Math.round(n).toLocaleString()}${unit}`;

function Curve({ rep, t, onT }: { rep: Report; t: number; onT: (t: number) => void }) {
  const [first, last] = [rep.curve[0], rep.curve[rep.curve.length - 1]];
  if (!first || !last || rep.curve.length < 3) return null;
  const W = 640, H = 120, top = Math.max(...rep.curve.map((c) => c.added_min), 1);
  const x = (v: number) => 44 + ((v - first.t) / (last.t - first.t)) * (W - 54);
  const y = (v: number) => 94 - (v / top) * 80;
  const line = rep.curve.map((c) => `${x(c.t).toFixed(1)},${y(c.added_min).toFixed(1)}`).join(" ");
  return (
    <figure style={{ margin: 0 }}>
      <figcaption className="small"><b>Extra delay on the road, in bus-minutes</b></figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} style={{ width: "100%", cursor: "pointer" }} role="img" aria-label={`Peaks at ${Math.round(top)} bus-minutes`}
        onClick={(e) => { const b = e.currentTarget.getBoundingClientRect(); onT(first.t + Math.max(0, Math.min(1, (((e.clientX - b.left) / b.width) * W - 44) / (W - 54))) * (last.t - first.t)); }}>
        {[0, top].map((v) => <g key={v}><line x1={44} x2={W - 10} y1={y(v)} y2={y(v)} stroke="var(--grid)" /><text x={38} y={y(v) + 4} fontSize="11" textAnchor="end" fill="var(--ink-2)">{Math.round(v)}</text></g>)}
        <polygon points={`${x(first.t)},${y(0)} ${line} ${x(last.t)},${y(0)}`} fill="var(--ripple-soft)" />
        <polyline points={line} fill="none" stroke="var(--ripple)" strokeWidth="2" />
        {t >= first.t && t <= last.t && <line x1={x(t)} x2={x(t)} y1={10} y2={94} stroke="var(--ink)" strokeWidth="1.5" />}
        <text x={44} y={112} fontSize="11" fill="var(--ink-2)">{clock(first.t)}</text>
        <text x={W - 10} y={112} fontSize="11" textAnchor="end" fill="var(--ink-2)">{clock(last.t)}</text>
      </svg>
    </figure>
  );
}

export default function SimulatePage() {
  const { net, error: netError } = useNetwork();
  const [date, setDate] = useState("");
  const [items, setItems] = useState<Item[]>(() => [item("breakdown", { id: 1, time: "07:45" })]);
  const [seed, setSeed] = useState(42);
  const [reps, setReps] = useState<Record<string, Report> | null>(null);
  const [plan, setPlan] = useState<string>("none");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [t, setT] = useState(0);
  const [play, setPlay] = useState(false);
  const [speed, setSpeed] = useState(300);
  const mapBox = useRef<HTMLDivElement>(null);
  const [placing, setPlacing] = useState<number | null>(null);

  useEffect(() => {
    const id = setTimeout(() => setDate(austinParts(Date.now() / 1000 + 12 * 3600).date), 0);
    return () => clearTimeout(id);
  }, []);

  const set = (id: number, more: Partial<Item>) => setItems((xs) => xs.map((x) => (x.id === id ? { ...x, ...more } : x)));
  const missing = items.some((i) => KINDS[i.kind]?.place === "needed" && !i.spot);

  const run = async () => {
    setBusy(true);
    setError(null);
    setPlay(false);
    try {
      const at = austinUnix(date, "12:00");
      const events = items.map((i) => {
        const k = KINDS[i.kind]!;
        const from = austinUnix(date, i.time);
        const once = i.kind === "breakdown" || i.kind === "late_bus";
        return { kind: i.kind, from, ...(once ? {} : { to: from + i.hours * 3600 }), ...(k.route ? { route: i.route } : {}),
          ...(k.place && i.spot ? { ...i.spot, radius_m: i.radius } : {}), ...(k.value ? { value: i.value * (k.value.scale ?? 1) } : {}) };
      });
      const start = Math.min(...events.map((e) => e.from));
      const got = await Promise.all(PLANS.map((p) => engine<Report>("/scenario", { at, seed, runs: 32, events: [
        ...events,
        ...(p.spare ? [{ kind: "standby_bus", from: start, value: 1200 }] : []),
        ...(p.hold ? [{ kind: "hold", from: start, to: start + 3 * 3600, value: 0.6 }] : []),
      ] })));
      setReps(Object.fromEntries(PLANS.map((p, i) => [p.key, got[i]!])));
      setPlan("none");
      setT(start);
      setPlay(!window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    } catch (e) {
      setError((e as Error).message);
      setReps(null);
    } finally {
      setBusy(false);
    }
  };

  const rep = reps?.[plan];
  const span = useMemo(() => {
    const ts = (rep?.hits ?? []).flatMap((h) => [h.path[0]?.[0], h.path[h.path.length - 1]?.[0]]).filter((x) => x !== undefined);
    return ts.length ? { from: Math.min(...ts), to: Math.max(...ts) } : null;
  }, [rep]);

  useEffect(() => {
    if (!play || !span) return;
    const id = setInterval(() => setT((x) => {
      if (x >= span.to) {
        setPlay(false);
        return span.to;
      }
      return x + speed / 12;
    }), 1000 / 12);
    return () => clearInterval(id);
  }, [play, speed, span]);

  const dots = useMemo(() => (rep?.hits ?? []).flatMap((h) => {
    const p = along(h.path, t);
    return p ? [{ id: h.trip, lon: p.lon, lat: p.lat, band: band(p.added), gone: p.added < 0 && h.lost > 0 }] : [];
  }), [rep, t]);

  const place = useCallback((lon: number, lat: number) => {
    if (placing === null) return;
    setItems((xs) => xs.map((x) => (x.id === placing ? { ...x, spot: { lon, lat } } : x)));
    setPlacing(null);
  }, [placing]);
  const spot = items.find((i) => i.spot);
  const circle = useMemo(() => (spot?.spot ? { ...spot.spot, radius: spot.radius } : null), [spot]);
  const chain = (rep?.hits ?? []).filter((h) => h.depth > 0).length;

  return (
    <div className="page">
      <div className="page-head">
        <h1>Simulate</h1>
        <p className="muted">Break something in the bus network and watch the delay spread. The same settings and seed always give the same answer.</p>
      </div>
      {(netError ?? error) && <div className="error-box" role="alert">{netError ?? error}</div>}
      <div className="lab">
        <section className="lab-side" aria-label="Build a scenario">
          <form className="card card-pad controls" onSubmit={(e) => { e.preventDefault(); run(); }}>
            <div className="row">{PRESETS.map(([n, make]) => <button key={n} type="button" className="btn" onClick={() => { setItems(make()); setReps(null); }}>{n}</button>)}</div>
            <div className="row">
              <input type="date" aria-label="Day to simulate" value={date} onChange={(e) => setDate(e.target.value)} required />
              <input type="number" aria-label="Seed" title="Seed: another number gives another set of random days" min={1} max={99999} value={seed} onChange={(e) => setSeed(Number(e.target.value))} />
            </div>
            {items.map((i) => {
              const k = KINDS[i.kind]!;
              return (
                <fieldset key={i.id} className="event">
                  <legend className="visually-hidden">{k.name}</legend>
                  <div className="row">
                    <select aria-label="What happens" value={i.kind} onChange={(e) => set(i.id, { kind: e.target.value, value: KINDS[e.target.value]?.value?.start ?? 0, spot: null })}>
                      {Object.entries(KINDS).map(([v, x]) => <option key={v} value={v}>{x.name}</option>)}
                    </select>
                    {items.length > 1 && <button type="button" className="btn btn-quiet" onClick={() => setItems(items.filter((x) => x.id !== i.id))}>Remove</button>}
                  </div>
                  <div className="row">
                    {k.route && <select aria-label="Route" value={i.route} onChange={(e) => set(i.id, { route: e.target.value })}>{(net?.routes ?? [{ id: i.route, name: "" }]).map((r) => <option key={r.id} value={r.id}>Route {r.id}</option>)}</select>}
                    <input type="time" aria-label="Starts at" value={i.time} onChange={(e) => set(i.id, { time: e.target.value })} required />
                    {i.kind !== "breakdown" && i.kind !== "late_bus" && <select aria-label="Lasts" value={i.hours} onChange={(e) => set(i.id, { hours: Number(e.target.value) })}>{[1, 2, 4, 6, 12].map((h) => <option key={h} value={h}>{h} h</option>)}</select>}
                  </div>
                  {k.value && <label className="slider"><span>{k.value.label} <b>{i.value} {k.value.unit}</b></span><input type="range" min={k.value.min} max={k.value.max} step={k.value.step} value={i.value} onChange={(e) => set(i.id, { value: Number(e.target.value) })} /></label>}
                  {k.place && (
                    <div className="row">
                      <button type="button" className="btn" aria-pressed={placing === i.id} onClick={() => { setPlacing(placing === i.id ? null : i.id); if (placing !== i.id && window.innerWidth <= 860) mapBox.current?.scrollIntoView({ block: "center" }); }}>{placing === i.id ? "Click the map" : i.spot ? "Move the area" : k.place === "needed" ? "Choose where" : "Limit to an area"}</button>
                      {i.spot && <select aria-label="Area size" value={i.radius} onChange={(e) => set(i.id, { radius: Number(e.target.value) })}>{[300, 500, 600, 1000, 1500, 2000, 4000].map((r) => <option key={r} value={r}>{r < 1000 ? `${r} m` : `${r / 1000} km`} around</option>)}</select>}
                    </div>
                  )}
                  {placing === i.id && <PlacePicker label="Or centre it on a stop" value={null} stops={net?.stops ?? []} active onActivate={() => undefined} onChange={(p) => p && place(p.lon, p.lat)} />}
                </fieldset>
              );
            })}
            {items.length < 4 && <button type="button" className="btn btn-quiet" onClick={() => setItems([...items, item("traffic")])}>Add another event</button>}
            <button className="btn btn-main" disabled={busy || !date || missing}>{busy ? "Simulating…" : missing ? "Choose where first" : "Run simulation"}</button>
          </form>

          {rep && (
            <div className="card card-pad" aria-live="polite">
              <p><span className="kind kind-simulated">Simulated</span> <span className="small muted">{rep.runs} futures against the same days undisturbed</span></p>
              <dl className="facts">
                <div><dt>Trips likely affected</dt><dd>{rep.likely_affected} of {rep.trips_total.toLocaleString()}</dd></div>
                <div><dt>Trips lost</dt><dd>{Math.round(rep.lost_trips)}</dd></div>
                <div><dt>Extra missed connections</dt><dd>{signed(rep.missed_connections)}</dd></div>
                <div><dt>Time to recover</dt><dd>{rep.recovery_min >= 90 ? `${(rep.recovery_min / 60).toFixed(1)} h` : `${rep.recovery_min} min`}</dd></div>
                <div><dt>Average wait on affected routes</dt><dd>{signed(rep.wait_after_s - rep.wait_before_s, " s")}</dd></div>
                <div><dt>Stops within 45 min of hubs</dt><dd>{signed(rep.reach_stops_after - rep.reach_stops_before)}</dd></div>
              </dl>
              <button type="button" className="btn small-only" onClick={() => mapBox.current?.scrollIntoView({ block: "start" })}>Watch it on the map</button>
              <p className="small">{chain > 0 ? `${chain} of these trips were never hit directly. They were late or lost because of the bus that was due to run them.` : "The delay did not spread past the trips it hit directly."}</p>
            </div>
          )}
          {reps && (
            <div className="card card-pad">
              <h2 className="section-title" style={{ marginTop: 0 }}>What would help?</h2>
              <div className="table-scroll">
                <table className="data">
                  <thead><tr><th>Response</th><th className="num">Missed connections</th><th className="num">Wait</th></tr></thead>
                  <tbody>{PLANS.map((p) => { const r = reps[p.key]!; return (
                    <tr key={p.key}><td><button type="button" className="btn btn-quiet" aria-pressed={plan === p.key} onClick={() => setPlan(p.key)}>{p.name}</button></td><td className="num">{signed(r.missed_connections)}</td><td className="num">{signed(r.wait_after_s - r.wait_before_s, " s")}</td></tr>
                  ); })}</tbody>
                </table>
              </div>
              <p className="tiny muted">Pick one to see it on the map. These are simulated options, not instructions to operators.</p>
            </div>
          )}
          {rep && rep.routes.length > 0 && (
            <details className="card card-pad">
              <summary>Routes and connections hit hardest</summary>
              <div className="table-scroll">
                <table className="data">
                  <thead><tr><th>Route</th><th className="num">On time before</th><th className="num">After</th></tr></thead>
                  <tbody>{rep.routes.slice(0, 8).map((r) => <tr key={r.route}><td><b className="route-badge">{r.route}</b></td><td className="num">{pct(r.on_time_before)}</td><td className="num">{pct(r.on_time_after)}</td></tr>)}</tbody>
                </table>
              </div>
              <ul className="small">{rep.pairs.slice(0, 6).map((p) => <li key={p.from + p.to}>Route {p.from} to {p.to}: {p.extra_missed} more missed</li>)}</ul>
              {rep.assumptions.map((a) => <p key={a} className="tiny muted">{a}</p>)}
            </details>
          )}
        </section>
        <div className="lab-stack">
          <div ref={mapBox} className={`map-frame lab-map${rep ? " lab-map-short" : ""}`}>
            <EngineMap label="Map of the simulated network" routes={net?.routes} dots={dots} circle={circle} onPick={placing === null ? undefined : place} />
            <LateLegend added />
          </div>
          {rep && span && (
            <div className="card card-pad player" style={{ marginTop: 12 }}>
              <Curve rep={rep} t={t} onT={setT} />
              <div className="row" style={{ alignItems: "center" }}>
                <button type="button" className="btn" onClick={() => { if (!play && t >= span.to) setT(span.from); setPlay(!play); }}>{play ? "Pause" : "Play"}</button>
                <button type="button" className="btn" onClick={() => setT(Math.max(span.from, t - 900))}>Rewind 15 min</button>
                <select aria-label="Speed" value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>{[60, 300, 900, 1800].map((s) => <option key={s} value={s}>{s / 60} min per second</option>)}</select>
                <b style={{ minWidth: 84 }}>{clock(t)}</b>
              </div>
              <input type="range" aria-label="Time of day" min={span.from} max={span.to} step={30} value={t} onChange={(e) => { setPlay(false); setT(Number(e.target.value)); }} />
              <p className="tiny muted">The map plays one typical simulated day. Dots are affected buses only, up to 400.</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
