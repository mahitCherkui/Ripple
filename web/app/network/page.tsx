"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { LateLegend, ReachLegend } from "@/components/EngineMap";
import { ENGINE_URL, austinParts, austinUnix, band, clock, day, engine, late, pct, sign, type Bunching, type Bus, type NetStop, type Place, type Reach, type Reliability, type Report, type Vehicles } from "@/lib/engine";
import { PlacePicker } from "@/components/PlacePicker";
import { useNetwork } from "@/lib/useNetwork";

const EngineMap = dynamic(() => import("@/components/EngineMap"), { ssr: false });

type Tab = "live" | "reach" | "bunching" | "routes" | "replay" | "accuracy";
const TABS: [Tab, string][] = [["live", "Live"], ["reach", "Reach"], ["bunching", "Bunching"], ["routes", "Routes"], ["replay", "Time machine"], ["accuracy", "Accuracy"]];

const UT = { lon: -97.7341, lat: 30.2849 };
const say = (n: number, one: string, many = `${one}s`) => `${Math.round(n * 10) / 10} ${n === 1 ? one : many}`;

/** What one late bus is causing right now. */
function Cascade({ bus, onRoute, onBack }: { bus: Bus; onRoute: (trip: string) => void; onBack: () => void }) {
  const head = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    head.current?.focus({ preventScroll: true });
    if (window.innerWidth <= 860) head.current?.scrollIntoView({ block: "center" });
  }, [bus.trip]);
  const [got, setGot] = useState<{ trip: string; rep?: Report; err?: string } | null>(null);
  useEffect(() => {
    const c = new AbortController();
    engine<Report>(`/cascade?trip=${encodeURIComponent(bus.trip)}`, undefined, c.signal).then(
      (rep) => setGot({ trip: bus.trip, rep }),
      (e: Error) => e.name !== "AbortError" && setGot({ trip: bus.trip, err: e.message }),
    );
    return () => c.abort();
  }, [bus.trip]);
  const mine = got?.trip === bus.trip ? got : null;
  const rep = mine?.rep;
  const next = (rep?.hits ?? []).filter((h) => h.depth > 0 && h.probability >= 0.05);
  return (
    <div className="card card-pad" aria-live="polite">
      <button type="button" className="btn btn-quiet" onClick={onBack}>Back to latest buses</button>
      <p ref={head} tabIndex={-1}><b className="route-badge">{bus.route || "?"}</b> {sign(bus.route, bus.headsign)}</p>
      <p className="answer-big">{late(bus.delay_s)}</p>
      {mine?.err && <p className="small muted">{mine.err}</p>}
      {!mine && <div className="skeleton" style={{ height: 80 }} />}
      {rep?.on_time && <p className="small">Not late enough to disturb anything else.</p>}
      {rep && !rep.on_time && (
        <>
          <p><span className="kind kind-simulated">Simulated</span> <span className="small muted">{rep.runs} futures, with and without this delay</span></p>
          <dl className="facts">
            <div><dt>Later trips it may delay</dt><dd>{next.length}</dd></div>
            <div><dt>Extra missed connections</dt><dd>{rep.missed_connections.toFixed(1)}</dd></div>
            <div><dt>Back to normal in</dt><dd>{rep.recovery_min} min</dd></div>
          </dl>
          {next.length > 0 ? (
            <ol className="legs">
              {next.slice(0, 5).map((h) => (
                <li key={h.trip}>
                  <button type="button" className="btn btn-quiet" onClick={() => onRoute(h.trip)}>Route {h.route}</button>{" "}
                  <span className="small">{sign(h.route, h.headsign)}: {pct(h.probability)} chance of running late, {Math.round(h.added_s / 60)} min on average. <span className="muted">Same bus, {say(h.depth, "trip")} later.</span></span>
                </li>
              ))}
            </ol>
          ) : (
            <p className="small">The bus has enough time between trips to absorb this delay.</p>
          )}
          {rep.pairs.length > 0 && <p className="small muted">Connections most at risk: {rep.pairs.slice(0, 3).map((p) => `${p.from} to ${p.to}`).join(", ")}.</p>}
        </>
      )}
    </div>
  );
}

function ReachPanel({ from, stops, onFrom, onCells }: { from: { lon: number; lat: number; name?: string }; stops: NetStop[]; onFrom: (p: Place) => void; onCells: (r: Reach | null) => void }) {
  const [mode, setMode] = useState<"scheduled" | "expected" | "confident">("confident");
  const [when, setWhen] = useState(() => ({ date: austinParts(Date.now() / 1000 + 12 * 3600).date, time: "08:00" }));
  const [all, setAll] = useState<Record<string, Reach> | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const c = new AbortController();
    const base = { from: { lat: from.lat, lon: from.lon }, depart: austinUnix(when.date, when.time), minutes: 60 };
    Promise.all((["scheduled", "expected", "confident"] as const).map((m) => engine<Reach>("/reach", { ...base, mode: m }, c.signal).then((r) => [m, r] as const))).then(
      (rs) => { setAll(Object.fromEntries(rs)); setErr(null); },
      (e: Error) => { if (e.name !== "AbortError") { setErr(e.message); setAll(null); } },
    );
    return () => c.abort();
  }, [from, when]);
  useEffect(() => onCells(all?.[mode] ?? null), [all, mode, onCells]);
  const label = { scheduled: "Timetable", expected: "Live", confident: "90% sure" };
  return (
    <div className="card card-pad controls">
      <p className="small muted">Shows where bus and walking can take you.</p>
      <PlacePicker label="Start" value={{ ...from, name: from.name ?? "Point on the map" }} stops={stops} active onActivate={() => undefined} onChange={(p) => p && onFrom(p)} />
      <div className="row">
        <input type="date" aria-label="Date" value={when.date} onChange={(e) => e.target.value && setWhen({ ...when, date: e.target.value })} />
        <input type="time" aria-label="Time" value={when.time} onChange={(e) => e.target.value && setWhen({ ...when, time: e.target.value })} />
      </div>
      <div className="seg" role="group" aria-label="Which arrival times">
        {(["scheduled", "expected", "confident"] as const).map((m) => <button key={m} type="button" aria-pressed={mode === m} onClick={() => setMode(m)}>{label[m]}</button>)}
      </div>
      {err && <div className="error-box" role="alert">{err}</div>}
      {all && (
        <div className="table-scroll">
          <table className="data">
            <thead><tr><th>Within</th><th className="num">Timetable</th><th className="num">Live</th><th className="num">90% sure</th></tr></thead>
            <tbody>
              {["10", "20", "30", "45", "60"].map((k) => (
                <tr key={k}><td>{k} min</td>{(["scheduled", "expected", "confident"] as const).map((m) => <td key={m} className="num">{(all[m]?.area_km2[k] ?? 0).toFixed(1)} km²</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="tiny muted">&ldquo;Live&rdquo; uses the buses on the road now, so it matches the timetable for a time far ahead. &ldquo;90% sure&rdquo; assumes you always pick the right bus on the day, so it is the most you can count on. It ignores rivers and highways without crossings.</p>
    </div>
  );
}

function BunchingPanel() {
  const [b, setB] = useState<Bunching | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const load = () => engine<Bunching>("/bunching").then((x) => { setB(x); setErr(null); }, (e: Error) => setErr(e.message));
    load();
    const t = setInterval(load, 15_000);
    return () => clearInterval(t);
  }, []);
  if (err) return <div className="error-box" role="alert">{err}</div>;
  if (!b) return <div className="skeleton" style={{ height: 160 }} />;
  return (
    <div className="card card-pad">
      <p>{b.watched} pairs of buses watched. {b.pairs.length === 0 ? "None is close to bunching." : `${b.pairs.length} running too close, or likely to be.`}</p>
      {b.pairs.length > 0 && (
        <div className="table-scroll">
          <table className="data">
            <thead><tr><th>Route</th><th className="num">Gap now</th><th className="num">Planned</th><th className="num">Bunched in 15 min</th></tr></thead>
            <tbody>
              {b.pairs.slice(0, 12).map((p) => (
                <tr key={p.trip}><td><b className="route-badge">{p.route}</b> <span className="small">{sign(p.route, p.headsign)}</span></td><td className="num">{Math.round(p.gap_s / 60)} min</td><td className="num">{Math.round(p.planned_gap_s / 60)} min</td><td className="num">{pct(p.probability_15min)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="tiny muted">Bunched means under a quarter of the planned gap. On our test day these forecasts were well calibrated but no better than the historical rate, so read them as odds, not alarms.</p>
    </div>
  );
}

function RoutesPanel() {
  const [r, setR] = useState<Reliability | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [worst, setWorst] = useState(true);
  useEffect(() => {
    engine<Reliability>("/reliability").then(setR, (e: Error) => setErr(e.message));
  }, []);
  if (err) return <div className="error-box" role="alert">{err}</div>;
  if (!r) return <div className="skeleton" style={{ height: 160 }} />;
  const list = worst ? [...r.routes].reverse() : r.routes;
  return (
    <div className="card card-pad">
      <div className="seg" role="group" aria-label="Order">
        <button type="button" aria-pressed={worst} onClick={() => setWorst(true)}>Least reliable</button>
        <button type="button" aria-pressed={!worst} onClick={() => setWorst(false)}>Most reliable</button>
      </div>
      <div className="table-scroll" style={{ maxHeight: 460 }}>
        <table className="data">
          <thead><tr><th>Route</th><th className="num">On time</th><th className="num">Worst tenth</th><th className="num">Now</th></tr></thead>
          <tbody>
            {list.map((x) => (
              <tr key={x.route} title={x.days.map((d) => `${d.date.slice(4, 6)}/${d.date.slice(6)}: ${pct(d.on_time)} of ${d.n}`).join("\n")}>
                <td><b className="route-badge">{x.route}</b></td><td className="num">{pct(x.on_time)}</td><td className="num">{Math.round(x.p90_delay_s / 60)}+ min late</td><td className="num">{x.delay_now_s === undefined ? "–" : late(x.delay_now_s)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="tiny muted">Observed arrivals over parts of four days in December 2026. On time: up to 1 minute early or 5 late.</p>
    </div>
  );
}

function ReplayPanel({ onState }: { onState: (v: Vehicles | null) => void }) {
  const [range, setRange] = useState<{ from: number; to: number; events: number; spans: [number, number][] } | null>(null);
  const [at, setAt] = useState<number | null>(null);
  const [play, setPlay] = useState(false);
  const [speed, setSpeed] = useState(60);
  const [v, setV] = useState<Vehicles | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    engine<{ from: number; to: number; events: number; spans: [number, number][] }>("/replay/range").then((r) => {
      setRange(r);
      const long = [...r.spans].reverse().find(([a, b]) => b - a > 2 * 3600);
      setAt(long ? long[0] + 3600 : r.to - 600);
    }, (e: Error) => setErr(e.message));
  }, []);
  useEffect(() => {
    if (at === null) return;
    const c = new AbortController();
    engine<Vehicles>(`/replay?at=${Math.round(at)}`, undefined, c.signal).then((x) => { setV(x); onState(x); setErr(null); }, (e: Error) => e.name !== "AbortError" && setErr(e.message));
    return () => c.abort();
  }, [at, onState]);
  useEffect(() => {
    if (!play || !range) return;
    const t = setInterval(() => setAt((a) => Math.min(range.to, (a ?? range.from) + speed / 2)), 500);
    return () => clearInterval(t);
  }, [play, speed, range]);
  if (!range || at === null) return err ? <div className="error-box" role="alert">{err}</div> : <div className="skeleton" style={{ height: 160 }} />;
  const p = austinParts(at);
  const later = range.spans.find(([a]) => a > at);
  return (
    <div className="card card-pad controls">
      <p><span className="kind">Observed</span> <b>{day(at)}, {clock(at)}</b></p>
      <div className="row">
        <input type="date" aria-label="Date" value={p.date} onChange={(e) => e.target.value && setAt(Math.min(range.to, Math.max(range.from, austinUnix(e.target.value, p.time))))} />
        <input type="time" aria-label="Time" value={p.time} onChange={(e) => e.target.value && setAt(Math.min(range.to, Math.max(range.from, austinUnix(p.date, e.target.value))))} />
      </div>
      <div className="player">
        <input type="range" aria-label="Moment" min={range.from} max={range.to} step={60} value={at} onChange={(e) => setAt(Number(e.target.value))} />
        <div className="row">
          <button type="button" className="btn" onClick={() => setPlay(!play)}>{play ? "Pause" : "Play"}</button>
          <button type="button" className="btn" onClick={() => setAt(Math.max(range.from, at - 600))}>Back 10 min</button>
          <select aria-label="Speed" value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>
            {[30, 60, 180, 600].map((s) => <option key={s} value={s}>{s}× speed</option>)}
          </select>
        </div>
      </div>
      {v && (v.buses.length === 0 ? <p className="small">The recorder was off at this moment.{later && <> <button type="button" className="btn btn-quiet" onClick={() => setAt(later[0] + 300)}>Go to {day(later[0])}, {clock(later[0])}</button></>}</p> : (
        <dl className="facts">
          <div><dt>Buses</dt><dd>{v.buses.length}</dd></div>
          <div><dt>Over 5 min late</dt><dd>{pct(v.late_share ?? 0)}</dd></div>
          {v.check && <div><dt>Our delay forecast 10 min on</dt><dd>off by {v.check.forecast_error_s} s</dd></div>}
          {v.check && <div><dt>Assuming no change</dt><dd>off by {v.check.same_delay_error_s} s</dd></div>}
        </dl>
      ))}
      {err && <div className="error-box" role="alert">{err}</div>}
      <p className="tiny muted">Rebuilt from {range.events.toLocaleString()} recorded position reports, using only what was known at that moment.</p>
    </div>
  );
}

interface Validation {
  test_day: string;
  trained_on: string[];
  transfers: { cases: number; Ripple: { brier: number; calibration_error: number; bins: { predicted: number; observed: number; n: number }[] }; baselines: { what: string; score: { brier: number }; ripple_brier_reduction: number }[] };
  depart_at: { scored: number; live_fastest: { on_time: number; missed_a_transfer: number }; ripple_on_time: { on_time: number; missed_a_transfer: number } };
  arrive_by: { scored: number; ripple: { asked_for: number; on_time: number; mean_head_start_min: number; fixed_buffer_on_time_at_same_head_start?: number }[] };
}

function AccuracyPanel() {
  const [v, setV] = useState<Validation | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    engine<Validation>("/validation").then(setV, (e: Error) => setErr(e.message));
  }, []);
  if (err) return <div className="error-box" role="alert">{err}</div>;
  if (!v) return <div className="skeleton" style={{ height: 160 }} />;
  const S = 240;
  const x = (p: number) => 34 + p * (S - 46);
  const y = (p: number) => S - 30 - p * (S - 42);
  return (
    <div className="card card-pad">
      <p className="small muted">Tested on {day(austinUnix(`${v.test_day.slice(0, 4)}-${v.test_day.slice(4, 6)}-${v.test_day.slice(6)}`, "12:00"))}, a day the model never trained on.</p>
      <h2 className="section-title">When we say 70%, does it happen 70% of the time?</h2>
      <svg viewBox={`0 0 ${S} ${S}`} style={{ width: "100%", maxWidth: 300 }} role="img" aria-label="Predicted against observed chance of making a transfer">
        {[0, 0.5, 1].map((t) => (
          <g key={t} fontSize="10" fill="var(--ink-2)">
            <line x1={x(0)} x2={x(1)} y1={y(t)} y2={y(t)} stroke="var(--grid)" />
            <text x={x(0) - 5} y={y(t) + 3} textAnchor="end">{t * 100}%</text>
            <text x={x(t)} y={S - 16} textAnchor="middle">{t * 100}%</text>
          </g>
        ))}
        <line x1={x(0)} y1={y(0)} x2={x(1)} y2={y(1)} stroke="var(--axis)" strokeDasharray="4 3" />
        {v.transfers.Ripple.bins.filter((b) => b.n > 0).map((b) => (
          <circle key={b.predicted} cx={x(b.predicted)} cy={y(b.observed)} r="5" fill="var(--ripple)" stroke="var(--surface)" strokeWidth="2"><title>{`Said ${pct(b.predicted)}, happened ${pct(b.observed)} (${b.n} transfers)`}</title></circle>
        ))}
        <text x={x(0.5)} y={S - 3} textAnchor="middle" fontSize="10" fill="var(--ink-2)">Predicted chance of making the transfer</text>
      </svg>
      <p className="small">Over {v.transfers.cases.toLocaleString()} real transfers, predictions were off by {(v.transfers.Ripple.calibration_error * 100).toFixed(1)} points on average. The dashed line is perfect.</p>
      <h2 className="section-title">What planning by probability changes</h2>
      <div className="table-scroll">
        <table className="data">
          <thead><tr><th>Leaving now</th><th className="num">Fastest live route</th><th className="num">Ripple</th></tr></thead>
          <tbody>
            <tr><td>Missed a transfer</td><td className="num">{pct(v.depart_at.live_fastest.missed_a_transfer)}</td><td className="num">{pct(v.depart_at.ripple_on_time.missed_a_transfer)}</td></tr>
            <tr><td>Arrived on time</td><td className="num">{pct(v.depart_at.live_fastest.on_time)}</td><td className="num">{pct(v.depart_at.ripple_on_time.on_time)}</td></tr>
          </tbody>
        </table>
      </div>
      <p className="tiny muted">{v.depart_at.scored.toLocaleString()} random journeys, played against where buses really were.</p>
    </div>
  );
}

export default function NetworkPage() {
  const { net, error } = useNetwork();
  const [tab, setTab] = useState<Tab>("live");
  const [live, setLive] = useState<Vehicles | null>(null);
  const [past, setPast] = useState<Vehicles | null>(null);
  const [lost, setLost] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);
  const [reach, setReach] = useState<Reach | null>(null);
  const [from, setFrom] = useState<{ lon: number; lat: number; name?: string }>(UT);

  useEffect(() => {
    const es = new EventSource(`${ENGINE_URL}/stream`);
    es.onmessage = (e) => {
      setLive(JSON.parse(e.data as string) as Vehicles);
      setLost(false);
    };
    es.onerror = () => setLost(true); // the browser reconnects by itself
    // a stuck connection raises no error: the engine sends at least every 15 s, so silence means lost
    let last = Date.now();
    es.addEventListener("message", () => { last = Date.now(); });
    const quiet = setInterval(() => { if (Date.now() - last > 45_000) setLost(true); }, 5000);
    return () => { es.close(); clearInterval(quiet); };
  }, []);

  const shown = tab === "replay" ? past : tab === "reach" ? null : live;
  const dots = useMemo(() => (shown?.buses ?? []).filter((b) => b.route).map((b) => ({ id: b.trip, lon: b.lon, lat: b.lat, band: band(b.delay_s) })), [shown]);
  const bus = live?.buses.find((b) => b.trip === picked);
  const latest = [...(live?.buses ?? [])].filter((b) => (b.delay_s ?? 0) >= 300).sort((a, b) => (b.delay_s ?? 0) - (a.delay_s ?? 0)).slice(0, 6);
  const pick = useCallback((lon: number, lat: number) => setFrom({ lon, lat }), []);

  return (
    <div className="page">
      <div className="page-head">
        <h1>Network</h1>
        <p className="muted">Every CapMetro bus, how late it is, and what that lateness does next.</p>
      </div>
      {error && <div className="error-box" role="alert">{error}</div>}
      <div className="seg" role="group" aria-label="View" style={{ marginBottom: 12 }}>
        {TABS.map(([k, w]) => <button key={k} type="button" aria-pressed={tab === k} onClick={() => setTab(k)}>{w}</button>)}
      </div>
      <div className="lab">
        <section className="lab-side" aria-label="Details">
          {tab === "live" && (
            <>
              <div className="card card-pad">
                {lost && <p className="small risk">Live connection lost. Trying again.</p>}
                {live && live.feed_age_s > 300 && <p className="small risk">CapMetro&rsquo;s feed is {Math.round(live.feed_age_s / 60)} minutes old.</p>}
                <dl className="facts" style={{ marginTop: 0 }}>
                  <div><dt>Buses reporting</dt><dd>{live ? live.buses.length : "…"}</dd></div>
                  <div><dt>Over 5 min late</dt><dd>{live ? live.buses.filter((b) => (b.delay_s ?? 0) > 300).length : "…"}</dd></div>
                  <div><dt>Newest report</dt><dd>{live ? `${live.feed_age_s} s ago` : "…"}</dd></div>
                </dl>
              </div>
              {bus ? <Cascade bus={bus} onRoute={setPicked} onBack={() => setPicked(null)} /> : (
                <div className="card card-pad">
                  <h2 className="section-title" style={{ marginTop: 0 }}>Latest buses</h2>
                  <p className="small muted">Pick a bus here or on the map to see its ripple.</p>
                  {live && latest.length === 0 && <p className="small">No bus is over 5 minutes late right now.</p>}
                  <ul className="saved">
                    {latest.map((b) => <li key={b.trip}><button type="button" className="btn btn-quiet" onClick={() => setPicked(b.trip)}><b className="route-badge">{b.route}</b> {sign(b.route, b.headsign)}</button><span className="small nowrap">{late(b.delay_s)}</span></li>)}
                  </ul>
                </div>
              )}
            </>
          )}
          {tab === "reach" && <ReachPanel from={from} stops={net?.stops ?? []} onFrom={setFrom} onCells={setReach} />}
          {tab === "bunching" && <BunchingPanel />}
          {tab === "routes" && <RoutesPanel />}
          {tab === "replay" && <ReplayPanel onState={setPast} />}
          {tab === "accuracy" && <AccuracyPanel />}
        </section>
        <div className="map-frame lab-map lab-map-first">
          <EngineMap label="Map of the bus network" routes={net?.routes} dots={dots} selected={tab === "live" ? picked : null} onDot={(id) => { setPicked(id); if (tab !== "replay") setTab("live"); }}
            cells={tab === "reach" ? (reach?.cells ?? undefined) : undefined} cellM={reach?.cell_m} pins={tab === "reach" ? [{ ...from, text: "A" }] : []} onPick={tab === "reach" ? pick : undefined} />
          {tab === "reach" ? <ReachLegend /> : <LateLegend />}
        </div>
      </div>
    </div>
  );
}
