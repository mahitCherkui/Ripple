"use client";

import dynamic from "next/dynamic";
import { useMemo, useState } from "react";
import { api } from "@/lib/api";
import type { Incident, MeasuredImpact, SegmentFeature } from "@/lib/api-types";
import { useColorScheme, useLoad, useNow } from "@/lib/hooks";
import { busMinutesText, clearText, delayUnit, delayValue, rankIncidents, riderDelayText, tidy } from "@/lib/incidents";
import {
  confidence,
  confidenceText,
  mphBelowUsual,
  segmentLabel,
  slowdownBin,
  speedRatio,
  SLOWDOWN_BINS,
  SLOWDOWN_COLORS,
} from "@/lib/speed";
import { formatClock } from "@/lib/time";
import { Close } from "@/components/icons";

const SpeedMap = dynamic(() => import("@/components/SpeedMap"), {
  ssr: false,
  loading: () => <div className="skeleton" style={{ position: "absolute", inset: 0, borderRadius: 0 }} />,
});

export default function LiveMapPage() {
  const speeds = useLoad(() => api.speeds(), [], 60_000);
  const incidents = useLoad(() => api.incidents(), [], 60_000);
  const theme = useColorScheme();
  const now = useNow(30_000);
  const [showEstimated, setShowEstimated] = useState(true);
  const [segmentId, setSegmentId] = useState<string | null>(null);
  const [incidentId, setIncidentId] = useState<string | null>(null);

  const impact = useLoad(() => api.crashImpact(), [], 5 * 60_000);
  const impacts = useMemo(
    () => new Map((impact.data?.ranking_by_bus_minutes_lost ?? []).map((m) => [m.incident_id, m] as [string, MeasuredImpact])),
    [impact.data],
  );
  const list = useMemo(() => incidents.data?.incidents ?? [], [incidents.data]);
  const unit = delayUnit(list);
  const ranked = useMemo(() => rankIncidents(list, impacts, unit), [list, impacts, unit]);
  const focus = ranked.find((i) => i.incident_id === incidentId) ?? null;
  const maxDelay = Math.max(1, ...ranked.map((i) => delayValue(i, unit, impacts) ?? 0));
  const segment = speeds.data?.features.find((f) => f.properties.segment_id === segmentId) ?? null;

  const slowest = useMemo(
    () =>
      (speeds.data?.features ?? [])
        .map((f) => ({ f, r: speedRatio(f.properties) }))
        .filter((x): x is { f: SegmentFeature; r: number } => x.r !== null && x.r < 0.85)
        .sort((a, b) => a.r - b.r)
        .slice(0, 10),
    [speeds.data],
  );

  const counts = useMemo(() => {
    const c = { measured: 0, aging: 0, estimated: 0 };
    for (const f of speeds.data?.features ?? []) c[confidence(f.properties)] += 1;
    return c;
  }, [speeds.data]);
  const total = counts.measured + counts.aging + counts.estimated;

  return (
    <div className="page">
      <div className="page-head">
        <h1>Live map</h1>
        <p>
          Streets colored by how their speed compares with normal for this hour, worked out from bus GPS. Dashed streets
          have had no bus on them lately, so their speed is filled in from nearby streets.
        </p>
      </div>

      <div className="map-layout">
        <div>
          <div className="map-frame">
            {speeds.data ? (
              <SpeedMap
                speeds={speeds.data}
                incidents={ranked}
                theme={theme}
                showEstimated={showEstimated}
                selectedSegment={segmentId}
                focusIncident={focus}
                onSelectSegment={(id) => {
                  setSegmentId(id);
                  setIncidentId(null);
                }}
                onSelectIncident={(id) => setIncidentId(id)}
              />
            ) : speeds.error ? (
              <div className="map-fallback">Couldn&rsquo;t load street speeds. Try reloading the page.</div>
            ) : (
              <div className="skeleton" style={{ position: "absolute", inset: 0, borderRadius: 0 }} />
            )}
            <div className="map-tools">
              <button type="button" className="btn" aria-pressed={showEstimated} onClick={() => setShowEstimated((v) => !v)}>
                Filled-in streets
              </button>
            </div>
            <div className="map-overlay">
              <h3>Speed vs. usual</h3>
              <div className="map-legend">
                {SLOWDOWN_BINS.map((b) => (
                  <span key={b.bin}>
                    <i style={{ background: SLOWDOWN_COLORS[theme][b.bin] }} />
                    {b.label}
                  </span>
                ))}
                <span>
                  <i className="dashed" />
                  Filled in, no recent bus
                </span>
              </div>
            </div>
          </div>
          {total > 0 && (
            <p className="tiny muted" style={{ margin: "8px 2px 0" }}>
              {counts.measured} of {total} street segments measured by a bus in the last 10 minutes · {counts.aging} older ·{" "}
              {counts.estimated} filled in
            </p>
          )}
        </div>

        <aside className="side" aria-label="Details">
          {segment && <SegmentPanel segment={segment} onClose={() => setSegmentId(null)} />}

          <div>
            <h2 className="section-title" style={{ marginTop: 0 }}>
              Active incidents, by {unit === "rider" ? "rider delay" : "bus-minutes lost"}
            </h2>
            {incidents.loading && !incidents.data && <div className="skeleton" style={{ height: 90 }} />}
            {incidents.data && ranked.length === 0 && (
              <div className="card card-pad muted small">No active crashes or hazards reported right now.</div>
            )}
            <div className="side">
              {ranked.map((inc, i) => (
                <IncidentCard
                  key={inc.incident_id}
                  incident={inc}
                  rank={i + 1}
                  maxDelay={maxDelay}
                  delay={delayValue(inc, unit, impacts)}
                  impact={impacts.get(inc.incident_id)}
                  unit={unit}
                  now={now}
                  active={inc.incident_id === incidentId}
                  onClick={() => setIncidentId(inc.incident_id === incidentId ? null : inc.incident_id)}
                />
              ))}
            </div>
          </div>
        </aside>
      </div>

      <h2 className="section-title">Slowest streets right now</h2>
      {slowest.length === 0 ? (
        <p className="muted small">Every measured street is moving at close to its usual speed.</p>
      ) : (
        <div className="card table-scroll">
          <table className="data">
            <thead>
              <tr>
                <th>Street</th>
                <th className="num">Now</th>
                <th className="num">Usual</th>
                <th className="num">Of usual</th>
                <th>Source</th>
              </tr>
            </thead>
            <tbody>
              {slowest.map(({ f, r }) => (
                <tr key={f.properties.segment_id}>
                  <td>
                    <button
                      type="button"
                      className="btn btn-quiet"
                      style={{ padding: 0 }}
                      onClick={() => {
                        setSegmentId(f.properties.segment_id);
                        document.querySelector(".map-frame")?.scrollIntoView({ behavior: "smooth", block: "start" });
                      }}
                    >
                      {segmentLabel(f.properties)}
                    </button>
                  </td>
                  <td className="num">{f.properties.speed_mph?.toFixed(0)} mph</td>
                  <td className="num">{f.properties.usual_mph?.toFixed(0)} mph</td>
                  <td className="num">{Math.round(r * 100)}%</td>
                  <td className="muted">{confidence(f.properties) === "estimated" ? "Filled in" : "Bus GPS"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function IncidentCard(props: {
  incident: Incident;
  rank: number;
  maxDelay: number;
  delay: number | null;
  impact: MeasuredImpact | undefined;
  unit: "rider" | "bus";
  now: number;
  active: boolean;
  onClick: () => void;
}) {
  const { incident: i, rank, maxDelay, delay, impact, unit, now, active, onClick } = props;
  const delayLabel =
    unit === "rider" ? riderDelayText(i.rider_delay_min) : impact ? busMinutesText(impact) : "Impact not measured yet";
  return (
    <button type="button" className="card incident" aria-pressed={active} onClick={onClick}>
      <div className="incident-top">
        <span className="incident-rank">{rank}</span>
        <span className="incident-title">{tidy(i.issue)}</span>
      </div>
      <div className="incident-meta">
        {i.address} · {formatClock(i.published)}
      </div>
      <div className="incident-delay">
        {delay !== null && (
          <span className="delay-bar" aria-hidden="true">
            <i style={{ width: `${(Math.max(0, delay) / maxDelay) * 100}%` }} />
          </span>
        )}
        <span className={delay === null ? "muted" : ""}>{delayLabel}</span>
      </div>
      <div className="incident-meta">{clearText(i, now)}</div>
    </button>
  );
}

function SegmentPanel({ segment, onClose }: { segment: SegmentFeature; onClose: () => void }) {
  const p = segment.properties;
  const forecast = useLoad(() => api.forecast(p.segment_id), [p.segment_id]);
  const ratio = speedRatio(p);
  const bin = slowdownBin(ratio);
  const below = mphBelowUsual(p);
  return (
    <section className="card card-pad segment-panel" aria-label={segmentLabel(p)}>
      <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
        <div>
          <h3>{segmentLabel(p)}</h3>
          <div className="tiny muted mono">
            {p.segment_id} · route {p.route_id}
          </div>
        </div>
        <button type="button" className="btn btn-quiet" onClick={onClose} aria-label="Close street details">
          <Close size={16} />
        </button>
      </div>
      <p className="small" style={{ margin: "10px 0 0" }}>
        {p.speed_mph === null ? (
          "No speed for this street right now."
        ) : (
          <>
            <strong>{p.speed_mph.toFixed(0)} mph</strong> now, usually {p.usual_mph?.toFixed(0)} mph
            {below !== null && below < -1 && <> ({Math.abs(below)} mph slower)</>}
            {bin !== "unknown" && ratio !== null && <>, {Math.round(ratio * 100)}% of usual</>}.
          </>
        )}
      </p>
      <p className="tiny muted" style={{ margin: "4px 0 0" }}>
        {confidenceText(p)}
      </p>
      {forecast.data && (
        <>
          <div className="forecast-grid" role="table" aria-label="Speed forecast">
            <div role="row">
              <div className="h" role="cell">
                Now
              </div>
              <div className="v" role="cell">
                {p.speed_mph?.toFixed(0) ?? "–"}
              </div>
              <div className="r">mph</div>
            </div>
            {forecast.data.horizons.map((h) => (
              <div key={h.minutes} role="row">
                <div className="h" role="cell">
                  +{h.minutes} min
                </div>
                <div className="v" role="cell">
                  {h.mid.toFixed(0)}
                </div>
                <div className="r" role="cell">
                  {h.low.toFixed(0)}–{h.high.toFixed(0)}
                </div>
              </div>
            ))}
          </div>
          <p className="tiny muted" style={{ margin: "8px 0 0" }}>
            Forecast in mph with an 80% range, made {formatClock(forecast.data.issued_at)}
            {forecast.data.model === "baseline" && " by the simple baseline model"}.
          </p>
        </>
      )}
      {forecast.error && <p className="tiny muted">No forecast for this street yet.</p>}
    </section>
  );
}
