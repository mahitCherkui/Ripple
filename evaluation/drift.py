"""Drift monitoring: is the latest hour still like the data the model learned from?

Two kinds of drift, checked every hourly refresh on the replayed predictions:

* input drift: Population Stability Index (PSI) of each model input, newest hour vs the
  reference period (everything before it). Bins are reference deciles, so PSI is
  scale-free. Rule of thumb: < 0.1 stable, 0.1-0.25 watch, > 0.25 drifted.
* performance drift: Ripple and CapMetro MAE per hour. Ripple's lead over CapMetro in the
  newest hour is compared with its lead over the reference period, so a hard hour (rush,
  rain, a big crash) that hurts both is not mistaken for the model decaying.

Writes docs/results/drift.json; `status` is ok / watch / drifted.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from pipeline import lake

WATCH, DRIFT = 0.10, 0.25
INPUTS = ["recent_share", "stops_ahead", "pace_ratio", "delay_now_s", "crash_on_path", "horizon_min"]
MIN_ROWS = 500


def psi(ref: np.ndarray, cur: np.ndarray, bins: int = 10) -> float | None:
    ref, cur = ref[np.isfinite(ref)], cur[np.isfinite(cur)]
    if len(ref) < MIN_ROWS or len(cur) < MIN_ROWS:
        return None
    edges = np.unique(np.quantile(ref, np.linspace(0, 1, bins + 1)))
    if len(edges) < 3:  # (near-)constant input: compare the share at the common value
        same_ref, same_cur = np.mean(ref == edges[0]), np.mean(cur == edges[0])
        p, q = np.array([same_ref, 1 - same_ref]), np.array([same_cur, 1 - same_cur])
    else:
        edges[0], edges[-1] = -np.inf, np.inf
        p = np.histogram(ref, edges)[0] / len(ref)
        q = np.histogram(cur, edges)[0] / len(cur)
    p, q = np.clip(p, 1e-4, None), np.clip(q, 1e-4, None)
    return float(np.sum((q - p) * np.log(q / p)))


def level(v: float | None) -> str:
    return "n/a" if v is None else "drifted" if v > DRIFT else "watch" if v > WATCH else "ok"


WINDOW = pd.Timedelta("1h")


def drift(r: pd.DataFrame, test: pd.DataFrame | None = None, window: pd.Timedelta = WINDOW) -> dict:
    """r: replay rows (model inputs). test: held-out rows with the trained model's
    predictions (ml_predicted); performance drift is measured on those when given."""
    r = r.dropna(subset=["actual", "capmetro"])
    end = r["issued_at"].max()
    cur, ref = r[r["issued_at"] > end - window], r[r["issued_at"] <= end - window]
    inputs = {c: (None if c not in r else psi(ref[c].to_numpy(float), cur[c].to_numpy(float))) for c in INPUTS}
    model = "physics (replay)"
    if test is not None and len(test):
        t = test.dropna(subset=["actual", "capmetro", "ml_predicted"])
        r = t.assign(ripple_err_s=(t["ml_predicted"] - t["actual"]).dt.total_seconds(),
                     capmetro_err_s=(t["capmetro"] - t["actual"]).dt.total_seconds())
        end = r["issued_at"].max()
        cur, ref = r[r["issued_at"] > end - window], r[r["issued_at"] <= end - window]
        model = "trained (held-out rows)"
    hourly = (r.assign(hour=r["issued_at"].dt.floor("h"))
              .groupby("hour").agg(n=("ripple_err_s", "size"),
                                   ripple_mae_s=("ripple_err_s", lambda e: e.abs().mean()),
                                   capmetro_mae_s=("capmetro_err_s", lambda e: e.abs().mean()),
                                   ripple_bias_s=("ripple_err_s", "mean")))
    hourly = hourly[hourly["n"] >= MIN_ROWS].round(1)

    # Compare at the reference's horizon mix: the newest hour is right-censored (only
    # buses that already arrived are scored), so it over-represents short horizons.
    weights = ref["bucket"].value_counts(normalize=True) if "bucket" in ref else None

    def lead(d):
        if not len(d):
            return None
        if weights is None or "bucket" not in d:
            return float(1 - d["ripple_err_s"].abs().mean() / d["capmetro_err_s"].abs().mean())
        g = d.groupby("bucket")[["ripple_err_s", "capmetro_err_s"]].agg(lambda e: e.abs().mean())
        w = weights.reindex(g.index).fillna(0)
        if w.sum() == 0:
            return None
        w = w / w.sum()
        return float(1 - (g["ripple_err_s"] * w).sum() / (g["capmetro_err_s"] * w).sum())

    lead_ref, lead_cur = lead(ref), lead(cur)
    perf = "n/a"
    if lead_ref is not None and lead_cur is not None and len(cur) >= MIN_ROWS:
        drop = lead_ref - lead_cur  # fraction points of the lead lost
        perf = "drifted" if drop > 0.10 else "watch" if drop > 0.05 else "ok"
    levels = [level(v) for v in inputs.values()] + [perf]
    status = "drifted" if "drifted" in levels else "watch" if "watch" in levels else "ok"
    return {
        "status": status,
        "window": {"from": str(end - window), "to": str(end), "rows": int(len(cur)), "reference_rows": int(len(ref))},
        "input_psi": {c: {"psi": None if v is None else round(v, 4), "level": level(v)} for c, v in inputs.items()},
        "performance": {"model": model, "horizon_mix": "reference",
                        "lead_over_capmetro_reference": None if lead_ref is None else round(lead_ref, 4),
                        "lead_over_capmetro_latest": None if lead_cur is None else round(lead_cur, 4),
                        "level": perf},
        "hourly": [{"hour": str(h), **{k: (int(v) if k == "n" else float(v)) for k, v in row.items()}}
                   for h, row in hourly.iterrows()],
        "thresholds": {"psi_watch": WATCH, "psi_drifted": DRIFT, "lead_drop_watch": 0.05, "lead_drop_drifted": 0.10},
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    ap.add_argument("--out", type=Path, default=Path("docs/results/drift.json"))
    args = ap.parse_args(argv)
    test_f = args.lake / "arrival_test_rows.parquet"
    res = drift(pd.read_parquet(args.lake / "arrival_replay.parquet"),
                pd.read_parquet(test_f) if test_f.exists() else None)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=2))
    print(json.dumps({k: res[k] for k in ("status", "input_psi", "performance")}, indent=1))


if __name__ == "__main__":
    main()
