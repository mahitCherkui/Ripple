"""GTFS times past 24:00 belong to the previous service day (Austin midnight = 06:00 UTC)."""

import pandas as pd

from models.arrival_ml import features


def _row(issued_utc, scheduled_s):
    t = pd.Timestamp(issued_utc, tz="UTC")
    return pd.DataFrame({
        "issued_at": [t], "scheduled_s": [scheduled_s], "predicted": [t], "capmetro": [t],
        "delay_now_s": [0.0], "fix_ts": [t], "stops_ahead": [1], "recent_share": [0.0],
        "pace_ratio": [1.0], "route_id": ["1"],
    })


def test_past_midnight_trip_is_minutes_ahead_not_a_day():
    # 00:20 local, stop timetabled at 24:30 of the previous service day
    assert features(_row("2026-12-18 06:20", 88200), {})["sched_tt_s"].iloc[0] == 600


def test_just_before_midnight_behind_schedule():
    # 23:50 local, stop timetabled at 23:30: 20 min in the past
    assert features(_row("2026-12-18 05:50", 84600), {})["sched_tt_s"].iloc[0] == -1200


def test_ordinary_daytime():
    # 12:00 local (18:00 UTC), stop at 12:15
    assert features(_row("2026-12-17 18:00", 44100), {})["sched_tt_s"].iloc[0] == 900
