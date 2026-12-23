import type { Estimate } from "@/lib/arrivals";

interface Props {
  estimate: Estimate;
  /** CapMetro's estimate, in minutes from now. */
  capmetroMin: number | null;
  /** The timetable, in minutes from now. */
  scheduledMin: number;
  /** Right edge of the scale in minutes. Shared by every card at a stop so they line up. */
  scaleMax: number;
  label: string;
}

/**
 * One bus on a 0-to-N-minute line: Ripple's range as a band with its middle
 * estimate, CapMetro's estimate as a gray ring, and the timetable as a tick.
 */
export function RangeBar({ estimate: e, capmetroMin, scheduledMin, scaleMax, label }: Props) {
  const x = (m: number) => `${Math.min(100, Math.max(0, (m / scaleMax) * 100))}%`;
  const ticks = [];
  const step = scaleMax > 40 ? 15 : 10;
  for (let m = 0; m <= scaleMax; m += step) ticks.push(m);
  const ripple = e.source === "ripple";
  return (
    <div className="rangebar">
      <svg role="img" aria-label={label}>
        <line x1="0" x2="100%" y1="14" y2="14" stroke="var(--axis)" strokeWidth="1" />
        {ticks.map((m) => (
          <g key={m}>
            <line x1={x(m)} x2={x(m)} y1="11" y2="17" stroke="var(--axis)" strokeWidth="1" />
            <text
              x={x(m)}
              y="31"
              fontSize="11"
              fill="var(--ink-3)"
              textAnchor={m === 0 ? "start" : "middle"}
            >
              {m === 0 ? "now" : `${m}`}
            </text>
          </g>
        ))}
        {scheduledMin >= 0 && scheduledMin <= scaleMax && (
          <line x1={x(scheduledMin)} x2={x(scheduledMin)} y1="4" y2="24" stroke="var(--ink-3)" strokeWidth="1.5" />
        )}
        {ripple && e.hasRange && (
          <>
            <rect
              x={x(e.eta.low)}
              y="8"
              width={`${Math.max(1.2, ((e.eta.high - e.eta.low) / scaleMax) * 100)}%`}
              height="12"
              rx="6"
              fill="var(--ripple-soft)"
              stroke="var(--ripple)"
              strokeWidth="1.5"
            />
          </>
        )}
        {capmetroMin !== null && capmetroMin <= scaleMax && (
          <circle cx={x(Math.max(0, capmetroMin))} cy="14" r="5" fill="var(--surface)" stroke="var(--capmetro)" strokeWidth="2.5" />
        )}
        <circle
          cx={x(e.eta.mid)}
          cy="14"
          r="5"
          fill={ripple ? "var(--ripple)" : "var(--capmetro)"}
          stroke="var(--surface)"
          strokeWidth="2"
        />
      </svg>
    </div>
  );
}

export function RangeLegend() {
  return (
    <div className="legend-inline" aria-hidden="true">
      <span>
        <i className="key-swatch" style={{ background: "var(--ripple-soft)", boxShadow: "inset 0 0 0 1.5px var(--ripple)" }} />
        Ripple&rsquo;s 80% range
      </span>
      <span>
        <svg width="12" height="12">
          <circle cx="6" cy="6" r="4.5" fill="var(--ripple)" />
        </svg>
        Ripple&rsquo;s best guess
      </span>
      <span>
        <svg width="12" height="12">
          <circle cx="6" cy="6" r="4" fill="none" stroke="var(--capmetro)" strokeWidth="2.5" />
        </svg>
        CapMetro&rsquo;s estimate
      </span>
      <span>
        <svg width="4" height="14">
          <line x1="2" x2="2" y1="0" y2="14" stroke="var(--ink-3)" strokeWidth="1.5" />
        </svg>
        Timetable
      </span>
    </div>
  );
}
