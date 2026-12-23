"""Trip ids repeat every service day: outcomes must come from the right day."""

import pandas as pd

from evaluation.outcomes import match_actual
from pipeline.matching import trip_run

FRI = pd.Timestamp("2026-12-18 15:00", tz="UTC")
TUE = FRI + pd.Timedelta(days=4)
MIN = pd.Timedelta(minutes=1)


def _actual(*times):
    return pd.DataFrame({"trip_id": "t", "stop_sequence": 3, "actual": list(times)})


def test_each_day_matches_its_own_arrival():
    p = pd.DataFrame({"trip_id": "t", "stop_sequence": 3, "issued_at": [TUE, FRI]}, index=[7, 2])
    got = match_actual(p, _actual(FRI + 10 * MIN, TUE + 12 * MIN))
    assert got.loc[7] == TUE + 12 * MIN and got.loc[2] == FRI + 10 * MIN


def test_arrival_seen_only_on_another_day_is_no_match():
    p = pd.DataFrame({"trip_id": "t", "stop_sequence": 3, "issued_at": [FRI, TUE]})
    assert match_actual(p, _actual(TUE + 12 * MIN)).isna().tolist() == [True, False]
    assert match_actual(p, _actual(FRI + 12 * MIN)).isna().tolist() == [False, True]


def test_same_bus_on_the_same_trip_next_day_is_a_new_run():
    m = pd.DataFrame({"vehicle_id": ["v"] * 4 + ["w"], "trip_id": "t",
                      "ts": [FRI, FRI + MIN, TUE, TUE + MIN, FRI]})
    run = trip_run(m)
    assert run[0] == run[1] != run[2] == run[3]
