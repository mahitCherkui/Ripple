"""The made-up crash test.

Pick random (segment, time) pairs with no real incident nearby, pretend a crash happened,
and run the impact method. The true effect is zero, so a sound method should report
effects centred on zero, and its 80% range should contain zero about 80% of the time.

Works with any object that has the `estimate(...)` signature of models/impact.py.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class PlaceboResult:
    n: int
    mean_minutes_lost: float
    median_minutes_lost: float
    zero_in_range: float  # share of placebo ranges that contain 0; target ~0.8

    def passed(self, tol_minutes: float = 0.5) -> bool:
        return abs(self.median_minutes_lost) <= tol_minutes and 0.7 <= self.zero_in_range <= 0.9


def sample_placebos(
    speeds: pd.DataFrame,
    incidents: pd.DataFrame,
    segments: pd.DataFrame,
    n: int = 200,
    window: str = "30min",
    min_distance_m: float = 1609,
    seed: int = 0,
) -> pd.DataFrame:
    """Random (segment, start) pairs at least a mile and a window away from real incidents."""
    from pipeline.geo import haversine_m

    rng = np.random.default_rng(seed)
    seg = segments.set_index("segment_id")
    mids = {
        s: c[len(c) // 2] for s, c in zip(seg.index, seg["coords"], strict=True)
    }  # (lon, lat)
    candidates = speeds.dropna(subset=["speed_mph"])[["segment_id", "block"]].drop_duplicates()
    out = []
    w = pd.Timedelta(window)
    for i in rng.permutation(len(candidates)):
        s, t = candidates.iloc[i]
        lon, lat = mids[s]
        near = incidents[
            (incidents["first_seen"] <= t + w) & (incidents["last_seen"] >= t - w)
        ]
        if len(near) and (haversine_m(lat, lon, near["lat"], near["lon"]) < min_distance_m).any():
            continue
        out.append((s, t))
        if len(out) >= n:
            break
    return pd.DataFrame(out, columns=["segment_id", "start"])


def run_placebo(method, placebos: pd.DataFrame, speeds: pd.DataFrame, segments: pd.DataFrame,
                window: str = "30min") -> PlaceboResult:
    seg = segments.set_index("segment_id")
    w = pd.Timedelta(window)
    lost, covered = [], []
    for s, t in placebos.itertuples(index=False):
        obs = speeds[(speeds["segment_id"] == s) & speeds["block"].between(t, t + w)]
        obs = obs.set_index("block")["speed_mph"]
        if obs.empty:
            continue
        est = method.estimate(f"placebo-{s}-{t}", s, float(seg.loc[s, "length_m"]), t, t + w, obs)
        if np.isnan(est.minutes_lost):
            continue
        lost.append(est.minutes_lost)
        covered.append(est.low <= 0 <= est.high)
    a = np.array(lost)
    return PlaceboResult(
        n=len(a),
        mean_minutes_lost=float(a.mean()) if len(a) else np.nan,
        median_minutes_lost=float(np.median(a)) if len(a) else np.nan,
        zero_in_range=float(np.mean(covered)) if covered else np.nan,
    )
