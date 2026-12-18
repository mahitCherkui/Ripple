"""A tiny synthetic city: one 3 km route running north, stops every 300 m, buses at known speeds.

Because we choose the truth, tests can check exact answers (speed, arrival time) instead of
"looks plausible".
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pipeline.geo import PROJ
from pipeline.gtfs import Schedule

LEN_M = 3000.0
STOP_EVERY_M = 300.0
T0 = pd.Timestamp("2026-12-01 23:00:00", tz="UTC")  # 5 PM in Austin


def straight_north(length_m=LEN_M, n=61, x=0.0):
    ys = np.linspace(0, length_m, n)
    lat, lon = PROJ.to_latlon(np.full(n, x), ys)
    return lat, lon


def u_turn(leg_m=1000.0, gap_m=30.0, n=41):
    """Goes north on one side of a street, turns, and comes back south 30 m away."""
    ys = np.linspace(0, leg_m, n)
    x = np.concatenate([np.zeros(n), np.full(n, gap_m)])
    y = np.concatenate([ys, ys[::-1]])
    return PROJ.to_latlon(x, y)


@pytest.fixture
def schedule(tmp_path: Path) -> Schedule:
    root = tmp_path / "gtfs"
    root.mkdir()
    lat, lon = straight_north()
    pd.DataFrame(
        {"shape_id": "S1", "shape_pt_lat": lat, "shape_pt_lon": lon,
         "shape_pt_sequence": np.arange(len(lat))}
    ).to_parquet(root / "shapes.parquet")
    stop_d = np.arange(0, LEN_M + 1, STOP_EVERY_M)
    slat, slon = PROJ.to_latlon(np.zeros(len(stop_d)), stop_d)
    pd.DataFrame(
        {"stop_id": [f"P{i}" for i in range(len(stop_d))], "stop_name": [f"Stop {i}" for i in range(len(stop_d))],
         "stop_lat": slat, "stop_lon": slon, "stop_code": ""}
    ).to_parquet(root / "stops.parquet")
    pd.DataFrame(
        {"route_id": ["R1"], "service_id": ["X"], "trip_id": ["T1"], "trip_headsign": ["North"],
         "direction_id": [0], "shape_id": ["S1"]}
    ).to_parquet(root / "trips.parquet")
    pd.DataFrame(
        {"trip_id": "T1", "stop_id": [f"P{i}" for i in range(len(stop_d))],
         "stop_sequence": np.arange(1, len(stop_d) + 1),
         "arrival_s": (17 * 3600 + stop_d / 8.0).astype(int),
         "departure_s": (17 * 3600 + stop_d / 8.0).astype(int)}
    ).to_parquet(root / "stop_times.parquet")
    pd.DataFrame({"route_id": ["R1"], "route_short_name": ["1"], "route_long_name": ["Test"],
                  "route_color": ["004A97"]}).to_parquet(root / "routes.parquet")
    return Schedule(root)


def make_pings(speed_mps=10.0, every_s=15, start_m=0.0, end_m=LEN_M, noise_m=0.0, seed=0,
               vehicle="V1", trip="T1", t0=T0):
    rng = np.random.default_rng(seed)
    n = int((end_m - start_m) / speed_mps / every_s) + 1
    t = t0 + pd.to_timedelta(np.arange(n) * every_s, unit="s")
    d = start_m + np.arange(n) * every_s * speed_mps
    x = rng.normal(0, noise_m, n) if noise_m else np.zeros(n)
    y = d + (rng.normal(0, noise_m, n) if noise_m else 0)
    lat, lon = PROJ.to_latlon(x, y)
    return pd.DataFrame(
        {"fetched_at": t + pd.Timedelta(seconds=3), "ts": t, "vehicle_id": vehicle, "trip_id": trip,
         "route_id": "R1", "lat": lat, "lon": lon, "true_dist_m": d}
    )


def write_vehicle_snapshot(raw: Path, fetched_at: pd.Timestamp, vehicles: list[dict]) -> Path:
    """Write one GTFS-realtime VehiclePositions snapshot the way the recorder does."""
    from google.transit import gtfs_realtime_pb2

    msg = gtfs_realtime_pb2.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    msg.header.timestamp = int(fetched_at.timestamp())
    for v in vehicles:
        e = msg.entity.add()
        e.id = v["vehicle_id"]
        e.vehicle.vehicle.id = v["vehicle_id"]
        e.vehicle.trip.trip_id = v.get("trip_id", "T1")
        e.vehicle.trip.route_id = "R1"
        e.vehicle.position.latitude = v["lat"]
        e.vehicle.position.longitude = v["lon"]
        e.vehicle.timestamp = int(v["ts"].timestamp())
    ms = int(fetched_at.timestamp() * 1000)
    p = raw / "vehicle_positions" / fetched_at.strftime("%Y-%m-%d") / fetched_at.strftime("%H") / f"{ms}.pb.gz"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(gzip.compress(msg.SerializeToString()))
    return p


def write_json_snapshot(raw: Path, feed: str, fetched_at: pd.Timestamp, rows: list[dict]) -> Path:
    ms = int(fetched_at.timestamp() * 1000)
    p = raw / feed / fetched_at.strftime("%Y-%m-%d") / fetched_at.strftime("%H") / f"{ms}.json.gz"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(gzip.compress(json.dumps(rows).encode()))
    return p
