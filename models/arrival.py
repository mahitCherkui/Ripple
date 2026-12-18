"""Predict when a bus reaches each remaining stop.

Build guide, step 7: add up travel time across every segment left on the route, using the
speed expected *when the bus gets there*, then add the usual time spent at each stop.

The speed for each segment comes from a SpeedSource, tried in order:
  1. Recent: what buses measured on that segment within the last `fresh_min` minutes
  2. Forecast: a model's forecast for the time the bus will reach it (the GNN, later)
  3. Usual: the historical median for that segment and time slot
  4. Schedule: the speed implied by the timetable between the two stops

Every speed used carries its source, so an error can be traced to the input that caused it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

from pipeline.geo import MPS_TO_MPH, epoch_s
from pipeline.gtfs import Schedule

# Knowledge time of a 5-minute speed block. The block is keyed by the *midpoint* of each
# interval, and an interval can be up to 5 min long, so its last GPS fix may arrive up to
# 2.5 min after the block closes. Using a block before then would leak the future.
BLOCK_KNOWN_AFTER = pd.Timedelta(minutes=7, seconds=30)

MIN_SPEED_MPS = 1.0  # never forecast a standstill: a stopped street still clears eventually


@dataclass
class SpeedLookup:
    """Speeds known at one issue time. Build one per issue time with `as_of`."""

    recent: dict  # segment_id -> mph, observed within fresh window
    usual: Callable[[str, pd.Timestamp], float | None] | None = None
    forecast: Callable[[str, pd.Timestamp], float | None] | None = None

    @classmethod
    def as_of(
        cls,
        speeds: pd.DataFrame,
        issued_at: pd.Timestamp,
        fresh_min: float = 15,
        usual=None,
        forecast=None,
    ) -> SpeedLookup:
        known = speeds[speeds["block"] + BLOCK_KNOWN_AFTER <= issued_at]
        recent = known[known["block"] >= issued_at - pd.Timedelta(minutes=fresh_min)]
        if recent.empty:
            return cls({}, usual, forecast)
        # pool the fresh blocks as space-mean speed
        agg = recent.groupby("segment_id")[["dist_m", "time_s"]].sum()
        mph = (agg["dist_m"] / agg["time_s"] * MPS_TO_MPH).clip(upper=80)
        return cls(mph.to_dict(), usual, forecast)

    def get(self, segment_id: str, at_s: float) -> tuple[float | None, str]:
        """Speed in mph for a segment at a time (epoch seconds), and where it came from."""
        if segment_id in self.recent:
            return self.recent[segment_id], "recent"
        if self.forecast is not None:
            v = self.forecast(segment_id, pd.Timestamp(at_s, unit="s", tz="UTC"))
            if v is not None:
                return v, "forecast"
        if self.usual is not None:
            v = self.usual(segment_id, pd.Timestamp(at_s, unit="s", tz="UTC"))
            if v is not None:
                return v, "usual"
        return None, "schedule"


@dataclass
class ArrivalPredictor:
    schedule: Schedule
    segments: pd.DataFrame
    dwell_s: float = 8.0  # expected stop time per stop passed; refit with fit_dwell()

    def __post_init__(self):
        self._seg = {s: g.sort_values("start_m") for s, g in self.segments.groupby("shape_id")}

    def fit_dwell(self, intervals: pd.DataFrame) -> ArrivalPredictor:
        """Expected dwell per stop = total dwell time / stops passed.

        Not the median dwell: buses skip stops nobody uses, so the expected time per stop
        is much smaller than the time spent at a stop where they do halt.
        """
        passed = 0
        for trip, g in intervals.groupby("trip_id"):
            try:
                d = self.schedule.trip_stops(trip)["dist_m"].to_numpy()
            except KeyError:
                continue
            passed += int(((d >= g["d0"].min()) & (d <= g["d1"].max())).sum())
        total = float(intervals.loc[intervals["dwell"], "dt"].sum())
        if passed > 50:
            self.dwell_s = total / passed
        return self

    def predict_trip(
        self,
        trip_id: str,
        dist_now: float,
        t_now: pd.Timestamp,
        speeds: SpeedLookup,
        max_horizon_s: float = 45 * 60,
        pace: float = 1.0,
    ) -> pd.DataFrame:
        """pace: how fast this bus is running relative to its timetable (see trip_pace).

        Measured speeds exclude stop time, so dwell is added for legs driven at measured
        speeds. Timetable speeds already include stop time, so those legs get none.
        """
        stops = self.schedule.trip_stops(trip_id)
        shape_id = self.schedule.shape_of(trip_id)
        seg = self._seg.get(shape_id)
        ahead = stops[stops["dist_m"] > dist_now + 5]
        if seg is None or ahead.empty:
            return pd.DataFrame()

        ends = seg["end_m"].to_numpy()
        ids = seg["segment_id"].to_numpy()
        # timetable speed between consecutive stops, the fallback of last resort
        sd = stops["dist_m"].to_numpy()
        ss = stops["arrival_s"].to_numpy().astype(float)
        sched_mps = np.diff(sd) / np.maximum(np.diff(ss), 1.0)
        pace = float(np.clip(pace, 0.5, 2.0))

        t0 = t = epoch_s(pd.Series([t_now]))[0]
        pos = dist_now
        rows = []
        sources: dict[str, float] = {}
        for n_ahead, stop in enumerate(ahead.itertuples(index=False), start=1):
            if t - t0 > max_horizon_s:
                break
            target = stop.dist_m
            leg_measured = leg_total = 0.0
            while pos < target - 1e-6:
                k = min(int(np.searchsorted(ends, pos, side="right")), len(ids) - 1)
                piece_end = min(ends[k], target)
                piece = max(piece_end - pos, 0.0)
                mph, src = speeds.get(ids[k], t)
                if mph is None:
                    j = int(np.clip(np.searchsorted(sd, pos, side="right") - 1, 0, len(sched_mps) - 1))
                    mps = float(np.clip(sched_mps[j] * pace, MIN_SPEED_MPS, 30.0))
                else:
                    mps = max(mph / MPS_TO_MPH, MIN_SPEED_MPS)
                    leg_measured += piece
                leg_total += piece
                sources[src] = sources.get(src, 0.0) + piece
                t += piece / mps
                pos = piece_end
                if piece == 0.0 and piece_end == ends[k]:
                    pos = ends[k] + 1e-6  # step over a zero-length boundary
            rows.append(
                {
                    "trip_id": trip_id,
                    "stop_id": stop.stop_id,
                    "stop_sequence": int(stop.stop_sequence),
                    "predicted": pd.Timestamp(t, unit="s", tz="UTC"),
                    "main_source": max(sources, key=sources.get),
                    "recent_share": sources.get("recent", 0.0) / max(sum(sources.values()), 1e-9),
                    "scheduled_s": int(stop.arrival_s),
                    "stops_ahead": n_ahead,
                }
            )
            if leg_total > 0:
                t += self.dwell_s * leg_measured / leg_total
        return pd.DataFrame(rows)


def trip_pace(
    schedule: Schedule, pings: pd.DataFrame, lookback_s: float = 600, min_move_m: float = 300
) -> float:
    """Scheduled time / actual time over the bus's last ~10 minutes. >1 = ahead of pace.

    Off by default: in the first ablation (docs/results/arrival_ablation.json) scaling
    timetable speeds by this ratio raised error from ~73 s to ~118 s. A likely reason:
    the timetable already absorbs typical delay, and a 10-minute window is dominated by
    noise (one long light or stop). Kept so it can be re-tested on weeks of data.

    pings: one vehicle-trip's matched on-route pings known at the issue time, sorted by ts.
    Returns 1.0 when there is too little movement to say.
    """
    if len(pings) < 2:
        return 1.0
    t = epoch_s(pings["ts"])
    d = pings["dist_m"].to_numpy()
    first = int(np.searchsorted(t, t[-1] - lookback_s))
    first = min(first, len(t) - 2)
    moved = d[-1] - d[first]
    actual = t[-1] - t[first]
    if moved < min_move_m or actual <= 0:
        return 1.0
    try:
        st = schedule.trip_stops(pings["trip_id"].iloc[0])
    except KeyError:
        return 1.0
    sd = st["dist_m"].to_numpy()
    ss = st["arrival_s"].to_numpy().astype(float)
    sched = np.interp(d[-1], sd, ss) - np.interp(d[first], sd, ss)
    return float(np.clip(sched / actual, 0.5, 2.0)) if sched > 0 else 1.0
