"""Which shapes run on a given day: weekend trips use shapes a weekday never shows."""

import pandas as pd

from pipeline.gtfs import Schedule


def _schedule(root, with_calendar=True):
    pd.DataFrame({"route_id": ["1", "1", "2"], "service_id": ["wkday", "sat", "sat"],
                  "trip_id": ["a", "b", "c"], "trip_headsign": ["x"] * 3, "direction_id": [0] * 3,
                  "shape_id": ["s_wk", "s_sat", "s_sat2"]}).to_parquet(root / "trips.parquet")
    if with_calendar:
        pd.DataFrame({"service_id": ["wkday", "sat", "sat"], "date": ["20261218", "20261219", "20261226"],
                      "exception_type": ["1", "1", "2"]}).to_parquet(root / "calendar_dates.parquet")
    return Schedule(root)


def test_shapes_in_service_by_day(tmp_path):
    s = _schedule(tmp_path)
    assert s.shapes_in_service(["2026-12-18"]) == {"s_wk"}
    assert s.shapes_in_service(["20261219"]) == {"s_sat", "s_sat2"}
    assert s.shapes_in_service(["2026-12-26"]) == set()  # exception_type 2 removes service


def test_feed_without_calendar_gives_no_shapes(tmp_path):
    assert _schedule(tmp_path, with_calendar=False).shapes_in_service(["2026-12-18"]) == set()
