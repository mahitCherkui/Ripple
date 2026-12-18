"""Match off-route stretches (detours, deadheads) to real streets with the HMM matcher.

Route projection handles ~93% of points. The rest are more than 50 m from the planned
route. For each run of off-route points, plus the on-route point just before and after
it as anchors, decode the most likely street path on the OpenStreetMap graph.

Also measures agreement on *on-route* points: where both matchers apply, the HMM's
snapped position should sit within a few metres of the route projection. That is a free,
large-scale check of the HMM on real data, alongside the 20 hand-checked trips.
"""

from __future__ import annotations

import logging
import time

import numpy as np
import pandas as pd

from pipeline.geo import PROJ, epoch_s
from pipeline.matching import HMMMatcher, StreetGraph

log = logging.getLogger("ripple.detours")


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """[start, end) index pairs of consecutive True values."""
    runs, start = [], None
    for i, m in enumerate(mask):
        if m and start is None:
            start = i
        elif not m and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(mask)))
    return runs


def match_detours(matched: pd.DataFrame, graph: StreetGraph, sigma_m: float | None = None) -> tuple[pd.DataFrame, dict]:
    if sigma_m is None:
        sigma_m = max(HMMMatcher.estimate_sigma(matched.loc[~matched["off_route"], "offset_m"]), 3.0)
    hmm = HMMMatcher(graph, sigma_m=sigma_m)
    out = matched.copy()
    out["osm_edge"] = None
    out["street_offset_m"] = np.nan
    n_points = 0
    t0 = time.perf_counter()
    for _, g in out.groupby(["vehicle_id", "trip_id"], sort=False):
        g = g.sort_values("ts")
        for a, b in _runs(g["off_route"].to_numpy()):
            lo, hi = max(a - 1, 0), min(b + 1, len(g))
            part = g.iloc[lo:hi]
            path = hmm.match(part["lat"].to_numpy(), part["lon"].to_numpy(), epoch_s(part["ts"]))
            n_points += len(part)
            for idx, c in zip(part.index, path, strict=True):
                if c is not None and out.at[idx, "off_route"]:
                    out.at[idx, "osm_edge"] = f"{c.edge_id[0]}-{c.edge_id[1]}-{c.edge_id[2]}"
                    out.at[idx, "street_offset_m"] = c.dist_m
    secs = time.perf_counter() - t0
    off = out["off_route"]
    stats = {
        "hmm_sigma_m": round(sigma_m, 2),
        "off_route_points": int(off.sum()),
        "off_route_matched_to_street_pct": (
            round(100 * float(out.loc[off, "osm_edge"].notna().mean()), 1) if off.any() else None
        ),
        "hmm_points_per_s": round(n_points / secs) if secs > 0 else None,
    }
    return out, stats


def agreement(matched: pd.DataFrame, graph: StreetGraph, schedule, n_trips: int = 40, seed: int = 0) -> dict:
    """On on-route points, distance between the HMM's and route projection's snapped spots."""
    rng = np.random.default_rng(seed)
    on = matched[~matched["off_route"]]
    keys = list(on.groupby(["vehicle_id", "trip_id"]).groups)
    pick = [keys[i] for i in rng.choice(len(keys), min(n_trips, len(keys)), replace=False)]
    sigma = max(HMMMatcher.estimate_sigma(on["offset_m"]), 3.0)
    hmm = HMMMatcher(graph, sigma_m=sigma)
    gaps = []
    for k in pick:
        g = on[(on["vehicle_id"] == k[0]) & (on["trip_id"] == k[1])].sort_values("ts")
        if len(g) < 3:
            continue
        path = hmm.match(g["lat"].to_numpy(), g["lon"].to_numpy(), epoch_s(g["ts"]))
        line = schedule.polyline(g["shape_id"].iloc[0])
        plat, plon = line.point_at(g["dist_m"].to_numpy())
        px, py = PROJ.to_xy(plat, plon)
        for c, x, y in zip(path, px, py, strict=True):
            gaps.append(np.hypot(c.x - x, c.y - y) if c is not None else np.nan)
    gaps = np.array(gaps)
    ok = gaps[np.isfinite(gaps)]
    return {
        "points": int(len(gaps)),
        "hmm_found_a_street_pct": round(100 * len(ok) / max(len(gaps), 1), 1),
        "median_gap_m": round(float(np.median(ok)), 1) if len(ok) else None,
        "within_15m_pct": round(100 * float((ok <= 15).mean()), 1) if len(ok) else None,
    }
