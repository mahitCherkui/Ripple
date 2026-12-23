"""The delay model must follow GTFS's past-midnight clock and never invent arrivals."""

import numpy as np
import pandas as pd

from models.delay_growth import LEVELS, pairs, service_delay, table


def arrivals(rows):
    return pd.DataFrame(rows, columns=["trip_id", "stop_sequence", "scheduled_s", "actual"]).assign(
        actual=lambda d: pd.to_datetime(d["actual"], utc=True), vehicle_id="v")


def test_trip_after_midnight_belongs_to_the_day_before():
    # 24:10 on the 17th is 00:10 on the 18th; it came two minutes late (06:12 UTC)
    out = service_delay(arrivals([("a", 5, 24 * 3600 + 600, "2026-12-18T06:12:00Z")]))
    assert out["service_date"].tolist() == ["20261217"]
    assert out["delay"].tolist() == [120]


def test_bus_early_before_midnight_keeps_the_later_day():
    # due 00:01 on the 18th, seen 23:59 on the 17th
    out = service_delay(arrivals([("a", 5, 60, "2026-12-18T05:59:00Z")]))
    assert out["service_date"].tolist() == ["20261218"]
    assert out["delay"].tolist() == [-120]


def test_first_stop_is_not_an_arrival():
    out = service_delay(arrivals([("a", 1, 36000, "2026-12-17T15:50:00Z"), ("a", 2, 36300, "2026-12-17T16:06:00Z")]))
    assert out["stop_sequence"].tolist() == [2]


def test_pairs_never_mix_trips():
    a = service_delay(arrivals([("a", 2, 36000, "2026-12-17T16:01:00Z"), ("a", 3, 36300, "2026-12-17T16:07:00Z"),
                                ("b", 2, 36600, "2026-12-17T16:20:00Z")]))
    p = pairs(a)
    assert p[["d0", "h", "d1"]].to_numpy().tolist() == [[60, 300, 120]]


def test_thin_groups_lean_on_the_parent():
    parent = np.zeros(len(LEVELS))
    groups = np.r_[np.zeros(15), np.ones(300)]
    thin, full, empty = table(np.full(315, 100.0), groups, 3, parent)
    assert thin[0] == 10 and full[0] == 100 and empty[0] == 0


def test_a_bus_is_followed_across_services_but_only_on_days_both_run(tmp_path):
    import zipfile

    from models.delay_growth import blocks
    with zipfile.ZipFile(tmp_path / "g.zip", "w") as z:
        z.writestr("trips.txt", "route_id,service_id,trip_id,block_id\n1,x,first,7\n1,y,second,7\n")
        z.writestr("stop_times.txt", "trip_id,arrival_time,stop_id,stop_sequence\n"
                   "first,08:00:00,a,1\nfirst,08:30:00,b,2\nsecond,08:40:00,b,1\nsecond,09:10:00,a,2\n")
        z.writestr("calendar_dates.txt", "service_id,date,exception_type\nx,20261217,1\ny,20261217,1\ny,20261218,1\n")
    t = blocks(tmp_path / "g.zip", ["20261217", "20261218"]).set_index(["service_date", "trip_id"])
    assert t.loc[("20261217", "second"), ["prev_trip", "layover"]].tolist() == ["first", 600]
    assert t.loc[("20261218", "second"), "prev_trip"] is None or np.isnan(t.loc[("20261218", "second"), "layover"])
