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
