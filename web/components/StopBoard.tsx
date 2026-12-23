"use client";

import { useMemo } from "react";
import { api, NotFoundError } from "@/lib/api";
import type { Incident } from "@/lib/api-types";
import { isStale, upcoming } from "@/lib/arrivals";
import { useLoad, useNow } from "@/lib/hooks";
import { clearText, tidy } from "@/lib/incidents";
import { formatAge, formatClock } from "@/lib/time";
import { ArrivalCard } from "./ArrivalCard";
import { Alert, Clock, Refresh, Star } from "./icons";
import { RangeLegend } from "./RangeBar";

interface Props {
  stopId: string;
  stopName: string | undefined;
  favorite: boolean;
  onToggleFavorite: () => void;
}

const REFRESH_MS = 20_000;

function extraText(routes: string[], extra: number[]): string {
  const who = `Route${routes.length > 1 ? "s" : ""} ${routes.join(", ")}`;
  if (extra.length === 0) return `${who} will be slowed by it.`;
  const lo = Math.min(...extra);
  const hi = Math.max(...extra);
  return `${who} running about ${lo === hi ? lo : `${lo}–${hi}`} min later than usual.`;
}

export function StopBoard({ stopId, stopName, favorite, onToggleFavorite }: Props) {
  const arrivals = useLoad(() => api.arrivals(stopId), [stopId], REFRESH_MS);
  const incidents = useLoad(() => api.incidents(), [], 60_000);
  const now = useNow(10_000);

  const res = arrivals.data;
  const rows = useMemo(() => (res ? upcoming(res, now) : []), [res, now]);
  const byId = useMemo(() => {
    const m = new Map<string, Incident>();
    for (const i of incidents.data?.incidents ?? []) m.set(i.incident_id, i);
    return m;
  }, [incidents.data]);

  const name = res?.stop_name ?? stopName ?? `Stop ${stopId}`;
  const stale = res ? isStale(res.data_age_s, res.data_late) : false;
  // The age keeps growing between refreshes.
  const age = res && arrivals.loadedAt ? res.data_age_s + (now - arrivals.loadedAt) / 1000 : null;

  const crashes = useMemo(() => {
    const seen = new Map<string, { incident: Incident | undefined; routes: Set<string>; extra: number[] }>();
    // extra_min is null until crash impact is estimated; then the alert has no number.
    for (const { arrival } of rows) {
      const c = arrival.crash_ahead;
      if (!c) continue;
      const entry = seen.get(c.incident_id) ?? { incident: byId.get(c.incident_id), routes: new Set(), extra: [] };
      entry.routes.add(arrival.route_id);
      if (c.extra_min !== null) entry.extra.push(c.extra_min);
      seen.set(c.incident_id, entry);
    }
    return [...seen.values()];
  }, [rows, byId]);

  // One scale for every card at this stop so the bars line up.
  const scaleMax = useMemo(() => {
    let m = 20;
    for (const { estimate: e } of rows.slice(0, 8)) m = Math.max(m, e.eta.high + 2);
    return Math.min(90, Math.ceil(m / 10) * 10);
  }, [rows]);

  return (
    <section aria-labelledby="board-title">
      <div className="board-head">
        <div>
          <h2 id="board-title">{name}</h2>
          <div className="board-meta" aria-live="polite">
            {age !== null ? (
              <>
                <span className={`live-dot${stale ? " stale" : ""}`} aria-hidden="true" />
                <span>Bus data from {formatAge(age)}</span>
                <span className="mono tiny">#{stopId}</span>
              </>
            ) : (
              <>Stop #{stopId}</>
            )}
          </div>
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          <button type="button" className="btn btn-quiet" onClick={arrivals.reload} aria-label="Refresh">
            <Refresh size={17} />
          </button>
          <button type="button" className="btn" aria-pressed={favorite} onClick={onToggleFavorite}>
            <Star size={16} filled={favorite} />
            {favorite ? "Saved" : "Save"}
          </button>
        </div>
      </div>

      {stale && age !== null && (
        <div className="notice notice-warn" role="status" style={{ marginBottom: 10 }}>
          <Clock size={18} style={{ color: "var(--warn)" }} />
          <p>
            <strong>Ripple&rsquo;s bus data is late ({formatAge(age).replace(" ago", " old")}).</strong>
            These times are CapMetro&rsquo;s own estimates until fresh data arrives.
          </p>
        </div>
      )}

      {crashes.map(({ incident, routes, extra }) => (
        <div key={incident?.incident_id ?? [...routes].join()} className="notice notice-serious" role="alert" style={{ marginBottom: 10 }}>
          <Alert size={18} style={{ color: "var(--serious)" }} />
          <p>
            <strong>
              {incident ? `${tidy(incident.issue)} on ${incident.address}` : "Crash on the route"}
            </strong>
            {extraText([...routes], extra)}
            {incident && (
              <>
                {" "}
                Reported {formatClock(incident.published)}. {clearText(incident, now)}.
              </>
            )}
          </p>
        </div>
      ))}

      {arrivals.loading && !res && (
        <div className="arrivals" aria-busy="true">
          {[0, 1, 2].map((i) => (
            <div key={i} className="skeleton" style={{ height: 128 }} />
          ))}
        </div>
      )}

      {arrivals.error && !res && (
        <div className="error-box" role="alert">
          {arrivals.error instanceof NotFoundError
            ? `There's no stop #${stopId}. Search for another one above.`
            : "Couldn't load arrivals for this stop. Check your connection, then try again."}
        </div>
      )}

      {res && rows.length === 0 && (
        <div className="empty-state card">
          <h2>No buses in the next hour</h2>
          <p>Nothing is scheduled at this stop right now. Check another nearby stop.</p>
        </div>
      )}

      {rows.length > 0 && (
        <>
          <RangeLegend />
          <ul className="arrivals" aria-label={`Next buses at ${name}`}>
            {rows.slice(0, 8).map(({ arrival, estimate }) => (
              <ArrivalCard
                key={arrival.trip_id}
                arrival={arrival}
                estimate={estimate}
                incident={arrival.crash_ahead ? byId.get(arrival.crash_ahead.incident_id) : undefined}
                now={now}
                scaleMax={scaleMax}
              />
            ))}
          </ul>
          <p className="tiny muted" style={{ marginTop: 12 }}>
            The range is where Ripple expects the bus 8 times out of 10. Ripple checks itself against what really happens every
            day. See the <a href="/scoreboard/">scoreboard</a>.
          </p>
        </>
      )}
    </section>
  );
}
