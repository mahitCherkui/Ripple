"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { PlacePicker } from "@/components/PlacePicker";
import { austinParts, austinUnix, clock, day, engine, pct, sign, type ArriveByReply, type Place, type Plan, type PlanReply } from "@/lib/engine";
import { useNetwork } from "@/lib/useNetwork";

const EngineMap = dynamic(() => import("@/components/EngineMap"), { ssr: false });

const OBJECTIVES: [string, string][] = [
  ["fastest", "Fastest on average"],
  ["on_time", "Most likely on time"],
  ["transfer_risk", "Safest transfers"],
  ["fewest_transfers", "Fewest transfers"],
  ["least_walking", "Least walking"],
  ["predictable", "Most predictable"],
  ["worst_case", "Best on a bad day"],
  ["best_backup", "Best backup if missed"],
];
const NAME = Object.fromEntries(OBJECTIVES);

/** What was asked, kept beside its answer so editing the form never relabels an old result. */
interface Asked {
  from: Place;
  to: Place;
  time: string;
  want: number;
  deadline: number | null;
  key: string;
}
interface Saved {
  id: string;
  from: Place;
  to: Place;
  by: string;
  want: number;
}
const KEY = "ripple.commutes";
// Kept on this device only, and rounded to about 100 m.
const round = (p: Place): Place => ({ name: p.name, lat: Math.round(p.lat * 1000) / 1000, lon: Math.round(p.lon * 1000) / 1000 });

function readSaved(): Saved[] {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(v) ? (v as Saved[]).filter((s) => s?.from && s?.to && s?.by) : [];
  } catch {
    return [];
  }
}

const say = (n: number, w: string) => `${n} ${w}${n === 1 ? "" : "s"}`;
const mins = (s: number) => `${Math.max(1, Math.round(s / 60))} min`;

function Journey({ p, open, onOpen, deadline }: { p: Plan; open: boolean; onOpen: () => void; deadline: number | null }) {
  const risky = [...p.legs.slice(1)].sort((a, b) => b.miss_probability - a.miss_probability)[0];
  return (
    <article className={`card journey${open ? " journey-open" : ""}`}>
      <button type="button" className="journey-head" onClick={onOpen} aria-expanded={open}>
        <span className="journey-routes">
          {p.legs.map((l, i) => (
            <span key={i}>
              {i > 0 && <span className="muted"> › </span>}
              <b className="route-badge">{l.route}</b>
            </span>
          ))}
        </span>
        <span className="journey-time">
          <b>{clock(p.arrive)}</b>
          <span className="tiny muted">
            {clock(p.arrive_low)}–{clock(p.arrive_high)}
          </span>
        </span>
      </button>
      {p.why && <p className="small journey-why">{p.why}</p>}
      <dl className="facts">
        {p.on_time !== undefined && deadline && (
          <div>
            <dt>There by {clock(deadline)}</dt>
            <dd>{pct(p.on_time)}</dd>
          </div>
        )}
        <div>
          <dt>Leave by</dt>
          <dd>{clock(p.leave_by)}</dd>
        </div>
        <div>
          <dt>Miss a transfer</dt>
          <dd>{p.transfers === 0 ? "None to miss" : pct(p.transfer_risk)}</dd>
        </div>
        <div>
          <dt>Walking</dt>
          <dd>{mins(p.walk_s)}</dd>
        </div>
      </dl>
      {open && (
        <>
          <ol className="legs">
            {p.legs.map((l, i) => (
              <li key={i}>
                <p className="small muted">
                  {i === 0 ? "Walk" : "Change, walk"} {mins(l.walk_before_s)} to {l.board}
                </p>
                <p>
                  <b className="route-badge">{l.route}</b> {sign(l.route, l.headsign)}, leaves about <b>{clock(l.expected)}</b>{" "}
                  <span className="tiny muted">{l.live ? "live" : `timetable ${clock(l.scheduled)}`}</span>
                </p>
                {l.miss_probability >= 0.01 && (
                  <p className={`small ${i > 0 && l.miss_probability >= 0.2 ? "risk" : "muted"}`}>
                    {pct(l.miss_probability)} chance this bus {i === 0 ? "leaves before you get there" : "is gone when you arrive"}.{" "}
                    {l.next_options[0]
                      ? `Backup: route ${l.next_option_routes[0]} at ${clock(l.next_options[0])}.`
                      : "No later bus covers this leg."}
                  </p>
                )}
                <p className="small muted">
                  Get off at {l.alight} about {clock(l.arrive)}
                </p>
              </li>
            ))}
          </ol>
          {p.transfers > 0 && p.extra_if_missed_s > 60 && (
            <p className="small muted">
              {p.transfers > 1 && `The change to route ${risky?.route} carries the most risk. `}If a transfer is missed, expect to arrive about{" "}
              {mins(p.extra_if_missed_s)} later.
            </p>
          )}
        </>
      )}
    </article>
  );
}

/** How the chance of being on time falls the later you leave. */
function LeaveCurve({ reply }: { reply: ArriveByReply }) {
  const pts = [...(reply.curve ?? [])].reverse();
  const [head, tail] = [pts[0], pts[pts.length - 1]];
  if (!head || !tail || pts.length < 2) return null;
  const W = 320, H = 110, x0 = 34, y0 = 86;
  const a = head.leave, b = tail.leave;
  const x = (t: number) => x0 + ((t - a) / (b - a)) * (W - x0 - 12);
  const y = (p: number) => y0 - p * 74;
  return (
    <figure className="card card-pad" style={{ margin: 0 }}>
      <figcaption className="small">
        <b>Chance of being on time, by when you leave</b>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={pts.map((p) => `${clock(p.leave)} ${pct(p.on_time)}`).join(", ")} style={{ width: "100%" }}>
        {[0, 0.5, 1].map((v) => (
          <g key={v}>
            <line x1={x0} x2={W - 12} y1={y(v)} y2={y(v)} stroke="var(--grid)" />
            <text x={x0 - 6} y={y(v) + 4} textAnchor="end" fontSize="11" fill="var(--ink-2)">{v * 100}%</text>
          </g>
        ))}
        <line x1={x0} x2={W - 12} y1={y(reply.confidence)} y2={y(reply.confidence)} stroke="var(--ink-2)" strokeDasharray="3 3" />
        <polyline fill="none" stroke="var(--ripple)" strokeWidth="2" points={pts.map((p) => `${x(p.leave)},${y(p.on_time)}`).join(" ")} />
        {pts.map((p) => (
          <circle key={p.leave} cx={x(p.leave)} cy={y(p.on_time)} r="4" fill="var(--ripple)" stroke="var(--surface)" strokeWidth="2">
            <title>{`Leave ${clock(p.leave)}: ${pct(p.on_time)}`}</title>
          </circle>
        ))}
        <text x={x0} y={H - 6} fontSize="11" fill="var(--ink-2)">{clock(a)}</text>
        <text x={W - 12} y={H - 6} fontSize="11" textAnchor="end" fill="var(--ink-2)">{clock(b)}</text>
      </svg>
    </figure>
  );
}

export default function CommutePage() {
  const { net, error: netError } = useNetwork();
  const [from, setFrom] = useState<Place | null>(null);
  const [to, setTo] = useState<Place | null>(null);
  const [picking, setPicking] = useState<"from" | "to">("from");
  const [mode, setMode] = useState<"now" | "leave" | "arrive">("now");
  const [when, setWhen] = useState({ date: "", time: "09:00" });
  const [want, setWant] = useState(0.95);
  const [objective, setObjective] = useState("fastest");
  const [plans, setPlans] = useState<PlanReply | null>(null);
  const [back, setBack] = useState<ArriveByReply | null>(null);
  const [open, setOpen] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<Saved[]>([]);
  const [asked, setAsked] = useState<Asked | null>(null);
  const [watch, setWatch] = useState<Asked | null>(null);
  const [alarm, setAlarm] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const told = useRef<number | null>(null); // the leave-by time last warned about

  useEffect(() => {
    const t = setTimeout(() => {
      setSaved(readSaved());
      setWhen((w) => (w.date ? w : { ...w, date: austinParts(Date.now() / 1000 + 12 * 3600).date }));
    }, 0);
    return () => clearTimeout(t);
  }, []);

  const pick = useCallback(
    (lon: number, lat: number) => {
      const p = { lon, lat, name: "Point on the map" };
      if (picking === "from") {
        setFrom(p);
        setPicking("to");
      } else setTo(p);
    },
    [picking],
  );

  const deadline = mode === "arrive" && when.date ? austinUnix(when.date, when.time) : null;
  const key = JSON.stringify([from, to, mode, mode === "now" ? null : when, mode === "arrive" ? want : objective]);
  const run = useCallback(async () => {
    if (!from || !to) return;
    setWatch(null);
    setAlarm(null);
    setBusy(true);
    setError(null);
    try {
      const ends = { from: { lat: from.lat, lon: from.lon }, to: { lat: to.lat, lon: to.lon } };
      if (deadline) {
        const b = await engine<ArriveByReply>("/arrive-by", { ...ends, deadline, confidence: want });
        setBack(b);
        setPlans(null);
      } else {
        const depart = mode === "leave" ? austinUnix(when.date, when.time) : 0;
        setPlans(await engine<PlanReply>("/plan", { ...ends, depart, objective }));
        setBack(null);
      }
      setAsked({ from, to, time: when.time, want, deadline, key });
      setOpen(0);
    } catch (e) {
      setError((e as Error).message);
      setPlans(null);
      setBack(null);
    } finally {
      setBusy(false);
    }
  }, [from, to, deadline, want, mode, when, objective, key]);

  // Watching works only while this page is open. It repeats the question that was answered, whatever
  // the form says now, and leaves the open journey alone.
  useEffect(() => {
    if (!watch?.deadline) return;
    const { from: a, to: b, deadline: by, want: sure } = watch;
    const c = new AbortController();
    const check = async () => {
      if (Date.now() / 1000 > by) {
        setAlarm("The deadline has passed, so watching has stopped.");
        setWatch(null);
        return;
      }
      try {
        setBack(await engine<ArriveByReply>("/arrive-by", { from: { lat: a.lat, lon: a.lon }, to: { lat: b.lat, lon: b.lon }, deadline: by, confidence: sure }, c.signal));
        setFailed(false);
      } catch {
        if (!c.signal.aborted) setFailed(true);
      }
    };
    const t = setInterval(check, 60_000);
    return () => {
      clearInterval(t);
      c.abort(); // a late reply must not replace a newer search
    };
  }, [watch]);
  useEffect(() => {
    if (!watch || !back?.leave_by) return;
    const at = back.leave_by;
    const remind = () => {
      // warn again only if the time to leave has moved earlier
      if (at - Date.now() / 1000 > 600 || (told.current !== null && at >= told.current)) return;
      told.current = at;
      const body = `Leave by ${clock(at)} to be there by ${clock(back.deadline)}.`;
      setAlarm(`Time to leave soon. ${body}`); // always shown, whatever the browser allows
      try {
        if (typeof Notification !== "undefined" && Notification.permission === "granted") new Notification("Time to leave soon", { body });
      } catch {
        // Android Chrome only allows notifications from a service worker
      }
    };
    remind();
    const t = setInterval(remind, 15_000);
    return () => clearInterval(t);
  }, [watch, back]);

  const keep = (list: Saved[]) => {
    setSaved(list);
    localStorage.setItem(KEY, JSON.stringify(list));
  };

  const shown = useMemo(() => (back?.plan ? [back.plan] : (plans?.plans ?? [])), [back, plans]);
  const paths = useMemo(() => shown[open]?.legs.map((l) => ({ route: l.route, line: l.path })), [shown, open]);
  const pins = [from && { ...from, text: "A" }, to && { ...to, text: "B" }].filter((p) => p !== null);

  return (
    <div className="page">
      <div className="page-head">
        <h1>Commute</h1>
        <p className="muted">Plans by probability: every option is played through 400 possible futures of today&rsquo;s buses.</p>
      </div>
      {(netError ?? error) && <div className="error-box" role="alert">{netError ?? error}</div>}
      <div className="lab">
        <section className="lab-side" aria-label="Plan a trip">
          <form className="card card-pad controls" onSubmit={(e) => { e.preventDefault(); run(); }}>
            <PlacePicker label="From" value={from} stops={net?.stops ?? []} active={picking === "from"} onActivate={() => setPicking("from")} onChange={(p) => { setFrom(p); setPicking("to"); }} />
            <PlacePicker label="To" value={to} stops={net?.stops ?? []} active={picking === "to"} onActivate={() => setPicking("to")} onChange={setTo} />
            <div className="seg" role="group" aria-label="When">
              {([["now", "Leave now"], ["leave", "Leave at"], ["arrive", "Arrive by"]] as const).map(([k, w]) => (
                <button key={k} type="button" aria-pressed={mode === k} onClick={() => setMode(k)}>{w}</button>
              ))}
            </div>
            {mode !== "now" && (
              <div className="row">
                <input type="date" aria-label="Date" value={when.date} onChange={(e) => setWhen({ ...when, date: e.target.value })} required />
                <input type="time" aria-label="Time" value={when.time} onChange={(e) => setWhen({ ...when, time: e.target.value })} required />
              </div>
            )}
            {mode === "arrive" ? (
              <label className="slider">
                <span>How sure do you need to be? <b>{pct(want)}</b></span>
                <input type="range" min={0.5} max={0.99} step={0.01} value={want} onChange={(e) => setWant(Number(e.target.value))} />
              </label>
            ) : (
              <label className="slider">
                <span>What matters most?</span>
                <select value={objective} onChange={(e) => setObjective(e.target.value)}>
                  {OBJECTIVES.filter(([k]) => k !== "on_time").map(([k, w]) => <option key={k} value={k}>{w}</option>)}
                </select>
              </label>
            )}
            <button className="btn btn-main" disabled={!from || !to || busy}>{busy ? "Working it out…" : "Plan trip"}</button>
          </form>

          <p className="visually-hidden" role="status">
            {busy ? "Working it out" : back?.leave_by ? `Leave by ${clock(back.leave_by)}` : plans ? `${say(plans.plans.length, "trip")} found${plans.plans[0] ? `. The first arrives about ${clock(plans.plans[0].arrive)}` : ""}` : ""}
          </p>
          {asked && asked.key !== key && shown.length > 0 && <p className="small muted" role="status">You changed the form. These results are for the earlier search.</p>}
          {back && (
            <div className="card card-pad answer" aria-live="polite">
              {back.plan && back.leave_by ? (
                back.reached ? (
                  <>
                    <p className="answer-big">Leave by {clock(back.leave_by)}</p>
                    <p className="small muted">{day(back.deadline)}: a {pct(back.plan.on_time ?? 0)} chance of being there by {clock(back.deadline)}.</p>
                  </>
                ) : (
                  <>
                    <p className="answer-big">No departure is {pct(back.confidence)} sure</p>
                    <p className="small muted">The best is to leave by {clock(back.leave_by)}, for a {pct(back.plan.on_time ?? 0)} chance.</p>
                  </>
                )
              ) : (
                <p>No bus trip gets there by {clock(back.deadline)}.</p>
              )}
              <div className="row" style={{ marginTop: 10 }}>
                <button type="button" className="btn" onClick={() => asked && keep([...saved, { id: String(Date.now()), from: round(asked.from), to: round(asked.to), by: asked.time, want: asked.want }])}>
                  Save this commute
                </button>
                <button type="button" className="btn" aria-pressed={watch !== null} onClick={async () => {
                  if (!watch && typeof Notification !== "undefined" && Notification.permission === "default") await Notification.requestPermission();
                  told.current = null;
                  setFailed(false);
                  setAlarm(null);
                  setWatch(watch ? null : asked);
                }}>
                  {watch ? "Stop watching" : "Remind me to leave"}
                </button>
              </div>
              {alarm && <p className="small risk" role="alert">{alarm}</p>}
              {watch && failed && <p className="small risk">The last check failed, so the time above may be out of date. Trying again every minute.</p>}
              {watch && <p className="tiny muted">Checked every minute while this page stays open. The reminder shows here 10 minutes before, and as a notification if your browser allows it.</p>}
            </div>
          )}
          {back && <LeaveCurve reply={back} />}
          {plans && shown.length === 0 && (
            <div className="card card-pad">No bus trip found. {plans.walk_only_s < 5400 && `Walking takes about ${mins(plans.walk_only_s)}.`}</div>
          )}
          {shown.map((p, i) => (
            <div key={p.legs.map((l) => l.trip).join()}>
              {(p.best_for?.length ?? 0) > 0 && <p className="tiny muted best">{p.best_for!.map((b) => NAME[b]).join(" · ")}</p>}
              <Journey p={p} open={open === i} onOpen={() => setOpen(i)} deadline={asked?.deadline ?? null} />
            </div>
          ))}
          {saved.length > 0 && (
            <div className="card card-pad">
              <h2 className="section-title" style={{ marginTop: 0 }}>Saved commutes</h2>
              <ul className="saved">
                {saved.map((s) => (
                  <li key={s.id}>
                    <button type="button" className="btn btn-quiet" onClick={() => { setFrom(s.from); setTo(s.to); setMode("arrive"); setWhen({ ...when, time: s.by }); setWant(s.want); }}>
                      {s.from.name} to {s.to.name} by {s.by}
                    </button>
                    <button type="button" className="btn btn-quiet" aria-label={`Delete ${s.from.name} to ${s.to.name}`} onClick={() => keep(saved.filter((x) => x.id !== s.id))}>Delete</button>
                  </li>
                ))}
              </ul>
              <p className="tiny muted">Stored only in this browser, rounded to about 100 m.</p>
            </div>
          )}
        </section>
        <div className="map-frame lab-map">
          <EngineMap label="Map for choosing places and seeing the trip" routes={net?.routes} paths={paths} pins={pins} onPick={pick} />
        </div>
      </div>
    </div>
  );
}
