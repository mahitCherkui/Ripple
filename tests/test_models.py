import numpy as np
import pandas as pd
import pytest
from conftest import T0, make_pings

from evaluation.leakage import LeakageError, assert_no_future, assert_time_split
from evaluation.ledger import Ledger
from models.arrival import BLOCK_KNOWN_AFTER, ArrivalPredictor, SpeedLookup
from models.baselines import HistoricalAverage, Persistence
from models.conformal import AdaptiveConformal, SplitConformal, conformal_quantile
from models.duration import CategoryMedian, censor_at, km, km_quantile, prepare
from pipeline.geo import MPS_TO_MPH
from pipeline.matching import RouteProjectionMatcher
from pipeline.speeds import build_segments

# ---------------------------------------------------------------- conformal


def test_conformal_quantile_is_finite_sample_valid():
    scores = np.arange(1, 11, dtype=float)  # n = 10
    assert conformal_quantile(scores, 0.2) == 9.0  # ceil(11 * 0.8) = 9th smallest
    assert conformal_quantile(scores, 0.05) == np.inf  # cannot promise 95% with 10 points


def test_split_conformal_covers_iid():
    rng = np.random.default_rng(0)
    y_cal, y_test = rng.normal(size=2000), rng.normal(size=5000)
    c = SplitConformal(alpha=0.2).fit(y_cal, 0, 0)
    lo, hi = c.interval(np.zeros(5000), np.zeros(5000))
    assert ((y_test >= lo) & (y_test <= hi)).mean() == pytest.approx(0.8, abs=0.03)


def test_adaptive_conformal_survives_a_regime_shift():
    """Errors triple halfway (a crash). Fixed ranges under-cover; ACI recovers."""
    rng = np.random.default_rng(1)
    y = np.concatenate([rng.normal(0, 1, 3000), rng.normal(0, 3, 3000)])
    zeros = np.zeros_like(y)
    fixed = SplitConformal(alpha=0.2).fit(y[:1000], 0, 0)
    lo, hi = fixed.interval(zeros, zeros)
    fixed_cov_after = ((y[3000:] >= lo[3000:]) & (y[3000:] <= hi[3000:])).mean()
    aci = AdaptiveConformal(alpha=0.2, gamma=0.01, window=500).warm_start(y[:1000], 0, 0)
    out = aci.run(y[1000:], zeros[1000:], zeros[1000:])
    aci_cov_after = out["covered"][2000 + 500 :].mean()  # after it has had time to adapt
    assert fixed_cov_after < 0.5
    assert aci_cov_after == pytest.approx(0.8, abs=0.04)
    assert out["covered"].mean() == pytest.approx(0.8, abs=0.03)


# ---------------------------------------------------------------- baselines


def _speeds(days=3):
    rows = []
    for d in range(days):
        for k in range(24):
            blk = T0 + pd.Timedelta(days=d) + pd.Timedelta(minutes=5 * k)
            rows.append(("A", blk, 20.0 if k < 12 else 10.0, 300.0, 50.0))
    return pd.DataFrame(rows, columns=["segment_id", "block", "speed_mph", "dist_m", "time_s"])


def test_historical_average_and_fallbacks():
    ha = HistoricalAverage(min_obs=2).fit(_speeds())
    f = ha.predict_frame(["A", "B"], [T0 + pd.Timedelta(days=7, minutes=10)] * 2)
    assert f.iloc[0]["pred"] == 20.0 and f.iloc[0]["level"] == "segment_slot"
    assert f.iloc[1]["level"] == "network_slot"  # unseen segment still gets an answer


def test_persistence_ignores_the_future():
    s = _speeds(1)
    issued = T0 + pd.Timedelta(minutes=30)
    assert Persistence().predict(s, ["A"], issued)["A"] == 20.0


# ---------------------------------------------------------------- leakage


def test_speed_lookup_never_uses_unfinished_blocks():
    s = _speeds(1)
    t = T0 + pd.Timedelta(minutes=60)
    lk = SpeedLookup.as_of(s, t, fresh_min=30)
    assert lk.recent  # some blocks are known
    newest_allowed = t - BLOCK_KNOWN_AFTER
    used = s[(s["block"] <= newest_allowed) & (s["block"] >= t - pd.Timedelta("30min"))]
    assert lk.recent["A"] == pytest.approx(
        used["dist_m"].sum() / used["time_s"].sum() * MPS_TO_MPH
    )


def test_assert_no_future_raises():
    df = pd.DataFrame({"known": [T0, T0 + pd.Timedelta("1min")], "issued": [T0, T0]})
    with pytest.raises(LeakageError):
        assert_no_future(df, "known", "issued")
    with pytest.raises(LeakageError):
        assert_time_split(pd.Series([T0]), pd.Series([T0]))


def test_ledger_detects_tampering(tmp_path):
    p = tmp_path / "ledger.jsonl"
    led = Ledger(p)
    for i in range(5):
        led.append({"trip": f"T{i}", "predicted": "2026-12-01T23:10:00Z"})
    assert Ledger.verify(p) == (True, 5)
    lines = p.read_text().splitlines()
    lines[2] = lines[2].replace("T2", "T9")
    p.write_text("\n".join(lines) + "\n")
    assert Ledger.verify(p) == (False, 2)


# ---------------------------------------------------------------- duration


def _history():
    pub = pd.Timestamp("2025-01-01", tz="UTC") + pd.to_timedelta(np.arange(400) * 3, unit="h")
    dur = np.where(np.arange(400) % 2, 30.0, 90.0)
    df = pd.DataFrame(
        {
            "published_date": pub,
            "traffic_report_status_date_time": pub + pd.to_timedelta(dur, unit="min"),
            "traffic_report_status": "ARCHIVED",
            "issue_reported": np.where(np.arange(400) % 2, "Stalled Vehicle", "Crash Urgent"),
            "latitude": 30.27, "longitude": -97.74, "agency": "AUSTIN PD",
        }
    )
    return df


def test_prepare_drops_bulk_archives_and_unknown_status():
    df = _history()
    bulk = df.iloc[:20].copy()
    bulk["traffic_report_status_date_time"] = pd.Timestamp("2025-02-01", tz="UTC")
    unknown = df.iloc[:3].copy()
    unknown["traffic_report_status"] = None
    d = prepare(pd.concat([df.iloc[20:], bulk, unknown], ignore_index=True))
    assert len(d) == 380


def test_censor_at_cutoff_hides_future_end_times():
    d = prepare(_history())
    cut = d["published"].iloc[100] + pd.Timedelta(minutes=10)
    c = censor_at(d, cut)
    assert c["published"].max() < cut
    last = c.iloc[-1]
    assert not last["event"] and last["duration_min"] == pytest.approx(10)


def test_km_and_category_median():
    t, s = km(np.array([10, 20, 30, 40.0]), np.array([1, 1, 1, 1]))
    assert km_quantile(t, s, 0.5) == 20
    base = CategoryMedian().fit(prepare(_history()))
    assert base.medians["stalled"] == 30 and base.medians["crash_urgent"] == 90


# ---------------------------------------------------------------- arrival


def test_arrival_at_constant_speed(schedule):
    p = make_pings(speed_mps=10.0, end_m=600)
    m = RouteProjectionMatcher(schedule).match_trip(p, "S1")
    segs = build_segments(schedule, ["S1"])
    lookup = SpeedLookup({s: 10.0 * MPS_TO_MPH for s in segs["segment_id"]})
    pred = ArrivalPredictor(schedule, segs, dwell_s=0).predict_trip(
        "T1", float(m["dist_m"].iloc[-1]), m["ts"].iloc[-1], lookup
    )
    # last ping at 600 m; stop P4 at 1200 m is 60 s away at 10 m/s
    p4 = pred.set_index("stop_id").loc["P4", "predicted"]
    assert abs((p4 - m["ts"].iloc[-1]).total_seconds() - 60) < 1
    assert (pred["main_source"] == "recent").all()


def test_arrival_falls_back_to_schedule(schedule):
    segs = build_segments(schedule, ["S1"])
    pred = ArrivalPredictor(schedule, segs, dwell_s=0).predict_trip("T1", 0.0, T0, SpeedLookup({}))
    # timetable runs at 8 m/s: stop P1 at 300 m -> 37.5 s
    p1 = pred.set_index("stop_id").loc["P1", "predicted"]
    assert abs((p1 - T0).total_seconds() - 37.5) < 1.5
    assert (pred["main_source"] == "schedule").all()
