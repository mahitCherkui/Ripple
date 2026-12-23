"use client";

import { api } from "@/lib/api";
import type { CrashImpactResponse, ScoreboardResponse } from "@/lib/api-types";
import { useLoad } from "@/lib/hooks";
import { tidy } from "@/lib/incidents";
import { biasText, COVERAGE_TARGET, coverageVerdict, improvementText, summarize } from "@/lib/scoreboard";
import { formatDay, formatSeconds } from "@/lib/time";
import { LineChart } from "@/components/LineChart";
import { Alert, Check, Info } from "@/components/icons";

const RIPPLE = "var(--ripple)";
const CAPMETRO = "var(--capmetro)";
const pct = (v: number) => `${Math.round(v * 100)}%`;
const formatDate = (t: string) =>
  new Intl.DateTimeFormat("en-US", { timeZone: "America/Chicago", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }).format(
    Date.parse(t),
  );


export default function ScoreboardPage() {
  const sb = useLoad(() => api.scoreboard(), [], 5 * 60_000);
  return (
    <div className="page">
      <div className="page-head">
        <h1>Scoreboard</h1>
        <p>
          Ripple against CapMetro&rsquo;s own arrival estimates, on the same buses. Every prediction is saved before the bus
          arrives, then scored against when it really got there. Days Ripple loses stay on the board.
        </p>
      </div>
      {sb.data ? (
        <>
          <Board sb={sb.data} />
          <CrashImpact />
        </>
      ) : sb.error ? (
        <div className="error-box" role="alert">
          Couldn&rsquo;t load the scoreboard. Try reloading the page.
        </div>
      ) : (
        <div className="tiles" aria-busy="true">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="skeleton" style={{ height: 112 }} />
          ))}
        </div>
      )}
    </div>
  );
}

function Board({ sb }: { sb: ScoreboardResponse }) {
  const s = summarize(sb);
  const scored = s.rippleMae !== null;
  const cov = coverageVerdict(sb.coverage_80);
  const hasDayCoverage = sb.days.some((d) => d.coverage_80 !== null && d.coverage_80 !== undefined);

  return (
    <>
      {sb.test_period_from && (
        <p className="small muted" style={{ margin: "0 0 12px" }}>
          Scores cover only predictions made after {formatDate(sb.test_period_from)}, never the data the model was trained on.
        </p>
      )}
      {sb.note && (
        <div className="notice notice-info small" style={{ marginBottom: 14 }}>
          <Info size={17} />
          <p>{sb.note}</p>
        </div>
      )}

      <div className="tiles">
        <div className="card tile">
          <div className="label">Ripple&rsquo;s average error</div>
          <div className="value">{scored ? formatSeconds(s.rippleMae!) : "Not scored yet"}</div>
          <div className="sub">
            {scored
              ? `vs ${formatSeconds(s.capmetroMae)} for CapMetro`
              : "Ripple is only scored on data the model never saw"}
          </div>
        </div>
        <div className="card tile">
          <div className="label">Compared with CapMetro</div>
          <div className="value" style={{ color: s.improvementPct !== null && s.improvementPct > 0 ? "var(--good-ink)" : undefined }}>
            {s.improvementPct !== null ? improvementText(s.improvementPct) : "–"}
          </div>
          <div className="sub">on the same {s.n.toLocaleString("en-US")} predictions</div>
        </div>
        <div className="card tile">
          <div className="label">Days Ripple won</div>
          <div className="value">
            {s.daysCompared ? s.rippleWins : "–"}
            {s.daysCompared > 0 && <span className="unit">of {s.daysCompared}</span>}
          </div>
          <div className="sub">
            {s.losses.length > 0 ? `${s.losses.length} lost, listed below` : s.daysCompared ? "No losing days yet" : "No days scored yet"}
          </div>
        </div>
        <div className="card tile">
          <div className="label">Inside the 80% range</div>
          <div className="value">{sb.coverage_80 !== null ? pct(sb.coverage_80) : "–"}</div>
          <div className="sub">
            {cov === "in-target" && (
              <span className="chip chip-good">
                <Check size={13} /> On target (77–83%)
              </span>
            )}
            {cov === "too-narrow" && (
              <span className="chip chip-warn">
                <Alert size={13} /> Too narrow, target 77–83%
              </span>
            )}
            {cov === "too-wide" && (
              <span className="chip chip-warn">
                <Alert size={13} /> Too wide, target 77–83%
              </span>
            )}
            {cov === "unknown" && "Target 77–83%"}
          </div>
        </div>
      </div>

      {sb.days.length > 0 && (
        <section className="card chart-card" style={{ marginTop: 12 }}>
          <div className="chart-head">
            <div>
              <h3>Average arrival error by day</h3>
              <p>Mean absolute error in seconds. Lower is better.</p>
            </div>
            <Legend items={[{ label: "Ripple", color: RIPPLE }, { label: "CapMetro", color: CAPMETRO }]} />
          </div>
          <LineChart
            ariaLabel={`Daily average error for Ripple and CapMetro over ${sb.days.length} days. The table below has every value.`}
            x={sb.days.map((d) => d.date)}
            formatX={formatDay}
            formatY={(v) => `${Math.round(v)} s`}
            series={[
              { key: "ripple", label: "Ripple", color: RIPPLE, values: sb.days.map((d) => d.ripple_mae_s) },
              { key: "capmetro", label: "CapMetro", color: CAPMETRO, values: sb.days.map((d) => d.capmetro_mae_s) },
            ]}
          />
        </section>
      )}

      <div className="two-col" style={{ marginTop: 12 }}>
        {sb.by_horizon.length > 0 && (
          <section className="card chart-card">
            <div className="chart-head">
              <div>
                <h3>By how far ahead</h3>
                <p>Error when the prediction was made 5, 10 or 20 minutes before the bus came.</p>
              </div>
            </div>
            <GroupedBars
              groups={sb.by_horizon.map((h) => ({
                label: `${h.horizon_min} min before`,
                note:
                  `${h.n.toLocaleString("en-US")} trips · ${biasText(h.capmetro_bias_s)}` +
                  (h.physics_mae_s != null ? ` · travel-time-only model: ${formatSeconds(h.physics_mae_s)}` : "") +
                  (h.coverage_80 != null ? ` · ${pct(h.coverage_80)} inside Ripple's 80% range` : ""),
                ripple: h.ripple_mae_s,
                capmetro: h.capmetro_mae_s,
              }))}
            />
          </section>
        )}
        {sb.by_condition && sb.by_condition.length > 0 && (
          <section className="card chart-card">
            <div className="chart-head">
              <div>
                <h3>Normal traffic vs. crashes</h3>
                <p>Shown apart, because a good overall average can hide bad crash predictions.</p>
              </div>
            </div>
            <GroupedBars
              groups={sb.by_condition.map((c) => ({
                label: c.condition === "crash" ? "With a crash on the route" : "Normal traffic",
                note: `${c.n.toLocaleString("en-US")} trips`,
                ripple: c.ripple_mae_s,
                capmetro: c.capmetro_mae_s,
              }))}
            />
          </section>
        )}
      </div>

      {hasDayCoverage && (
        <section className="card chart-card" style={{ marginTop: 12 }}>
          <div className="chart-head">
            <div>
              <h3>How often the bus came inside Ripple&rsquo;s 80% range</h3>
              <p>An honest 80% range holds the real arrival about 80% of the time. Too high means the ranges are wider than they need to be.</p>
            </div>
          </div>
          <LineChart
            ariaLabel="Daily share of arrivals inside Ripple's 80% range, with the 77 to 83 percent target band."
            x={sb.days.map((d) => d.date)}
            formatX={formatDay}
            formatY={pct}
            height={200}
            band={{ low: COVERAGE_TARGET.low, high: COVERAGE_TARGET.high, label: "Target 77–83%" }}
            series={[{ key: "cov", label: "Inside range", color: RIPPLE, values: sb.days.map((d) => d.coverage_80 ?? null) }]}
          />
        </section>
      )}

      {s.losses.length > 0 && (
        <>
          <h2 className="section-title">Days Ripple lost</h2>
          <div className="card table-scroll">
            <table className="data">
              <thead>
                <tr>
                  <th>Day</th>
                  <th className="num">Ripple</th>
                  <th className="num">CapMetro</th>
                  <th className="num">Ripple worse by</th>
                  <th className="num">Trips</th>
                </tr>
              </thead>
              <tbody>
                {s.losses.map((d) => (
                  <tr key={d.date}>
                    <td>{formatDay(d.date)}</td>
                    <td className="num">{formatSeconds(d.ripple_mae_s!)}</td>
                    <td className="num">{formatSeconds(d.capmetro_mae_s)}</td>
                    <td className="num">{formatSeconds(d.ripple_mae_s! - d.capmetro_mae_s)}</td>
                    <td className="num">{d.n.toLocaleString("en-US")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      <details className="details-toggle" style={{ marginTop: 18 }}>
        <summary>Every day as a table</summary>
        <div className="card table-scroll" style={{ marginTop: 8 }}>
          <table className="data">
            <thead>
              <tr>
                <th>Day</th>
                <th className="num">Trips</th>
                <th className="num">Ripple error</th>
                <th className="num">CapMetro error</th>
                <th className="num">Inside 80% range</th>
              </tr>
            </thead>
            <tbody>
              {sb.days.map((d) => (
                <tr key={d.date}>
                  <td>{formatDay(d.date)}</td>
                  <td className="num">{d.n.toLocaleString("en-US")}</td>
                  <td className="num">{d.ripple_mae_s === null ? "–" : formatSeconds(d.ripple_mae_s)}</td>
                  <td className="num">{formatSeconds(d.capmetro_mae_s)}</td>
                  <td className="num">{d.coverage_80 === null || d.coverage_80 === undefined ? "–" : pct(d.coverage_80)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>

      <p className="tiny muted" style={{ marginTop: 16 }}>
        Error is the average gap between the predicted and the real arrival time. The real time is worked out from the GPS
        points just before and after the stop, so it can itself be off by a few seconds. Training uses earlier weeks and
        scoring uses later ones, never a random mix.
      </p>
    </>
  );
}

/** Rounds, with a real minus sign for negatives. */
const signed = (v: number) => {
  const r = Math.round(v);
  return r < 0 ? `−${Math.abs(r)}` : `${r}`;
};

function CrashImpact() {
  const ci = useLoad(() => api.crashImpact(), [], 5 * 60_000);
  if (!ci.data) return null; // optional file: nothing to show until the pipeline exports it
  return <CrashImpactTable ci={ci.data} />;
}

function CrashImpactTable({ ci }: { ci: CrashImpactResponse }) {
  const reasons = new Map<string, number>();
  for (const u of ci.not_measured) reasons.set(u.status, (reasons.get(u.status) ?? 0) + 1);
  const when = (t: string) =>
    new Intl.DateTimeFormat("en-US", { timeZone: "America/Chicago", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }).format(
      Date.parse(t),
    );
  return (
    <section style={{ marginTop: 28 }}>
      <h2 className="section-title">What each crash cost</h2>
      <p className="small muted" style={{ margin: "-4px 0 10px", maxWidth: "70ch" }}>
        Delay caused by each crash, in bus-minutes (extra minutes × buses that crossed). For each street, the &ldquo;no
        crash&rdquo; speed is rebuilt from similar streets that weren&rsquo;t affected ({ci.method}). The range comes from
        running the same method on streets with no crash. When it reaches zero, the effect can&rsquo;t be told apart from
        normal variation.
      </p>
      {ci.ranking_by_bus_minutes_lost.length === 0 ? (
        <div className="card card-pad small muted">
          No crash measured yet. {ci.incidents_seen} seen so far; each needs a couple of hours of recorded data before it.
        </div>
      ) : (
        <div className="card table-scroll">
          <table className="data">
            <thead>
              <tr>
                <th>Crash</th>
                <th>Started</th>
                <th className="num">Bus-minutes lost</th>
                <th className="num">Likely range</th>
                <th className="num">Streets</th>
              </tr>
            </thead>
            <tbody>
              {ci.ranking_by_bus_minutes_lost.map((m) => (
                <tr key={m.incident_id}>
                  <td>
                    {tidy(m.issue)}
                    <div className="tiny muted">{m.address}</div>
                  </td>
                  <td>{when(m.start)}</td>
                  <td className="num">{Math.round(m.bus_minutes_lost).toLocaleString("en-US")}</td>
                  <td className="num">
                    {signed(m.range[0])} to {signed(m.range[1])}
                    {m.range[0] <= 0 && <div className="tiny muted">within noise</div>}
                  </td>
                  <td className="num">{m.segments.length}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="tiny muted" style={{ marginTop: 8 }}>
        {ci.measured} of {ci.incidents_seen} crashes measured
        {reasons.size > 0 && <> · not measured: {[...reasons].map(([r, n]) => `${n} ${r.replace(/_/g, " ")}`).join(", ")}</>}
        {" "}· data {when(ci.data_span_utc[0])} to {when(ci.data_span_utc[1])}.
      </p>
    </section>
  );
}

function Legend({ items }: { items: { label: string; color: string }[] }) {
  return (
    <div className="legend-inline">
      {items.map((i) => (
        <span key={i.label}>
          <i className="key-swatch" style={{ background: i.color, height: 3 }} />
          {i.label}
        </span>
      ))}
    </div>
  );
}

interface Group {
  label: string;
  note: string;
  ripple: number | null;
  capmetro: number;
}

/** Horizontal bars, Ripple over CapMetro in each group, on one shared scale. */
function GroupedBars({ groups }: { groups: Group[] }) {
  const max = Math.max(1, ...groups.flatMap((g) => [g.capmetro, g.ripple ?? 0]));
  const bar = (label: string, v: number | null, color: string) => (
    <div className="hbar">
      <span>{label}</span>
      <span className="track">
        {v !== null && <span className="fill" style={{ display: "block", width: `${(v / max) * 100}%`, background: color }} />}
      </span>
      <span className="val">{v === null ? "–" : formatSeconds(v)}</span>
    </div>
  );
  return (
    <div className="hbars">
      {groups.map((g) => {
        const delta = g.ripple !== null && g.capmetro > 0 ? (1 - g.ripple / g.capmetro) * 100 : null;
        return (
          <div key={g.label} className="hbar-group">
            <div className="g-label">
              <span>{g.label}</span>
              {delta !== null && (
                <span className="tiny" style={{ color: delta > 0 ? "var(--good-ink)" : "var(--ink-2)", fontWeight: 600 }}>
                  {improvementText(delta)}
                </span>
              )}
            </div>
            {bar("Ripple", g.ripple, RIPPLE)}
            {bar("CapMetro", g.capmetro, CAPMETRO)}
            <div className="tiny muted" style={{ marginTop: 3 }}>
              {g.note}
            </div>
          </div>
        );
      })}
    </div>
  );
}
