"""Measure what real Austin crashes did to the streets buses drive (Stage 5).

For each incident in the recording:
  1. find bus segments within NEAR_M of it (segment midpoints),
  2. build a synthetic-control counterfactual for each from streets >= 1 mile away,
     fit on the 2 h before the crash was first seen,
  3. compare observed speed with the counterfactual while the crash was active,
  4. turn the speed gap into bus-minutes lost: extra minutes per traversal x the buses
     that actually crossed the segment in each 5-minute block,
  5. attach a placebo-in-space range (conformal order statistics over donor streets).

Crashes without enough history before them, or with no bus nearby, are listed with the
reason and no number, never a guess. Ranked by bus-minutes lost; rider-minutes would need
ridership counts, which the open feeds do not include.

    python -m evaluation.impact_report --lake data/lake
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import numpy as np
import pandas as pd

from evaluation.export import iso
from models.impact import SyntheticControl, travel_minutes
from pipeline import lake
from pipeline.geo import haversine_m

log = logging.getLogger(__name__)
NEAR_M = 250
PRE_WINDOW = pd.Timedelta("2h")
MAX_ACTIVE = pd.Timedelta("90min")
BLOCK = "15min"  # a street sees a bus every 15-30 min: 5-min blocks are mostly empty


def coarsen(speeds: pd.DataFrame, block: str = BLOCK) -> pd.DataFrame:
    """Re-block segment speeds, weighting each 5-min speed by the buses behind it.

    Buses per coarse block = the most seen in any 5-min sub-block, not the sum: a bus that
    straddles a 5-min boundary would otherwise count twice.
    """
    s = speeds.assign(block=speeds["block"].dt.floor(block), w=speeds["speed_mph"] * speeds["n_buses"])
    g = s.groupby(["segment_id", "block"], as_index=False).agg(
        w=("w", "sum"), weight=("n_buses", "sum"), n_buses=("n_buses", "max"))
    return g.assign(speed_mph=g["w"] / g["weight"]).drop(columns=["w", "weight"])


def incidents_in_window(inc: pd.DataFrame, data_end: pd.Timestamp) -> pd.DataFrame:
    g = inc.sort_values("first_seen").groupby("incident_id")
    one = g.agg(issue=("issue", "first"), address=("address", "first"), lat=("lat", "first"),
                lon=("lon", "first"), start=("first_seen", "min"), last_seen=("last_seen", "max"),
                published=("published", "first"))
    # published before the recording began: it started earlier than we first saw it
    one["start"] = one[["start", "published"]].min(axis=1)
    end = one[["last_seen"]].assign(cap=one["start"] + MAX_ACTIVE).min(axis=1)
    one["end"] = end.where(end <= data_end, data_end)
    return one.reset_index()


def street_cells(segments: pd.DataFrame) -> pd.DataFrame:
    """Map each route-shape segment to a shared street cell: ~280 m grid square x direction.

    Routes that share a street have separate segments (one per shape). Merging them pools
    every bus that drove that stretch in that direction, which is what synthetic control
    needs: a speed reading in most 15-minute blocks.
    """
    rows = []
    for sid, coords, L in zip(segments["segment_id"], segments["coords"], segments["length_m"], strict=True):
        c = list(coords)
        (lo0, la0), (lo1, la1) = c[0], c[-1]
        mlo, mla = c[len(c) // 2]
        heading = np.degrees(np.arctan2((la1 - la0) * 111.0, (lo1 - lo0) * 96.0)) % 360
        cell = f"{round(mla / 0.0025)}:{round(mlo / 0.003)}:{int(((heading + 45) % 360) // 90)}"
        rows.append((sid, cell, mla, mlo, L))
    m = pd.DataFrame(rows, columns=["segment_id", "cell", "lat", "lon", "length_m"])
    return m


def pool_by_cell(speeds: pd.DataFrame, cells: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Speeds and pseudo-segments keyed by street cell (segment_id column = cell id)."""
    s = speeds.merge(cells[["segment_id", "cell"]], on="segment_id")
    s = s.assign(w=s["speed_mph"] * s["n_buses"])
    g = s.groupby(["cell", "block"], as_index=False).agg(w=("w", "sum"), n_buses=("n_buses", "sum"))
    sp = g.assign(speed_mph=g["w"] / g["n_buses"]).drop(columns="w").rename(columns={"cell": "segment_id"})
    geo = cells.groupby("cell").agg(lat=("lat", "mean"), lon=("lon", "mean"), length_m=("length_m", "median"))
    geo = geo.reset_index().rename(columns={"cell": "segment_id"})
    geo["coords"] = [[(lo, la)] for lo, la in zip(geo["lon"], geo["lat"], strict=True)]
    return sp, geo


def segment_midpoints(segments: pd.DataFrame) -> pd.DataFrame:
    lat, lon = [], []
    for c in segments["coords"]:
        c = list(c)
        lo, la = c[len(c) // 2]
        lat.append(la)
        lon.append(lo)
    return segments.assign(mid_lat=lat, mid_lon=lon)


def bus_minutes(gap: pd.Series, observed: pd.Series, n_buses: pd.Series, length_m: float) -> float:
    obs = observed.reindex(gap.index)
    cf = obs - gap
    extra = travel_minutes(length_m, obs) - travel_minutes(length_m, cf)
    return float((extra * n_buses.reindex(gap.index).fillna(0)).sum())


def run(lake_root: Path) -> dict:
    raw_segments = pd.read_parquet(lake_root / "segments.parquet")
    speeds, segments = pool_by_cell(coarsen(lake.read("segment_speeds", lake_root)), street_cells(raw_segments))
    segments = segment_midpoints(segments)
    inc = lake.read("incident_versions", lake_root)
    data_start, data_end = speeds["block"].min(), speeds["block"].max()
    incidents = incidents_in_window(inc, data_end)
    sc = SyntheticControl(speeds, segments, pre_window="2h")
    seg_len = segments.set_index("segment_id")["length_m"]
    obs_wide = speeds.pivot_table(index="block", columns="segment_id", values="speed_mph")
    nb_wide = speeds.pivot_table(index="block", columns="segment_id", values="n_buses", aggfunc="sum")
    mlat, mlon = segments["mid_lat"].to_numpy(), segments["mid_lon"].to_numpy()
    near_of = {c.incident_id: segments.loc[haversine_m(c.lat, c.lon, mlat, mlon) < NEAR_M, "segment_id"].tolist()
               for c in incidents.itertuples(index=False)}
    near_all = {s for v in near_of.values() for s in v}  # never use a crash street as a donor

    rows = []
    for c in incidents.itertuples(index=False):
        near = near_of[c.incident_id]
        base = {"incident_id": c.incident_id, "issue": c.issue, "address": c.address,
                "start": iso(c.start), "end": iso(c.end), "segments_near": len(near)}
        if not near:
            rows.append(base | {"status": "no bus segment within 250 m"})
            continue
        if c.start - PRE_WINDOW < data_start:
            rows.append(base | {"status": "less than 2 h of recording before the crash"})
            continue
        if c.end <= c.start:
            rows.append(base | {"status": "ended before any speeds were measured"})
            continue
        per_seg, total, lo, hi = [], 0.0, 0.0, 0.0
        for sid in near:
            if sid not in obs_wide.columns:
                continue
            L = float(seg_len[sid])
            est = sc.estimate(c.incident_id, sid, L, c.start, c.end, obs_wide[sid], exclude=near_all)
            gap = est.gap_mph.dropna()
            if not np.isfinite(est.minutes_lost) or gap.empty:
                continue
            bm = bus_minutes(gap, obs_wide[sid], nb_wide[sid], L)
            # placebo noise is in minutes per traversal summed over blocks; turn it into
            # bus-minutes with the (positive) mean buses per block in the crash window
            buses = float(nb_wide[sid].reindex(gap.index).fillna(0).mean())
            per_seg.append({"segment_id": sid, "bus_minutes_lost": round(bm, 2),
                            "mean_gap_mph": round(float(gap.mean()), 2),
                            "pre_fit_rmse_mph": round(float(getattr(est, "pre_rmse_mph", np.nan)), 2),
                            "donors": len(getattr(est, "weights", {}))})
            total += bm
            if np.isfinite(est.low):
                lo += bm + (est.low - est.minutes_lost) * buses
                hi += bm + (est.high - est.minutes_lost) * buses
        if not per_seg:
            rows.append(base | {"status": "no segment had enough donor streets or bus coverage"})
            continue
        rows.append(base | {"status": "measured", "bus_minutes_lost": round(total, 1),
                            "range": [round(lo, 1), round(hi, 1)],
                            "segments": sorted(per_seg, key=lambda s: -s["bus_minutes_lost"])})
    measured = sorted((r for r in rows if r["status"] == "measured"), key=lambda r: -r["bus_minutes_lost"])
    return {
        "data_span_utc": [iso(data_start), iso(data_end)],
        "incidents_seen": len(rows),
        "measured": len(measured),
        "ranking_by_bus_minutes_lost": measured,
        "not_measured": [r for r in rows if r["status"] != "measured"],
        "unit": "street cell (~280 m x direction, all routes pooled); segment_id fields hold cell ids",
        "method": "synthetic control on 15-min blocks (donors >= 1 mile away, 2 h pre-window), "
                  "placebo-in-space range",
    }


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    ap.add_argument("--out", type=Path, default=Path("docs/results/crash_impact.json"))
    args = ap.parse_args(argv)
    res = run(args.lake)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=2, default=str))
    print("incidents", res["incidents_seen"], "measured", res["measured"])
    print("not measured:", pd.Series([r["status"] for r in res["not_measured"]]).value_counts().to_dict())


if __name__ == "__main__":
    main()
