/**
 * The data contract between the Ripple pipeline and this website.
 *
 * These shapes mirror what the pipeline's exporter writes to data/export/v1/
 * and what the public API serves under /v1/. Conventions:
 *   - every time is an ISO-8601 UTC string
 *   - speeds are mph
 *   - durations are seconds, unless the field name ends in `_min`
 *   - `null` means "not known yet". The UI must say so, not hide it.
 */

export type ISOTime = string;

/** Low / middle / high, e.g. an 80% prediction range around a point estimate. */
export interface Range<T> {
  low: T;
  high: T;
}

// ---------------------------------------------------------------- stops.json

export interface Stop {
  stop_id: string;
  stop_name: string;
  lat: number;
  lon: number;
}

// ---------------------------------------------------- arrivals/{stop_id}.json

export interface RipplePrediction {
  predicted: ISOTime;
  /** The 80% range. null when the model gives no range (the "physics" model). */
  low: ISOTime | null;
  high: ISOTime | null;
}

/**
 * Which arrival model made the prediction: "trained" (gradient-boosted correction
 * with a conformal 80% range) or "physics" (segment travel times only, no range).
 */
export type ArrivalModel = "trained" | "physics";

export interface CrashAhead {
  incident_id: string;
  /** Extra minutes this crash adds to the trip; null until the impact model has run. */
  extra_min: number | null;
}

/** Optional: a different bus nearby that gets the rider there sooner. */
export interface Suggestion {
  route_id: string;
  stop_id: string;
  stop_name: string;
  walk_m: number;
  saves_min: number;
}

export interface Arrival {
  trip_id: string;
  route_id: string;
  stop_id: string;
  headsign: string;
  scheduled: ISOTime;
  /** null when Ripple has no prediction for this trip (e.g. not started yet). */
  ripple: RipplePrediction | null;
  /** CapMetro's own prediction for the same trip; null if they publish none. */
  capmetro_predicted: ISOTime | null;
  crash_ahead: CrashAhead | null;
  suggestion?: Suggestion | null;
  model?: ArrivalModel;
}

export interface ArrivalsResponse {
  stop_id: string;
  stop_name: string;
  generated_at: ISOTime;
  /** Age of the newest bus GPS data behind these predictions. */
  data_age_s: number;
  /** The pipeline's own verdict on data_age_s, using the same 120-second rule. */
  data_late?: boolean;
  arrivals: Arrival[];
}

// ------------------------------------------------------------ incidents.json

export interface ExpectedClear {
  median_min: number;
  low_min: number;
  high_min: number;
}

export interface Incident {
  incident_id: string;
  issue: string;
  category: string;
  lat: number;
  lon: number;
  address: string;
  published: ISOTime;
  status: string;
  expected_clear: ExpectedClear | null;
  /** Total minutes of delay across riders; null until crash impact is estimated. */
  rider_delay_min: number | null;
}

export interface IncidentsResponse {
  generated_at: ISOTime;
  /** Sorted by rider_delay_min desc, then published desc. */
  incidents: Incident[];
}

// ------------------------------------------------------------ speeds.geojson

export interface SegmentProps {
  segment_id: string;
  route_id: string;
  /** Optional human-readable street name. */
  name?: string;
  speed_mph: number | null;
  usual_mph: number | null;
  n_buses: number;
  minutes_since_last_bus: number | null;
  /** false when the speed is filled in from neighbors, not measured. */
  observed: boolean;
}

export interface SegmentFeature {
  type: "Feature";
  geometry: { type: "LineString"; coordinates: [number, number][] };
  properties: SegmentProps;
}

export interface SpeedsCollection {
  type: "FeatureCollection";
  features: SegmentFeature[];
}

// ------------------------------------------------- forecast/{segment_id}.json

export interface ForecastHorizon {
  minutes: 15 | 30 | 60;
  low: number;
  mid: number;
  high: number;
}

export interface ForecastResponse {
  segment_id: string;
  issued_at: ISOTime;
  /** Which model made it, e.g. "baseline". */
  model?: string;
  horizons: ForecastHorizon[];
}

// ----------------------------------------------------------- scoreboard.json

export interface HorizonScore {
  horizon_min: number;
  n: number;
  capmetro_mae_s: number;
  ripple_mae_s: number | null;
  /** predicted − actual, like every error here: positive = buses came earlier than CapMetro said. */
  capmetro_bias_s: number;
  coverage_80?: number | null;
  /** The physics-only (segment travel time) model, scored beside the trained one. */
  physics_mae_s?: number | null;
}

export interface DayScore {
  date: string; // YYYY-MM-DD, Austin local date
  n: number;
  capmetro_mae_s: number;
  ripple_mae_s: number | null;
  coverage_80?: number | null;
}

export interface ConditionScore {
  condition: "normal" | "crash";
  n: number;
  capmetro_mae_s: number;
  ripple_mae_s: number | null;
}

export interface ScoreboardResponse {
  generated_at: ISOTime;
  by_horizon: HorizonScore[];
  days: DayScore[];
  /** Share of real arrivals inside Ripple's 80% range; target 0.77 to 0.83. */
  coverage_80: number | null;
  note: string;
  by_condition?: ConditionScore[];
  /** Scores only cover predictions made after this time, never training data. */
  test_period_from?: ISOTime | null;
}

// --------------------------------------------------------------- health.json (optional)

export type FeedStatus = "ok" | "late" | "down";

export interface FeedHealth {
  feed: string;
  interval_s: number;
  last_snapshot_age_s: number | null;
  snapshots_last_hour: number;
  polls_expected_last_hour: number;
  longest_gap_last_hour_s: number | null;
  total_snapshots: number;
  status: FeedStatus;
}

export interface ModelHealth {
  model: string;
  /** Hours since the model was last retrained. */
  age_h: number | null;
}

export interface HealthResponse {
  generated_at: ISOTime;
  overall: "ok" | "degraded";
  feeds: FeedHealth[];
  models: ModelHealth[];
}

// -------------------------------------------------------- crash_impact.json (optional)

/** Synthetic-control estimate for one segment near a crash. */
export interface SegmentImpact {
  segment_id: string;
  bus_minutes_lost: number;
  mean_gap_mph: number;
  pre_fit_rmse_mph: number;
  donors: number;
}

interface ImpactBase {
  incident_id: string;
  issue: string;
  address: string;
  start: ISOTime;
  end: ISOTime | null;
  segments_near: number;
}

export interface MeasuredImpact extends ImpactBase {
  status: "measured";
  /** Extra minutes × buses that crossed. Not rider-minutes: the feeds carry no ridership. */
  bus_minutes_lost: number;
  /** Placebo-in-space range; can go below 0, meaning the effect is within noise. */
  range: [number, number];
  segments: SegmentImpact[];
}

export interface UnmeasuredImpact extends ImpactBase {
  /** Why it couldn't be measured, e.g. not enough data before the crash. */
  status: string;
}

export interface CrashImpactResponse {
  data_span_utc: [ISOTime, ISOTime];
  incidents_seen: number;
  measured: number;
  method: string;
  ranking_by_bus_minutes_lost: MeasuredImpact[];
  not_measured: UnmeasuredImpact[];
}
