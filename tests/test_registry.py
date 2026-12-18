import pandas as pd

from models.registry import MIN_FRESH_ROWS, Registry


def _rows(start, n, err_s):
    issued = pd.date_range(start, periods=n, freq="10s", tz="UTC")
    actual = issued + pd.Timedelta(minutes=5)
    return pd.DataFrame({"issued_at": issued, "actual": actual,
                         "challenger_pred": actual + pd.Timedelta(seconds=err_s)})


class Const:
    """Stand-in model: predicts actual + a fixed error."""

    def __init__(self, err_s):
        self.err_s = err_s


def predict(bundle, rows):
    return rows["actual"] + pd.Timedelta(seconds=bundle["model"].err_s)


def _card(through):
    return {"kind": "test", "trained_through": str(pd.Timestamp(through, tz="UTC"))}


def test_first_model_is_promoted_and_copied_live(tmp_path):
    reg = Registry(tmp_path / "reg", tmp_path / "live.pkl")
    v = reg.register({"model": Const(30)}, _card("2026-12-18 00:00"))
    d = reg.decide(v, _rows("2026-12-18 01:00", MIN_FRESH_ROWS, 30), predict)
    assert d.promoted and reg.champion() == v and (tmp_path / "live.pkl").exists()


def test_worse_challenger_is_rejected_on_fresh_rows(tmp_path):
    reg = Registry(tmp_path / "reg", tmp_path / "live.pkl")
    champ = reg.register({"model": Const(20)}, _card("2026-12-18 00:00"))
    reg.decide(champ, _rows("2026-12-18 01:00", MIN_FRESH_ROWS, 20), predict)
    worse = reg.register({"model": Const(90)}, _card("2026-12-18 02:00"))
    d = reg.decide(worse, _rows("2026-12-18 01:00", 2 * MIN_FRESH_ROWS, 90), predict)
    assert not d.promoted and reg.champion() == champ
    assert d.challenger_mae_s == 90 and d.champion_mae_s == 20


def test_too_few_fresh_rows_keeps_champion(tmp_path):
    reg = Registry(tmp_path / "reg", tmp_path / "live.pkl")
    champ = reg.register({"model": Const(20)}, _card("2026-12-18 05:00"))
    reg.decide(champ, _rows("2026-12-18 06:00", MIN_FRESH_ROWS, 20), predict)
    better = reg.register({"model": Const(5)}, _card("2026-12-18 06:00"))
    # every scored row was issued before the champion's training ended: nothing fresh
    d = reg.decide(better, _rows("2026-12-18 03:00", MIN_FRESH_ROWS, 5), predict)
    assert not d.promoted and d.fresh_rows == 0


def test_rollback_restores_previous_champion(tmp_path):
    reg = Registry(tmp_path / "reg", tmp_path / "live.pkl")
    a = reg.register({"model": Const(40)}, _card("2026-12-18 00:00"))
    reg.decide(a, _rows("2026-12-18 01:00", MIN_FRESH_ROWS, 40), predict)
    b = reg.register({"model": Const(10)}, _card("2026-12-18 00:30"))
    assert reg.decide(b, _rows("2026-12-18 01:00", MIN_FRESH_ROWS, 10), predict).promoted
    assert reg.rollback() == a and reg.champion() == a
