import numpy as np
import pandas as pd

from models.blend import apply, blend_band, fit_weights, rolling_blend


def _rows(hours=12, seed=0):
    rng = np.random.default_rng(seed)
    n = hours * 600
    issued = pd.Series(pd.date_range("2026-12-18", periods=n, freq="6s", tz="UTC"))
    actual = issued + pd.Timedelta(minutes=10)
    # model runs late, CapMetro early, with independent noise: a blend should beat both
    ml = actual + pd.to_timedelta(60 + rng.normal(0, 30, n), unit="s")
    cm = actual + pd.to_timedelta(-90 + rng.normal(0, 30, n), unit="s")
    return pd.DataFrame({"issued_at": issued, "actual": actual, "ml_predicted": ml, "capmetro": cm,
                         "pred_bucket": 10})


def mae(pred, actual):
    return (pred - actual).dt.total_seconds().abs().mean()


def test_weights_cancel_opposite_biases():
    t = _rows()
    w = fit_weights((t.ml_predicted - t.actual).dt.total_seconds(), (t.capmetro - t.actual).dt.total_seconds(),
                    t.pred_bucket)
    assert 0.5 < w[10] < 0.7  # 60 s late vs 90 s early: about 0.6 on the model


def test_weight_zero_is_capmetro_and_one_is_model():
    t = _rows(1)
    assert (apply(t.ml_predicted, t.capmetro, pd.Series(0.0, index=t.index)) - t.capmetro).abs().max() \
        < pd.Timedelta("1ms")
    assert (apply(t.ml_predicted, t.capmetro, pd.Series(1.0, index=t.index)) == t.ml_predicted).all()
    t.loc[0, "capmetro"] = pd.NaT  # no CapMetro estimate: keep the model's
    assert apply(t.ml_predicted, t.capmetro, pd.Series(0.0, index=t.index))[0] == t.ml_predicted[0]


def test_rolling_blend_beats_both_and_never_peeks():
    t = _rows()
    b = rolling_blend(t)
    later = t.issued_at >= t.issued_at.min() + pd.Timedelta("3h")
    assert mae(b[later], t.actual[later]) < min(mae(t.ml_predicted[later], t.actual[later]),
                                               mae(t.capmetro[later], t.actual[later]))
    assert (b[~later] == t.ml_predicted[~later]).all()  # warm-up: no history yet, model only
    # changing outcomes in the future must not change earlier blended predictions
    t2 = t.copy()
    future = t2.issued_at >= t2.issued_at.min() + pd.Timedelta("9h")
    t2.loc[future, "capmetro"] = t2.loc[future, "actual"] + pd.Timedelta(minutes=30)
    b2 = rolling_blend(t2)
    before = t.issued_at < t.issued_at.min() + pd.Timedelta("9h")
    assert (b[before] == b2[before]).all()


def test_band_moves_with_the_middle():
    t = _rows(1)
    band = pd.DataFrame({"ml_predicted": t.ml_predicted, "ml_low": t.ml_predicted - pd.Timedelta(60),
                         "ml_high": t.ml_predicted + pd.Timedelta(seconds=90)})
    out = blend_band(band, t.capmetro, t.pred_bucket, {10: 0.5})
    assert ((out.ml_high - out.ml_low) == (band.ml_high - band.ml_low)).all()
    assert ((out.ml_predicted >= out.ml_low) & (out.ml_predicted <= out.ml_high)).all()
