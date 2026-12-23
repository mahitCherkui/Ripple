"""Matched pings -> street segments -> 5-minute speeds, and when each bus reached each stop.

Segments: each route shape is cut into equal pieces of 200-400 m. A segment id is
"<shape_id>:<index>". Shapes that share a street currently get separate segments; merging
them onto OpenStreetMap edges in PostGIS is the Stage 2 upgrade (docs/design.md).

Speed rules from the build guide:
  * distance along the street between two fixes / time between them
  * drop dwell: both fixes within 30 m of a stop and barely moving
  * drop impossible values: > 80 mph, or jumping backward
  * average into 5-minute blocks as *space-mean speed* (total distance / total time), not
    the mean of per-interval speeds, which over-weights short fast hops
  * red lights cannot be separated at 15 s sampling; they stay in, as part of "normal"
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from pipeline.geo import MPS_TO_MPH, epoch_s
from pipeline.gtfs import Schedule
from pipeline.matching import MAX_SPEED_MPS, trip_run

log = logging.getLogger("ripple.speeds")

TARGET_SEGMENT_M = 300.0
DWELL_RADIUS_M = 30.0
DWELL_SPEED_MPS = 2.0
BACKWARD_JUMP_M = 20.0
BLOCK = "5min"


def segment_bounds(length_m: float, target: float = TARGET_SEGMENT_M) -> np.ndarray:
    """Equal-length cut points, keeping every piece between 200 and 400 m when possible."""
    n = max(1, int(round(length_m / target)))
    return np.linspace(0.0, length_m, n + 1)


def build_segments(schedule: Schedule, shape_ids) -> pd.DataFrame:
    rows = []
    for shape_id in shape_ids:
        line = schedule.polyline(shape_id)
        b = segment_bounds(line.length)
        for k in range(len(b) - 1):
            rows.append(
                {
                    "segment_id": f"{shape_id}:{k}",
                    "shape_id": shape_id,
                    "index": k,
                    "start_m": b[k],
                    "end_m": b[k + 1],
                    "length_m": b[k + 1] - b[k],
                    "coords": line.slice_latlon(b[k], b[k + 1]),
                }
            )
    seg = pd.DataFrame(rows)
    # neighbours along the shape; cross-shape neighbours come with OSM segments
    seg["next_segment"] = seg.groupby("shape_id")["segment_id"].shift(-1)
    return seg


def intervals(matched: pd.DataFrame, schedule: Schedule) -> pd.DataFrame:
    """Consecutive pairs of fixes per vehicle-trip, cleaned."""
    m = matched[~matched["off_route"]].sort_values(["vehicle_id", "trip_id", "ts"])
    g = m.groupby(["vehicle_id", "trip_id"], sort=False)
    iv = pd.DataFrame(
        {
            "vehicle_id": m["vehicle_id"],
            "trip_id": m["trip_id"],
            "shape_id": m["shape_id"],
            "t0": g["ts"].shift(),
            "t1": m["ts"],
            "d0": g["dist_m"].shift(),
            "d1": m["dist_m"],
        }
    ).dropna(subset=["t0"])
    iv["dt"] = (iv["t1"] - iv["t0"]).dt.total_seconds()
    iv["dd"] = iv["d1"] - iv["d0"]
    n0 = len(iv)
    iv = iv[(iv["dt"] > 0) & (iv["dt"] <= 300)]  # gaps over 5 min say nothing about a street
    iv = iv[iv["dd"] > -BACKWARD_JUMP_M]
    iv["dd"] = iv["dd"].clip(lower=0)
    iv = iv[iv["dd"] / iv["dt"] <= MAX_SPEED_MPS]

    # dwell: barely moving while within 30 m of one of this trip's stops
    near_stop = np.zeros(len(iv), dtype=bool)
    for trip, idx in iv.groupby("trip_id").indices.items():
        try:
            stops = schedule.trip_stops(trip)["dist_m"].to_numpy()
        except KeyError:
            continue
        sub = iv.iloc[idx]
        for col in ("d0", "d1"):
            pos = np.searchsorted(stops, sub[col].to_numpy())
            lo = np.abs(sub[col].to_numpy() - stops[np.clip(pos - 1, 0, len(stops) - 1)])
            hi = np.abs(sub[col].to_numpy() - stops[np.clip(pos, 0, len(stops) - 1)])
            near = np.minimum(lo, hi) <= DWELL_RADIUS_M
            near_stop[idx] = near if col == "d0" else (near_stop[idx] & near)
    slow = (iv["dd"] / iv["dt"]).to_numpy() < DWELL_SPEED_MPS
    iv["dwell"] = near_stop & slow
    log.info(
        "intervals: %d kept of %d, %.1f%% dwell removed",
        (~iv["dwell"]).sum(), n0, 100 * iv["dwell"].mean() if len(iv) else 0,
    )
    return iv.reset_index(drop=True)


def segment_speeds(iv: pd.DataFrame, segments: pd.DataFrame) -> pd.DataFrame:
    """Spread each interval's distance and time over the segments it crossed."""
    iv = iv[~iv["dwell"]]
    seg_by_shape = {s: g for s, g in segments.groupby("shape_id")}
    rows = []
    for shape_id, sub in iv.groupby("shape_id"):
        seg = seg_by_shape.get(shape_id)
        if seg is None:
            continue
        starts, ends = seg["start_m"].to_numpy(), seg["end_m"].to_numpy()
        ids = seg["segment_id"].to_numpy()
        d0, d1 = sub["d0"].to_numpy(), sub["d1"].to_numpy()
        dt, dd = sub["dt"].to_numpy(), sub["dd"].to_numpy()
        mid = (sub["t0"] + (sub["t1"] - sub["t0"]) / 2).to_numpy()
        veh = sub["vehicle_id"].to_numpy()
        for i in range(len(sub)):
            if dd[i] < 1.0:  # stopped in traffic: all the time goes to the current segment
                k = min(np.searchsorted(ends, d0[i]), len(ids) - 1)
                rows.append((ids[k], mid[i], veh[i], 0.0, dt[i]))
                continue
            k0 = min(np.searchsorted(ends, d0[i]), len(ids) - 1)
            k1 = min(np.searchsorted(ends, d1[i]), len(ids) - 1)
            for k in range(k0, k1 + 1):
                overlap = min(ends[k], d1[i]) - max(starts[k], d0[i])
                if overlap > 0:
                    rows.append((ids[k], mid[i], veh[i], overlap, dt[i] * overlap / dd[i]))
    if not rows:
        return pd.DataFrame()
    p = pd.DataFrame(rows, columns=["segment_id", "t", "vehicle_id", "dist_m", "time_s"])
    p["block"] = pd.to_datetime(p["t"], utc=True).dt.floor(BLOCK)
    out = (
        p.groupby(["segment_id", "block"])
        .agg(dist_m=("dist_m", "sum"), time_s=("time_s", "sum"), n_buses=("vehicle_id", "nunique"))
        .reset_index()
    )
    out = out[out["time_s"] >= 5]  # a couple of seconds of data is noise, not a speed
    out["speed_mph"] = (out["dist_m"] / out["time_s"] * MPS_TO_MPH).clip(upper=80)
    return out


def regular_grid(speeds: pd.DataFrame, segment_ids, start, end) -> pd.DataFrame:
    """Every segment x every 5-minute block, with gaps left as NaN and a staleness column.

    `minutes_since_last_bus` tells the forecaster how old its information is, which is the
    honest way to handle "most streets have no bus on them right now".
    """
    blocks = pd.date_range(start, end, freq=BLOCK, tz="UTC")
    idx = pd.MultiIndex.from_product([list(segment_ids), blocks], names=["segment_id", "block"])
    g = speeds.set_index(["segment_id", "block"]).reindex(idx).reset_index()
    g["observed"] = g["speed_mph"].notna()
    last = g["block"].where(g["observed"])
    g["last_seen"] = last.groupby(g["segment_id"]).ffill()
    g["minutes_since_last_bus"] = (g["block"] - g["last_seen"]).dt.total_seconds() / 60
    g["n_buses"] = g["n_buses"].fillna(0).astype(int)
    return g.drop(columns=["last_seen"])


def actual_arrivals(matched: pd.DataFrame, schedule: Schedule) -> pd.DataFrame:
    """When each bus really reached each stop, interpolated between the fixes around it.

    The answer can be off by up to half the sampling gap, so we store that uncertainty;
    evaluation can then ignore differences smaller than our own measurement error.
    """
    rows = []
    m = matched[~matched["off_route"]].sort_values(["vehicle_id", "trip_id", "ts"])
    for (vehicle, trip, _run), g in m.groupby(["vehicle_id", "trip_id", trip_run(m)], sort=False):
        try:
            stops = schedule.trip_stops(trip)
        except KeyError:
            continue
        d = np.maximum.accumulate(g["dist_m"].to_numpy())  # forward-only for crossing tests
        t = epoch_s(g["ts"])
        if len(d) < 2:
            continue
        for _, s in stops.iterrows():
            sd = s["dist_m"]
            if sd < d[0] or sd > d[-1]:
                continue  # we did not see the bus on both sides of this stop
            j = int(np.searchsorted(d, sd, side="left"))
            if j == 0:
                if d[0] != sd:
                    continue
                arr, unc = t[0], 0.0
            else:
                span = d[j] - d[j - 1]
                frac = 0.0 if span <= 0 else (sd - d[j - 1]) / span
                arr = t[j - 1] + frac * (t[j] - t[j - 1])
                unc = (t[j] - t[j - 1]) / 2
            if unc > 90:
                continue  # a 3-minute gap around the stop: too uncertain to score against
            rows.append(
                (trip, vehicle, s["stop_id"], int(s["stop_sequence"]), arr, unc, s["arrival_s"])
            )
    df = pd.DataFrame(
        rows,
        columns=[
            "trip_id", "vehicle_id", "stop_id", "stop_sequence", "actual",
            "uncertainty_s", "scheduled_s",
        ],
    )
    if df.empty:
        return df
    df["actual"] = pd.to_datetime(df["actual"], unit="s", utc=True)
    return df
