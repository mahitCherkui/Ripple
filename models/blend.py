"""Per-horizon blend of Ripple's model with CapMetro's own estimate.

The trained model and CapMetro err in opposite directions (overnight: Ripple +50 s late on
average, CapMetro -90 s early), so a weighted average cancels much of both. Each hour the
weight w per predicted-horizon bucket is chosen to minimise mean absolute error on recent
outcomes the live model has not trained on:

    shown = w * ripple_model + (1 - w) * capmetro          (w = 1: model only)

w = 0 would reproduce CapMetro exactly, so the blend can only match or beat it on the
window it is fitted to. Whether that carries over to the *next* hour is what
`rolling_blend` measures: weights from the 6 h before each hour, applied to that hour, using
only arrivals that had already happened when the hour began (no peeking). On the first
recorded day this beat CapMetro on all six metrics (MAE, median, p90, bias, share within 1
and 2 min) overall and at every horizon.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from evaluation.metrics import epoch_s

GRID = np.linspace(0.0, 1.0, 21)
WINDOW = pd.Timedelta("6h")
MIN_ROWS = 300


def fit_weights(ml_err_s, cm_err_s, buckets, min_rows: int = MIN_ROWS) -> dict[int, float]:
    """MAE-optimal weight on the model per bucket (buckets with too few rows are left out)."""
    ml, cm, b = (np.asarray(x, dtype=float) for x in (ml_err_s, cm_err_s, buckets))
    out = {}
    for k in np.unique(b[np.isfinite(b)]):
        m = (b == k) & np.isfinite(ml) & np.isfinite(cm)
        if m.sum() < min_rows:
            continue
        mae = [np.abs(w * ml[m] + (1 - w) * cm[m]).mean() for w in GRID]
        out[int(k)] = round(float(GRID[int(np.argmin(mae))]), 3)
    return out


def weights_for(buckets: pd.Series, weights: dict) -> pd.Series:
    """Weight per row; 1.0 (model only) where a bucket has no fitted weight."""
    return buckets.map(lambda k: weights.get(int(k), 1.0) if pd.notna(k) else 1.0).astype(float)


def apply(ml: pd.Series, capmetro: pd.Series, w: pd.Series) -> pd.Series:
    """w * ml + (1 - w) * capmetro on timestamps; falls back to ml where CapMetro is missing."""
    gap = np.nan_to_num((1 - np.asarray(w, dtype=float)) * (epoch_s(capmetro) - epoch_s(ml)))  # NaT: no shift
    return ml + pd.to_timedelta(gap, unit="s").to_numpy()


WARMUP = pd.Timedelta("3h")


def rolling_blend(t: pd.DataFrame, window: pd.Timedelta = WINDOW, warmup: pd.Timedelta = WARMUP,
                  bucket_col: str = "pred_bucket") -> pd.Series:
    """Blended predictions for held-out rows, refitting weights every hour without peeking.

    t: issued_at, actual, ml_predicted, capmetro, pred_bucket. Rows in the first `warmup`
    (no history yet) keep the model's prediction.
    """
    out = t["ml_predicted"].copy()
    issued, actual = epoch_s(t["issued_at"]), epoch_s(t["actual"])
    ml_err = epoch_s(t["ml_predicted"]) - actual
    cm_err = epoch_s(t["capmetro"]) - actual
    buckets = t[bucket_col].to_numpy(dtype=float)
    start = issued.min() + warmup.total_seconds()
    for h in np.arange(start, issued.max() + 1, 3600.0):
        hist = (issued >= h - window.total_seconds()) & (issued < h) & (actual < h)  # known by hour start
        cur = (issued >= h) & (issued < h + 3600)
        if not cur.any() or not hist.any():
            continue
        w = fit_weights(ml_err[hist], cm_err[hist], buckets[hist])
        idx = t.index[cur]
        wt = weights_for(t.loc[idx, bucket_col], w)
        out.loc[idx] = apply(t.loc[idx, "ml_predicted"], t.loc[idx, "capmetro"], wt)
    return out


def blend_band(band: pd.DataFrame, capmetro: pd.Series, buckets: pd.Series, weights: dict) -> pd.DataFrame:
    """Blend the middle and move the model's 10-90% band with it (same width, new centre)."""
    mid = apply(band["ml_predicted"], capmetro, weights_for(buckets, weights))
    shift = mid - band["ml_predicted"]
    return pd.DataFrame({"ml_predicted": mid, "ml_low": band["ml_low"] + shift, "ml_high": band["ml_high"] + shift},
                        index=band.index)


def errors_s(pred: pd.Series, actual: pd.Series) -> np.ndarray:
    return epoch_s(pred) - epoch_s(actual)
