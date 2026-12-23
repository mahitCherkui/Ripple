import type { DayScore, ScoreboardResponse } from "./api-types";
import { formatSeconds } from "./time";

/** The plan's target band for the 80% range: it should contain the real arrival 77–83% of the time. */
export const COVERAGE_TARGET = { low: 0.77, high: 0.83 } as const;

export type CoverageVerdict = "in-target" | "too-narrow" | "too-wide" | "unknown";

export function coverageVerdict(c: number | null | undefined): CoverageVerdict {
  if (c === null || c === undefined) return "unknown";
  if (c < COVERAGE_TARGET.low) return "too-narrow";
  if (c > COVERAGE_TARGET.high) return "too-wide";
  return "in-target";
}

export interface Summary {
  /** Total predictions scored, across days. */
  n: number;
  capmetroMae: number;
  /** null until Ripple has been scored on unseen data. */
  rippleMae: number | null;
  /** Positive = Ripple's error is that much lower than CapMetro's. */
  improvementPct: number | null;
  /** Days Ripple had the lower error, out of days with both scores. */
  rippleWins: number;
  daysCompared: number;
  /** The days Ripple lost, worst first. Shown on purpose. */
  losses: DayScore[];
}

/** Trip-weighted average error across days, so a quiet Sunday doesn't count as much as a weekday. */
export function summarize(sb: ScoreboardResponse): Summary {
  const days = sb.days.filter((d) => d.n > 0);
  const n = days.reduce((s, d) => s + d.n, 0);
  const wavg = <D extends DayScore>(xs: D[], f: (d: D) => number) => {
    const w = xs.reduce((s, d) => s + d.n, 0);
    return w === 0 ? 0 : xs.reduce((s, d) => s + f(d) * d.n, 0) / w;
  };
  const both = days.filter((d): d is DayScore & { ripple_mae_s: number } => d.ripple_mae_s !== null);
  const capmetroMae = wavg(days, (d) => d.capmetro_mae_s);
  const rippleMae = both.length ? wavg(both, (d) => d.ripple_mae_s) : null;
  // Compare on the same days only, or a missing day would tilt the result.
  const capmetroSameDays = wavg(both, (d) => d.capmetro_mae_s);
  const improvementPct =
    rippleMae !== null && capmetroSameDays > 0 ? (1 - rippleMae / capmetroSameDays) * 100 : null;
  const losses = both
    .filter((d) => d.ripple_mae_s > d.capmetro_mae_s)
    .sort((a, b) => b.ripple_mae_s - b.capmetro_mae_s - (a.ripple_mae_s - a.capmetro_mae_s));
  return {
    n,
    capmetroMae,
    rippleMae,
    improvementPct,
    rippleWins: both.length - losses.length,
    daysCompared: both.length,
    losses,
  };
}

/** "18% lower error" / "6% higher error". */
export function improvementText(pct: number): string {
  const r = Math.round(Math.abs(pct));
  if (r === 0) return "about the same error";
  return pct > 0 ? `${r}% lower error` : `${r}% higher error`;
}

/**
 * Bias is predicted − actual, like every error in the exports: negative means
 * buses came later than CapMetro said, positive means earlier.
 */
export function biasText(bias: number): string {
  if (Math.abs(bias) < 5) return "CapMetro shows no lean either way";
  const way = bias < 0 ? "later" : "earlier";
  return `buses come ${formatSeconds(Math.abs(bias))} ${way} than CapMetro says, on average`;
}
