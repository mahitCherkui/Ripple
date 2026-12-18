"""Error metrics, always reported per horizon and per traffic condition."""

from __future__ import annotations

import numpy as np
import pandas as pd

HORIZON_BINS = [0, 3, 7, 15, 25, 45]
HORIZON_LABELS = [0, 5, 10, 20, 30]  # nominal "N minutes before arrival"


def summarize(err_s: pd.Series) -> dict:
    e = err_s.dropna().to_numpy(dtype=float)
    if len(e) == 0:
        return {"n": 0, "mae_s": None, "median_ae_s": None, "p90_ae_s": None, "bias_s": None}
    a = np.abs(e)
    return {
        "n": int(len(e)),
        "mae_s": round(float(a.mean()), 1),
        "median_ae_s": round(float(np.median(a)), 1),
        "p90_ae_s": round(float(np.quantile(a, 0.9)), 1),
        "bias_s": round(float(e.mean()), 1),  # positive = predicted later than reality
    }


def horizon_bucket(minutes: pd.Series) -> pd.Series:
    return pd.cut(minutes, HORIZON_BINS, labels=HORIZON_LABELS, right=False).astype("float")


def coverage(y, lo, hi) -> float | None:
    y, lo, hi = map(np.asarray, (y, lo, hi))
    ok = ~(np.isnan(y) | np.isnan(lo) | np.isnan(hi))
    if not ok.any():
        return None
    return round(float(((y[ok] >= lo[ok]) & (y[ok] <= hi[ok])).mean()), 4)
