"""How a bus's delay changes between now and a later stop, learned from observed arrivals.

The Go engine draws from these tables to answer "will this rider make the connection?", and the
digital twin uses the fitted dynamics. Empirical quantiles, not a bell curve: delays have a long
late tail, and layovers absorb small delays but pass on large ones.

    python -m models.delay_growth --train 2026-12-17 2026-12-18 --out data/engine/delay_backtest.json
    python -m models.delay_growth --out data/engine/delay_model.json     # every recorded day
"""

from __future__ import annotations

import argparse
import io
import json
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from pipeline.gtfs import gtfs_seconds, latest_zip

TZ = "America/Chicago"
LEVELS = [0.005, 0.02, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5,
          0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 0.98, 0.995]
HORIZONS = [120, 300, 600, 900, 1200, 1800, 2700, 3600, 5400]  # upper edges, scheduled seconds ahead
DELAYS = [-300, -120, 0, 120, 300, 600, 1200]                         # edges of the current delay
KNOCK = [-600, -300, 0, 120, 300, 600, 1200]                    # edges of (previous trip's delay - layover)
MIN_ROWS = 150


def service_delay(arr: pd.DataFrame) -> pd.DataFrame:
    """Service date and delay of each arrival. GTFS hours run past 24, so 00:20 may belong to yesterday."""
    loc = arr["actual"].dt.tz_convert(TZ)
    clock = loc.dt.hour * 3600 + loc.dt.minute * 60 + loc.dt.second + loc.dt.microsecond / 1e6
    out = arr.copy()
    out["delay"] = (clock - out["scheduled_s"] + 43200) % 86400 - 43200
    days_over = ((out["scheduled_s"] + out["delay"] - clock) / 86400).round().astype(int)
    out["service_date"] = (loc.dt.normalize().dt.tz_localize(None)
                           - pd.to_timedelta(days_over, unit="D")).dt.strftime("%Y%m%d")
    out["unix"] = out["actual"].astype("datetime64[us, UTC]").astype("int64") / 1e6
    out = out[out["delay"].abs() < 7200]
    # The first stop is where buses wait: we see them pull in, not leave. That is not an arrival.
    return out[out["stop_sequence"] > 1]


def running(z: zipfile.ZipFile, dates: list[str]) -> dict[str, set[str]]:
    """Services that run on each date, from calendar.txt (if any) and calendar_dates.txt."""
    on: dict[str, set[str]] = {d: set() for d in dates}
    names = z.namelist()
    if "calendar.txt" in names:
        c = pd.read_csv(io.TextIOWrapper(z.open("calendar.txt"), encoding="utf-8-sig"), dtype=str)
        for d in dates:
            day = pd.Timestamp(d).day_name().lower()
            on[d] |= set(c.loc[(c[day] == "1") & (c["start_date"] <= d) & (c["end_date"] >= d), "service_id"])
    if "calendar_dates.txt" in names:
        c = pd.read_csv(io.TextIOWrapper(z.open("calendar_dates.txt"), encoding="utf-8-sig"), dtype=str)
        for d, sid, kind in c[c["date"].isin(dates)][["date", "service_id", "exception_type"]].itertuples(index=False):
            (on[d].add if kind == "1" else on[d].discard)(sid)
    return on


def blocks(zip_path: Path, dates: list[str]) -> pd.DataFrame:
    """Each trip's layover after the same bus's previous trip, day by day.

    Several services run on one day and a bus moves between them, so the chain is the block over
    everything that runs that day, never one service's part of it.
    """
    with zipfile.ZipFile(zip_path) as z:
        def read(name, cols):
            return pd.read_csv(io.TextIOWrapper(z.open(name), encoding="utf-8-sig"), usecols=cols, dtype=str)
        trips = read("trips.txt", ["trip_id", "block_id", "service_id", "route_id"])
        st = read("stop_times.txt", ["trip_id", "arrival_time", "stop_sequence", "stop_id"])
        on = running(z, dates)
    st["s"], st["q"] = gtfs_seconds(st["arrival_time"]), st["stop_sequence"].astype(int)
    st = st.sort_values(["trip_id", "q"])
    ends = st.groupby("trip_id").agg(start=("s", "first"), end=("s", "last"), last_q=("q", "last"))
    pattern = st.groupby("trip_id")["stop_id"].agg(",".join)
    t = trips.join(ends, on="trip_id").join(pattern.rename("pattern"), on="trip_id").dropna()
    t["pattern"] = t["route_id"] + ":" + t["pattern"].factorize()[0].astype(str)
    t = pd.concat([t[t["service_id"].isin(on[d])].assign(service_date=d) for d in dates], ignore_index=True)
    t = t.sort_values(["service_date", "block_id", "start"])
    g = t.groupby(["service_date", "block_id"])
    t["prev_trip"], t["layover"] = g["trip_id"].shift(), t["start"] - g["end"].shift()
    return t


def table(values: np.ndarray, groups: np.ndarray, n: int, parent: np.ndarray) -> list[list[float]]:
    """Quantiles per group, pulled toward the parent's where the group is thin."""
    out = []
    for k in range(n):
        v = values[groups == k]
        w = min(1.0, len(v) / MIN_ROWS)
        q = np.quantile(v, LEVELS) if len(v) else parent
        out.append([round(float(x), 1) for x in w * q + (1 - w) * parent])
    return out


def pairs(a: pd.DataFrame, max_ahead: int = 60) -> pd.DataFrame:
    """Every (stop now, later stop of the same trip): what was the delay, and what did it become?"""
    a = a.sort_values(["service_date", "trip_id", "stop_sequence"])
    g = a.groupby(["service_date", "trip_id"], sort=False)
    parts = []
    for k in [1, 2, 3, 4, 6, 8, 11, 15, 20, 26, 33, 42, 52, max_ahead]:
        p = pd.DataFrame({"d0": a["delay"], "h": g["scheduled_s"].shift(-k) - a["scheduled_s"],
                          "d1": g["delay"].shift(-k)}).dropna()
        parts.append(p[p["h"] > 0])
    return pd.concat(parts, ignore_index=True)


def fit(arr: pd.DataFrame, trips: pd.DataFrame) -> dict:
    p = pairs(arr)
    grow = (p["d1"] - p["d0"]).to_numpy()
    h = np.searchsorted(HORIZONS, p["h"]).clip(max=len(HORIZONS) - 1)
    d = np.searchsorted(DELAYS, p["d0"])
    growth = []
    for k in range(len(HORIZONS)):
        m = h == k
        parent = np.quantile(grow[m], LEVELS) if m.any() else np.zeros(len(LEVELS))
        growth.append(table(grow[m], d[m], len(DELAYS) + 1, parent))
    centre = [float(p["h"][h == k].mean()) if (h == k).any() else float(HORIZONS[k]) for k in range(len(HORIZONS))]

    ends = arr.sort_values("stop_sequence").groupby(["service_date", "trip_id"]).agg(
        first_q=("stop_sequence", "first"), d_first=("delay", "first"),
        seen_q=("stop_sequence", "last"), d_last=("delay", "last"), vehicle=("vehicle_id", "first")).reset_index()
    ends = ends.merge(trips[["service_date", "trip_id", "prev_trip", "layover", "last_q"]],
                      on=["service_date", "trip_id"])
    starts = ends[ends["first_q"] <= 4]
    link = starts.merge(ends[["service_date", "trip_id", "d_last", "seen_q", "last_q", "vehicle"]],
                        left_on=["service_date", "prev_trip"], right_on=["service_date", "trip_id"],
                        suffixes=("", "_p"))
    link = link[(link["seen_q_p"] >= link["last_q_p"] - 3) & (link["layover"] < 3600)]
    same = float((link["vehicle"] == link["vehicle_p"]).mean()) if len(link) else float("nan")
    link = link[link["vehicle"] == link["vehicle_p"]]
    knock = (link["d_last_p"] - link["layover"]).to_numpy()
    over = link["d_first"].to_numpy() - np.maximum(0, knock)
    base = np.quantile(starts["d_first"], LEVELS)
    start = table(over, np.searchsorted(KNOCK, knock), len(KNOCK) + 1, np.quantile(over, LEVELS))
    return {
        "levels": LEVELS, "horizons": centre, "delays": DELAYS, "growth": growth,
        "knock": KNOCK, "start": start, "start_unknown": [round(float(x), 1) for x in base],
        "dynamics": dynamics(arr, trips),
        "trained_on": sorted(arr["service_date"].unique().tolist()),
        "rows": {"arrivals": len(arr), "growth_pairs": len(p), "block_links": len(link)},
        "same_vehicle_share": round(same, 4),
    }


def dynamics(arr: pd.DataFrame, trips: pd.DataFrame) -> dict:
    """Hop-by-hop behaviour for the twin: how lateness recovers and how a gap ahead slows a bus.

    delta = a*run + recover*late + gap*(headway/scheduled headway - 1), by least squares.
    """
    a = arr.merge(trips[["service_date", "trip_id", "pattern"]], on=["service_date", "trip_id"])
    a = a.sort_values(["service_date", "pattern", "stop_sequence", "scheduled_s"])
    g = a.groupby(["service_date", "pattern", "stop_sequence"], sort=False)
    a["sched_headway"], a["headway"] = g["scheduled_s"].diff(), g["unix"].diff()
    a = a.sort_values(["service_date", "trip_id", "stop_sequence"])
    g = a.groupby(["service_date", "trip_id"], sort=False)
    a["run"], a["delta"] = g["scheduled_s"].shift(-1) - a["scheduled_s"], g["delay"].shift(-1) - a["delay"]
    a["step"] = g["stop_sequence"].shift(-1) - a["stop_sequence"]
    a = a[(a["step"] == 1) & (a["run"] > 0) & (a["run"] < 600)]
    x = a[a["sched_headway"].between(300, 2400) & a["headway"].between(0, 7200)]
    ratio = (x["headway"] / x["sched_headway"] - 1).clip(-1, 1.5)
    late = x["delay"].clip(0, 1200) * x["run"] / 60
    design = np.column_stack([x["run"], late, ratio])
    y = x["delta"].clip(*x["delta"].quantile([0.005, 0.995]))
    coef, *_ = np.linalg.lstsq(design, y, rcond=None)
    resid = (y - design @ coef).to_numpy()
    # a slow trip stays slow: split the noise into a per-trip rate and a per-hop part
    key = x["service_date"] + x["trip_id"]
    by_trip = pd.DataFrame({"k": key.to_numpy(), "r": resid, "run": x["run"].to_numpy()}).groupby("k").sum()
    n = key.map(key.value_counts())
    rate = (by_trip["r"] / by_trip["run"])[key[n >= 10].unique()]
    hop = resid - (key.map(by_trip["r"] / by_trip["run"]).to_numpy() * x["run"].to_numpy())
    boot = []
    rng = np.random.default_rng(0)
    trips_u = key.unique()
    codes = key.factorize()[0]
    for _ in range(100):  # resample whole trips: hops of one trip are not independent
        w = np.bincount(rng.integers(0, len(trips_u), len(trips_u)), minlength=len(trips_u))[codes]
        s = np.sqrt(w)[:, None]
        boot.append(np.linalg.lstsq(design * s, y.to_numpy() * s[:, 0], rcond=None)[0])
    lo, hi = np.quantile(np.array(boot), [0.025, 0.975], axis=0)
    return {
        "drift_per_s": round(float(coef[0]), 5), "recover_per_min": round(float(coef[1]), 5),
        "gap_s": round(float(coef[2]), 3),
        "ci95": {"recover_per_min": [round(float(lo[1]), 5), round(float(hi[1]), 5)],
                 "gap_s": [round(float(lo[2]), 3), round(float(hi[2]), 3)]},
        "trip_rate": [round(float(v), 5) for v in np.quantile(rate, LEVELS)],
        "hop_noise": [round(float(v), 2) for v in np.quantile(hop, LEVELS)],
        "hops": len(resid),
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--lake", type=Path, default=Path("data/lake"))
    ap.add_argument("--train", nargs="*", help="service dates to learn from (default: all)")
    ap.add_argument("--out", type=Path, default=Path("data/engine/delay_model.json"))
    ap.add_argument("--arrivals", type=Path, help="also write every arrival as CSV for the engine's backtests")
    args = ap.parse_args(argv)
    arr = service_delay(pd.read_parquet(args.lake / "actual_arrivals"))
    trips = blocks(latest_zip(args.raw), sorted(arr["service_date"].unique()))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.arrivals:
        tmp = args.arrivals.with_suffix(".tmp")
        arr.sort_values("unix")[["service_date", "trip_id", "stop_sequence", "unix", "delay", "vehicle_id"]].to_csv(
            tmp, index=False, float_format="%.0f")
        tmp.replace(args.arrivals)
    use = arr
    if args.train:
        use = arr[arr["service_date"].isin([d.replace("-", "") for d in args.train])]
    m = fit(use, trips)
    tmp = args.out.with_suffix(".tmp")  # the running engine may read it at any moment
    tmp.write_text(json.dumps(m))
    tmp.replace(args.out)
    print(json.dumps({k: m[k] for k in ("trained_on", "rows", "same_vehicle_share", "dynamics")}, indent=1))


if __name__ == "__main__":
    main()
