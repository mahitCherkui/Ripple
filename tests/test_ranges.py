import numpy as np
import pandas as pd

from evaluation.score_arrivals import add_ranges


def _rows(n, start, seed, scale=60.0):
    rng = np.random.default_rng(seed)
    issued = pd.Timestamp(start, tz="UTC") + pd.to_timedelta(np.sort(rng.uniform(0, 4 * 3600, n)), unit="s")
    horizon = rng.uniform(60, 1500, n)
    err = rng.normal(0, scale * (1 + horizon / 600), n)  # noise grows with horizon
    mid = issued + pd.to_timedelta(horizon, unit="s")
    half = pd.to_timedelta(0.5 * scale * (1 + horizon / 600), unit="s")  # band deliberately too narrow
    pred_min = horizon / 60
    bucket = pd.cut(pred_min, [0, 3, 7, 15, 25, 45], labels=[0, 5, 10, 20, 30]).astype(float)
    return pd.DataFrame({"issued_at": issued, "actual": mid + pd.to_timedelta(err, unit="s"),
                         "lo": mid - half, "hi": mid + half, "pred_bucket": bucket, "bucket": bucket})


def test_normalized_aci_reaches_target_coverage_with_delayed_feedback():
    cal = _rows(3000, "2026-12-01 10:00", 1)
    test = _rows(8000, "2026-12-01 14:00", 2)
    out = add_ranges(test, "lo", "hi", cal=cal)
    ok = np.isfinite(out["range_s"])
    assert ok.mean() > 0.95  # warm start: ranges from the first prediction
    covered = (out["actual"] >= out["low"]) & (out["actual"] <= out["high"])
    assert 0.76 <= covered[ok].mean() <= 0.84
    for _, g in out[ok].groupby("bucket"):  # honest at every horizon, not just on average
        c = ((g["actual"] >= g["low"]) & (g["actual"] <= g["high"])).mean()
        assert 0.72 <= c <= 0.88


def test_no_range_without_calibration_history():
    test = _rows(50, "2026-12-01 14:00", 3)
    out = add_ranges(test, "lo", "hi", cal=None)
    assert not np.isfinite(out["range_s"].iloc[0])  # nothing learned yet: no promise made
