import type { Arrival, Incident } from "@/lib/api-types";
import { differenceFromCapMetro, etaText, lateText, lateness, walkMinutes, type Estimate } from "@/lib/arrivals";
import { tidy } from "@/lib/incidents";
import { formatClock, minutesUntil } from "@/lib/time";
import { Alert, ArrowRight, Check, Clock, Walk } from "./icons";
import { RangeBar } from "./RangeBar";

interface Props {
  arrival: Arrival;
  estimate: Estimate;
  incident: Incident | undefined;
  now: number;
  scaleMax: number;
}

const LATENESS = {
  early: { cls: "chip-warn", Icon: Clock },
  "on-time": { cls: "chip-good", Icon: Check },
  late: { cls: "chip-warn", Icon: Clock },
  "very-late": { cls: "chip-serious", Icon: Alert },
} as const;

export function ArrivalCard({ arrival: a, estimate: e, incident, now, scaleMax }: Props) {
  const status = LATENESS[lateness(e.late)];
  const capmetroMin = a.capmetro_predicted ? minutesUntil(a.capmetro_predicted, now) : null;
  const scheduledMin = minutesUntil(a.scheduled, now);
  const diff = differenceFromCapMetro(a);
  const eta = etaText(e.eta);
  const late = lateText(e.late);
  const whenClock =
    e.source === "ripple" && a.ripple
      ? !e.hasRange || !a.ripple.low || !a.ripple.high || e.eta.low === e.eta.high
        ? formatClock(a.ripple.predicted)
        : `${formatClock(a.ripple.low)}–${formatClock(a.ripple.high)}`
      : formatClock(a.capmetro_predicted ?? a.scheduled);

  const sourceWord = e.source === "ripple" ? "Ripple" : e.source === "capmetro" ? "CapMetro" : "Timetable";
  const barLabel =
    `Route ${a.route_id} to ${a.headsign}: ${sourceWord} says ${eta}` +
    (capmetroMin !== null && e.source === "ripple" ? `; CapMetro says ${Math.max(0, capmetroMin)} min` : "") +
    `; scheduled ${scheduledMin <= 0 ? "now" : `in ${scheduledMin} min`}.`;

  return (
    <li className="card arrival">
      <div className="arrival-top">
        <span className="route-badge" aria-label={`Route ${a.route_id}`}>
          {a.route_id}
        </span>
        <div className="arrival-head">
          <div className="headsign">{a.headsign}</div>
          <span className={`chip ${status.cls}`}>
            <status.Icon size={13} />
            {late}
          </span>
        </div>
        <div className="arrival-eta">
          <div className="big">{eta}</div>
          <div className="clock">
            {whenClock}
            {e.source !== "ripple" && <> · {sourceWord}</>}
          </div>
        </div>
      </div>

      <RangeBar estimate={e} capmetroMin={capmetroMin} scheduledMin={scheduledMin} scaleMax={scaleMax} label={barLabel} />

      <div className="arrival-detail">
        <span>Scheduled {formatClock(a.scheduled)}</span>
        {e.source === "ripple" && a.capmetro_predicted && (
          <span>
            CapMetro says {formatClock(a.capmetro_predicted)}
            {diff !== null && Math.abs(diff) >= 2 && (
              <>
                {" · "}
                <strong style={{ color: "var(--ink)" }}>
                  Ripple expects it {Math.abs(diff)} min {diff > 0 ? "later" : "sooner"}
                </strong>
              </>
            )}
          </span>
        )}
        {e.source === "ripple" && !a.capmetro_predicted && <span>No CapMetro estimate for this trip</span>}
        {e.source === "ripple" && !e.hasRange && <span>Travel-time estimate, no range yet</span>}
      </div>

      {a.crash_ahead && (
        <div className="arrival-crash">
          <span className="chip chip-serious" title={incident ? `${incident.address}, reported ${formatClock(incident.published)}` : undefined}>
            <Alert size={13} />
            {incident ? tidy(incident.issue) : "Crash"} ahead
            {a.crash_ahead.extra_min !== null && <>, adds about {a.crash_ahead.extra_min} min</>}
          </span>
        </div>
      )}

      {a.suggestion && (
        <div className="suggest">
          <Walk size={17} />
          <span>
            <strong>Faster:</strong> walk {walkMinutes(a.suggestion)} min to {a.suggestion.stop_name} for route{" "}
            {a.suggestion.route_id}. You&rsquo;ll get there about {a.suggestion.saves_min} min sooner.
          </span>
          <a className="btn btn-quiet" href={`/?stop=${encodeURIComponent(a.suggestion.stop_id)}`} aria-label={`Open ${a.suggestion.stop_name}`}>
            <ArrowRight size={16} />
          </a>
        </div>
      )}
    </li>
  );
}
