import numpy as np
import pandas as pd
import pytest
from conftest import LEN_M, T0, make_pings, u_turn, write_json_snapshot, write_vehicle_snapshot

from pipeline import parse
from pipeline.geo import MPS_TO_MPH, Polyline, epoch_s
from pipeline.matching import RouteProjectionMatcher
from pipeline.speeds import actual_arrivals, build_segments, intervals, segment_bounds, segment_speeds

# ---------------------------------------------------------------- geometry


def test_projection_on_straight_line(schedule):
    line = schedule.polyline("S1")
    assert line.length == pytest.approx(LEN_M, rel=1e-3)
    lat, lon = line.point_at([0, 1234.5, LEN_M])
    d, off = line.project(lat, lon)
    np.testing.assert_allclose(d, [0, 1234.5, LEN_M], atol=0.5)
    np.testing.assert_allclose(off, 0, atol=0.5)


def test_window_keeps_bus_on_its_own_leg():
    lat, lon = u_turn()
    line = Polyline(lat, lon)
    # a point on the return leg, 300 m from the start
    plat, plon = line.point_at(line.length - 300)
    d_free, _ = line.project(plat, plon)
    d_win, _ = line.project(plat, plon, lo=1500, hi=np.inf)
    assert d_win[0] == pytest.approx(line.length - 300, abs=2)
    # without the window it may snap to either side; with it, it must be the return leg
    assert d_free[0] in (pytest.approx(300, abs=35), pytest.approx(line.length - 300, abs=2))


def test_epoch_s_is_unit_safe():
    ns = pd.Series(pd.to_datetime(["2026-01-01T00:00:15Z"]).astype("datetime64[ns, UTC]"))
    us = ns.astype("datetime64[us, UTC]")
    assert epoch_s(ns)[0] == epoch_s(us)[0] == pd.Timestamp("2026-01-01T00:00:15Z").timestamp()


# ---------------------------------------------------------------- parsing


def test_parse_dedupes_repeated_fixes_and_drops_bad_points(tmp_path):
    raw = tmp_path / "raw"
    good = {"vehicle_id": "V1", "lat": 30.27, "lon": -97.74, "ts": T0}
    outside = {"vehicle_id": "V2", "lat": 0.0, "lon": 0.0, "ts": T0}
    future = {"vehicle_id": "V3", "lat": 30.27, "lon": -97.74, "ts": T0 + pd.Timedelta("10min")}
    write_vehicle_snapshot(raw, T0 + pd.Timedelta(seconds=5), [good, outside, future])
    write_vehicle_snapshot(raw, T0 + pd.Timedelta(seconds=20), [good])  # same fix again
    df = parse.parse_vehicle_positions(raw)
    assert list(df["vehicle_id"]) == ["V1"]
    assert df["fetched_at"].iloc[0] == T0 + pd.Timedelta(seconds=5)  # first time we knew it


def test_incident_versions_track_edits(tmp_path):
    raw = tmp_path / "raw"
    base = {"traffic_report_id": "A", "issue_reported": "Crash Urgent", "latitude": "30.27",
            "longitude": "-97.74", "address": "Guadalupe", "published_date": "2026-12-01T23:10:00.000Z"}
    v1 = {**base, "traffic_report_status": "ACTIVE", "traffic_report_status_date_time": "2026-12-01T23:10:00.000Z"}
    v2 = {**base, "traffic_report_status": "ARCHIVED", "traffic_report_status_date_time": "2026-12-01T23:55:00.000Z"}
    for i, rows in enumerate([[v1], [v1], [v2]]):
        write_json_snapshot(raw, "incidents", T0 + pd.Timedelta(minutes=15 + 5 * i), rows)
    v = parse.parse_incidents(raw)
    assert list(v["status"]) == ["ACTIVE", "ARCHIVED"]
    assert list(v["version"]) == [0, 1]
    assert v["last_seen"].iloc[0] == T0 + pd.Timedelta(minutes=20)


# ---------------------------------------------------------------- matching & speeds


def test_matcher_recovers_distance_and_flags_detours(schedule):
    p = make_pings(noise_m=5, seed=1)
    p.loc[10, ["lat", "lon"]] = (p.loc[10, "lat"], p.loc[10, "lon"] + 0.003)  # ~290 m east
    m = RouteProjectionMatcher(schedule).match_trip(p, "S1")
    ok = ~m["off_route"]
    assert m["off_route"].sum() == 1 and bool(m.loc[10, "off_route"])
    assert np.abs(m.loc[ok, "dist_m"] - m.loc[ok, "true_dist_m"]).max() < 20


def test_speeds_match_the_truth(schedule):
    p = make_pings(speed_mps=10.0)
    m = RouteProjectionMatcher(schedule).match_trip(p, "S1")
    segs = build_segments(schedule, ["S1"])
    assert (segs["length_m"].between(200, 400)).all()
    sp = segment_speeds(intervals(m, schedule), segs)
    assert sp["speed_mph"].median() == pytest.approx(10.0 * MPS_TO_MPH, rel=0.02)


def test_dwell_is_removed(schedule):
    p = make_pings(speed_mps=10.0, end_m=600)
    # bus sits at the 300 m stop for 2 minutes
    stop_rows = make_pings(speed_mps=1e-3, end_m=300.12, start_m=300.0, every_s=15)
    stop_rows["ts"] = T0 + pd.Timedelta(seconds=30) + pd.to_timedelta(np.arange(len(stop_rows)) * 15, unit="s")
    later = p[p["true_dist_m"] > 300].copy()
    later["ts"] += pd.Timedelta(seconds=15 * len(stop_rows))
    pings = pd.concat([p[p["true_dist_m"] <= 300], stop_rows, later]).sort_values("ts")
    pings["fetched_at"] = pings["ts"]
    m = RouteProjectionMatcher(schedule).match_trip(pings.reset_index(drop=True), "S1")
    iv = intervals(m, schedule)
    assert iv["dwell"].sum() >= len(stop_rows) - 2
    moving = iv[~iv["dwell"]]
    assert (moving["dd"] / moving["dt"]).median() == pytest.approx(10.0, rel=0.05)


def test_impossible_speeds_and_backward_jumps_dropped(schedule):
    p = make_pings(speed_mps=10.0)
    p.loc[5, ["lat", "lon"]] = p.loc[15, ["lat", "lon"]].to_numpy()  # jump ahead 1.5 km in 15 s
    m = RouteProjectionMatcher(schedule).match_trip(p, "S1")
    iv = intervals(m, schedule)
    assert (iv["dd"] / iv["dt"]).max() <= 35.8


def test_actual_arrivals_interpolate(schedule):
    p = make_pings(speed_mps=10.0, every_s=15)
    m = RouteProjectionMatcher(schedule).match_trip(p, "S1")
    arr = actual_arrivals(m, schedule).set_index("stop_id")
    # stop P3 is at 900 m -> exactly 90 s after T0
    assert arr.loc["P3", "actual"] == T0 + pd.Timedelta(seconds=90)
    assert arr.loc["P3", "uncertainty_s"] == 7.5


def test_segment_bounds():
    assert len(segment_bounds(100)) == 2  # one short segment rather than none
    b = segment_bounds(1000)
    assert np.allclose(np.diff(b), 1000 / 3)
