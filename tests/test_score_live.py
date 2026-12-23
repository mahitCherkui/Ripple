import pandas as pd

from evaluation.live import log_served
from evaluation.score_live import verified_files


def _served(t):
    return pd.DataFrame({"trip_id": ["t1"], "stop_id": ["s1"], "stop_sequence": [3], "route_id": ["1"],
                         "vehicle_id": ["v1"], "shown": [t + pd.Timedelta(minutes=5)], "low": [pd.NaT],
                         "high": [pd.NaT], "capmetro": [t + pd.Timedelta(minutes=6)], "model": ["trained"],
                         "crash_on_path": [0.0], "issued_at": [t]})


def test_logs_once_per_minute_and_detects_tampering(tmp_path):
    t = pd.Timestamp("2026-12-18 06:10:05", tz="UTC")
    assert log_served(_served(t), tmp_path, t)
    assert not log_served(_served(t), tmp_path, t + pd.Timedelta(seconds=20))  # same minute
    assert log_served(_served(t), tmp_path, t + pd.Timedelta(minutes=1))
    files, audit = verified_files(tmp_path)
    assert audit["intact"] and len(files) == 2

    # editing a logged file after the fact is caught by its hash
    pd.DataFrame({"x": [1]}).to_parquet(files[0])
    files2, audit2 = verified_files(tmp_path)
    assert len(files2) == 1 and audit2["files_failing_hash"] == 1


def test_by_hour_and_recent_separate_settled_from_settling():
    from evaluation.score_live import by_hour, recent

    t0 = pd.Timestamp("2026-12-18 14:00", tz="UTC")  # 08:00 Austin
    issued = pd.date_range(t0, periods=6 * 60, freq="min")
    p = pd.DataFrame({"issued_at": issued})
    p["actual"] = p["issued_at"] + pd.Timedelta(minutes=10)
    p["ripple_err_s"] = 30.0
    p["capmetro_err_s"] = -60.0
    p["low"] = p["actual"] - pd.Timedelta(minutes=1)
    p["high"] = p["actual"] + pd.Timedelta(minutes=1)

    hours = by_hour(p)
    assert [h["hour_local"][11:13] for h in hours] == ["08", "09", "10", "11", "12", "13"]
    assert hours[0]["ripple_mae_s"] == 30.0 and hours[0]["capmetro_mae_s"] == 60.0
    assert hours[0]["coverage_80"] == 1.0
    # last arrival 20:09 UTC: hours ending within the settle time of it are still settling
    assert [h["settling"] for h in hours] == [False, False, False, False, False, True]

    r = recent(p)
    assert r["window_utc"][1] == p["actual"].max() - pd.Timedelta(minutes=60)
    assert 0 < r["n"] < len(p)


def test_ranges_are_reported_before_and_after_the_repair():
    from evaluation.score_live import RANGES_REPAIRED, since_repair

    issued = pd.Series([RANGES_REPAIRED - pd.Timedelta(minutes=5)] * 2 + [RANGES_REPAIRED] * 4)
    actual = issued + pd.Timedelta(minutes=10)
    half = pd.to_timedelta([5, 5, 60, 60, 60, 5], unit="s")  # the true time is 30 s from the middle
    mid = actual + pd.Timedelta(seconds=30)
    p = pd.DataFrame({"issued_at": issued, "actual": actual, "low": mid - half, "high": mid + half, "bucket": 10})
    r = since_repair(p)
    assert r["before"] == 0.0 and r["coverage_80"] == 0.75 and r["n"] == 4 and r["by_horizon"] == {10: 0.75}
