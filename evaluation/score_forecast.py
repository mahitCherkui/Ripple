"""Score Austin street-speed forecasts 15, 30 and 60 minutes ahead (Stage 3).

Plan target: the forecast "beats both simple versions at all three times". This scores:

* persistence      "same as now": the last speed known at issue time
* historical       "usual for this hour": median for segment x day type x 15-min slot,
                   fit only on blocks before the test period
* blend            persistence decaying into historical with the horizon, weights fit on
                   the training period (a tiny, honest model to beat before the GNN)

Rules: a block counts as known 7.5 min after it starts (BLOCK_KNOWN_AFTER); only real
observed speeds are scored, never filled ones; train/test split by time; results are
reported separately for segments that had a bus in the last 15 min ("fresh") and those
that did not ("stale"), since the hard case is a street with no recent bus.

    python -m evaluation.score_forecast --lake data/lake
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from models.arrival import BLOCK_KNOWN_AFTER
from models.baselines import HistoricalAverage
from pipeline import lake

HORIZONS_MIN = (15, 30, 60)


def last_known(speeds: pd.DataFrame, issue_times: pd.DatetimeIndex) -> pd.DataFrame:
    """For each issue time and segment: last known speed and how old it is."""
    s = speeds[["segment_id", "block", "speed_mph"]].copy()
    s["known_at"] = s["block"] + BLOCK_KNOWN_AFTER
    s = s.sort_values("known_at")
    q = pd.DataFrame({"issued_at": issue_times}).sort_values("issued_at")
    out = []
    for seg, g in s.groupby("segment_id", sort=False):
        m = pd.merge_asof(q, g[["known_at", "speed_mph", "block"]], left_on="issued_at", right_on="known_at",
                          direction="backward")
        m["segment_id"] = seg
        out.append(m.dropna(subset=["speed_mph"]))
    if not out:
        return pd.DataFrame(columns=["issued_at", "segment_id", "last_mph", "age_min"])
    lk = pd.concat(out, ignore_index=True)
    lk["age_min"] = (lk["issued_at"] - lk["block"]).dt.total_seconds() / 60
    return lk.rename(columns={"speed_mph": "last_mph"})[["issued_at", "segment_id", "last_mph", "age_min"]]


def build_rows(speeds: pd.DataFrame, step: str = "15min") -> pd.DataFrame:
    """One row per (issue time, segment, horizon) whose target block was really observed."""
    t0, t1 = speeds["block"].min() + pd.Timedelta("20min"), speeds["block"].max()
    issue = pd.date_range(t0.ceil(step), t1, freq=step, tz="UTC")
    lk = last_known(speeds, issue)
    truth = speeds.set_index(["segment_id", "block"])["speed_mph"]
    rows = []
    for h in HORIZONS_MIN:
        r = lk.copy()
        r["horizon_min"] = h
        r["target_block"] = (r["issued_at"] + pd.Timedelta(minutes=h)).dt.floor("5min")
        idx = pd.MultiIndex.from_frame(r[["segment_id", "target_block"]])
        r["actual"] = truth.reindex(idx).to_numpy()
        rows.append(r.dropna(subset=["actual"]))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


def fit_blend(train: pd.DataFrame) -> dict:
    """Weight on persistence per horizon, minimizing absolute error on the training rows."""
    w = {}
    for h, g in train.groupby("horizon_min"):
        grid = np.linspace(0, 1, 21)
        errs = [np.abs(a * g["last_mph"] + (1 - a) * g["hist_mph"] - g["actual"]).mean() for a in grid]
        w[int(h)] = float(grid[int(np.argmin(errs))])
    return w


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    ap.add_argument("--out", type=Path, default=Path("docs/results/forecast_austin.json"))
    ap.add_argument("--train-frac", type=float, default=0.6)
    args = ap.parse_args(argv)

    speeds = lake.read("segment_speeds", args.lake)
    speeds = speeds[speeds["n_buses"] >= 1]
    cut = speeds["block"].sort_values().iloc[int(len(speeds) * args.train_frac)]
    known = speeds["block"] + BLOCK_KNOWN_AFTER
    rows = build_rows(speeds)
    # blend weights are tuned on the last 30% of the pre-cut period, with a historical
    # model fit only on what came before it, so the tuning rows are out of sample
    pre = speeds[known <= cut]
    tune_from = pre["block"].sort_values().iloc[int(len(pre) * 0.7)] if len(pre) else cut
    hist_tune = HistoricalAverage(min_obs=1).fit(speeds[known <= tune_from])
    tune = rows[(rows["issued_at"] >= tune_from) & ((rows["target_block"] + BLOCK_KNOWN_AFTER) <= cut)].copy()
    tune["hist_mph"] = hist_tune.predict_frame(tune["segment_id"], tune["target_block"])["pred"].to_numpy()
    w = fit_blend(tune) if len(tune) else {h: 0.5 for h in HORIZONS_MIN}

    hist = HistoricalAverage(min_obs=1).fit(pre)  # for the test period: everything before the cut
    test = rows[rows["issued_at"] >= cut].copy()
    test["hist_mph"] = hist.predict_frame(test["segment_id"], test["target_block"])["pred"].to_numpy()
    a = test["horizon_min"].map(lambda h: w.get(int(h), 0.5))
    test["blend_mph"] = a * test["last_mph"] + (1 - a) * test["hist_mph"]
    test["fresh"] = test["age_min"] <= 15

    def block(g):
        out = {"n": int(len(g))}
        for name, col in (("persistence", "last_mph"), ("historical", "hist_mph"), ("blend", "blend_mph")):
            out[name] = round(float((g[col] - g["actual"]).abs().mean()), 2) if len(g) else None
        return out

    res = {
        "unit": "mph (mean absolute error)",
        "data_span_utc": [str(speeds["block"].min()), str(speeds["block"].max())],
        "test_from": str(cut),
        "blend_weight_on_persistence": w,
        "by_horizon": {int(h): block(g) for h, g in test.groupby("horizon_min")},
        "by_horizon_fresh": {int(h): block(g) for h, g in test[test["fresh"]].groupby("horizon_min")},
        "by_horizon_stale": {int(h): block(g) for h, g in test[~test["fresh"]].groupby("horizon_min")},
        "note": "Austin speeds come from bus GPS; most segments have no bus most of the time, so "
                "'stale' rows are the realistic hard case. Needs days of data to be meaningful.",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
