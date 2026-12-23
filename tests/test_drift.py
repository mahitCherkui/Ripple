import numpy as np
import pandas as pd

from evaluation.drift import drift, psi


def test_psi_zero_for_same_and_large_for_shifted():
    rng = np.random.default_rng(0)
    a = rng.normal(0, 1, 5000)
    assert psi(a, rng.normal(0, 1, 5000)) < 0.02
    assert psi(a, rng.normal(1.5, 1, 5000)) > 0.25
    assert psi(a, a[:10]) is None  # too few rows to judge


def _rows(start, hours, ripple_err, bucket):
    issued = pd.date_range(start, periods=hours * 1000, freq="3600ms", tz="UTC")
    actual = issued + pd.Timedelta(minutes=10)
    n = len(issued)
    return pd.DataFrame({"issued_at": issued, "actual": actual, "capmetro": actual + pd.Timedelta(seconds=100),
                         "ml_predicted": actual + pd.Timedelta(seconds=ripple_err), "bucket": bucket,
                         "recent_share": np.linspace(0, 1, n), "delay_now_s": np.linspace(0, 60, n) % 60,
                         "ripple_err_s": float(ripple_err), "capmetro_err_s": 100.0})


def test_decay_flagged_but_horizon_mix_change_is_not():
    ref = pd.concat([_rows("2026-12-18 00:00", 2, 50, 5), _rows("2026-12-18 00:00", 2, 80, 20)])
    # latest hour: same per-horizon errors, but mostly short horizons (censoring) -> ok
    mix = pd.concat([ref, _rows("2026-12-18 02:00", 1, 50, 5)])
    assert drift(mix, mix)["performance"]["level"] == "ok"
    # latest hour: the model got worse at the same horizons -> drifted
    worse = pd.concat([ref, _rows("2026-12-18 02:00", 1, 95, 5), _rows("2026-12-18 02:00", 1, 95, 20)])
    assert drift(worse, worse)["performance"]["level"] == "drifted"
