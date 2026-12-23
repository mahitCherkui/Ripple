import pickle

import pandas as pd

from models.conformal import serving_q_norm
from models.registry import MIN_FRESH_ROWS, Registry


class Const:
    """Stand-in model: predicts actual + a fixed error."""

    def __init__(self, err_s):
        self.err_s = err_s


def predict(bundle, rows):
    return rows["actual"] + pd.Timedelta(seconds=bundle["model"].err_s)


def rows(start, n):
    issued = pd.date_range(start, periods=n, freq="5s", tz="UTC")
    return pd.DataFrame({"issued_at": issued, "actual": issued + pd.Timedelta(minutes=5)})


def card(through):
    return {"kind": "test", "trained_through": str(pd.Timestamp(through, tz="UTC"))}


def first_champion(tmp_path, err=40, through="2026-12-18 00:00"):
    reg = Registry(tmp_path / "reg", tmp_path / "live.pkl")
    v = reg.register({"model": Const(err), "q_norm": {}}, card(through))
    d = reg.decide(rows("2026-12-18 00:00", 10), predict)
    assert d.promoted and reg.champion() == v and (tmp_path / "live.pkl").exists()
    return reg, v


def test_new_model_waits_one_hour_then_is_judged_on_rows_neither_saw(tmp_path):
    reg, champ = first_champion(tmp_path)
    better = reg.register({"model": Const(10), "q_norm": {}}, card("2026-12-18 01:00"))
    # same run: the new model is excluded, so nothing is judged yet
    assert reg.decide(rows("2026-12-18 00:00", 2000), predict, exclude=better) is None
    assert reg.champion() == champ
    # next run: rows after 01:00 are unseen by both; the better model wins
    data = rows("2026-12-18 00:00", 3 * 720)  # 3 hours
    newer = reg.register({"model": Const(99), "q_norm": {}}, card("2026-12-18 03:00"))
    d = reg.decide(data, predict, exclude=newer)
    assert d.promoted and d.challenger == better and reg.champion() == better
    assert d.fresh_rows == int((data["issued_at"] > pd.Timestamp("2026-12-18 01:00", tz="UTC")).sum())
    assert (d.challenger_mae_s, d.champion_mae_s) == (10, 40)


def test_worse_model_is_rejected_and_older_waiting_ones_superseded(tmp_path):
    reg, champ = first_champion(tmp_path, err=20)
    old = reg.register({"model": Const(5), "q_norm": {}}, card("2026-12-18 00:30"))
    worse = reg.register({"model": Const(90), "q_norm": {}}, card("2026-12-18 01:00"))
    d = reg.decide(rows("2026-12-18 00:00", 3 * 720), predict)
    assert not d.promoted and d.challenger == worse and reg.champion() == champ
    # the older waiting model is not judged later against stale rows
    assert reg.decide(rows("2026-12-18 00:00", 3 * 720), predict) is None
    assert old in reg._decided()


def test_waits_while_too_few_unseen_rows(tmp_path):
    reg, champ = first_champion(tmp_path)
    reg.register({"model": Const(1), "q_norm": {}}, card("2026-12-18 05:00"))
    few = rows("2026-12-18 05:00", MIN_FRESH_ROWS // 2)
    assert reg.decide(few, predict) is None and reg.champion() == champ


def test_recalibrate_changes_ranges_not_model(tmp_path):
    reg, champ = first_champion(tmp_path)
    reg.recalibrate({5: 0.3}, "test")
    with open(tmp_path / "live.pkl", "rb") as fh:
        live = pickle.load(fh)
    assert live["q_norm"] == {5: 0.3} and live["model"].err_s == 40
    assert reg.card(champ)["calibrations"][-1]["note"] == "test"


def test_rollback_restores_previous_champion(tmp_path):
    reg, a = first_champion(tmp_path, err=40)
    b = reg.register({"model": Const(10), "q_norm": {}}, card("2026-12-18 00:30"))
    assert reg.decide(rows("2026-12-18 00:00", 2 * 720), predict).promoted
    assert reg.champion() == b
    assert reg.rollback() == a and reg.champion() == a


def test_serving_q_never_narrows_and_reaches_target():
    n = 5000
    t = pd.Series(pd.date_range("2026-12-18", periods=n, freq="s", tz="UTC"))
    lo, hi = t - pd.Timedelta(seconds=60), t + pd.Timedelta(seconds=60)
    # truths well inside the band: raw q would be negative; served q is floored at 0
    assert serving_q_norm(t, lo, hi, [5] * n) == {5: 0.0}
    # half the truths 120 s past the band edge: q must widen enough to cover 80%
    off = pd.Series([0] * (n // 2) + [180] * (n // 2))
    y = t + pd.to_timedelta(off, unit="s")
    q = serving_q_norm(y, lo, hi, [5] * n)[5]
    covered = ((y >= lo - pd.Timedelta(seconds=q * 120)) & (y <= hi + pd.Timedelta(seconds=q * 120))).mean()
    assert covered >= 0.8
