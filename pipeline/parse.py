"""Raw snapshots -> tidy Parquet tables.

Every row keeps `fetched_at`, the moment we *knew* it. Anything downstream that builds a
feature must filter on fetched_at <= prediction time; evaluation/leakage.py enforces that.

    python -m pipeline.parse --raw data/raw --lake data/lake
"""

from __future__ import annotations

import argparse
import gzip
import json
import logging
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pandas as pd

from pipeline import lake

log = logging.getLogger("ripple.parse")
TZ = "America/Chicago"


def iter_snapshots(raw: Path, feed: str, since: pd.Timestamp | None = None) -> Iterator[tuple[pd.Timestamp, bytes]]:
    """Snapshots of one feed in time order; with `since`, only those fetched at or after it.

    Folders are <UTC date>/<UTC hour>, so `since` also skips whole older folders unread.
    """
    if since is None:
        paths = sorted((raw / feed).glob("*/*/*"))
    else:
        since = pd.Timestamp(since).tz_convert("UTC")
        first = (since.strftime("%Y-%m-%d"), since.strftime("%H"))
        paths = sorted(p for d in (raw / feed).glob("*/*") if (d.parent.name, d.name) >= first
                       for p in d.iterdir())
    since_ms = None if since is None else int(since.value // 1_000_000)
    for path in paths:
        if path.name.endswith(".tmp"):
            continue
        ms = int(path.name.split(".")[0])
        if since_ms is not None and ms < since_ms:
            continue
        data = path.read_bytes()
        if path.name.endswith(".gz"):
            data = gzip.decompress(data)
        yield pd.Timestamp(ms, unit="ms", tz="UTC"), data


def _local_date(ts: pd.Series) -> pd.Series:
    return ts.dt.tz_convert(TZ).dt.strftime("%Y-%m-%d")


# ----------------------------------------------------------------------------- bus feeds


def parse_vehicle_positions(raw: Path, since: pd.Timestamp | None = None) -> pd.DataFrame:
    from google.transit import gtfs_realtime_pb2

    rows = []
    for fetched_at, payload in iter_snapshots(raw, "vehicle_positions", since):
        msg = gtfs_realtime_pb2.FeedMessage()
        try:
            msg.ParseFromString(payload)
        except Exception:
            log.warning("unparseable vehicle_positions snapshot at %s", fetched_at)
            continue
        for e in msg.entity:
            if not e.HasField("vehicle"):
                continue
            v = e.vehicle
            if not v.HasField("position"):
                continue
            rows.append(
                (
                    fetched_at,
                    v.timestamp or msg.header.timestamp,
                    v.vehicle.id or e.id,
                    v.trip.trip_id or None,
                    v.trip.route_id or None,
                    v.trip.direction_id if v.trip.HasField("direction_id") else -1,
                    v.trip.start_date or None,
                    v.position.latitude,
                    v.position.longitude,
                    v.position.speed if v.position.HasField("speed") else np.nan,
                    v.position.bearing if v.position.HasField("bearing") else np.nan,
                    v.stop_id or None,
                    v.current_stop_sequence if v.HasField("current_stop_sequence") else -1,
                    int(v.current_status),
                )
            )
    df = pd.DataFrame(
        rows,
        columns=[
            "fetched_at", "ts", "vehicle_id", "trip_id", "route_id", "direction_id",
            "start_date", "lat", "lon", "speed_mps", "bearing", "stop_id",
            "current_stop_sequence", "current_status",
        ],
    )
    if df.empty:
        return df
    df["ts"] = pd.to_datetime(df["ts"], unit="s", utc=True)
    # The same GPS fix appears in several snapshots until the bus reports again.
    df = df.sort_values("fetched_at").drop_duplicates(["vehicle_id", "ts"], keep="first")
    df = clean_pings(df)
    df["date"] = _local_date(df["ts"])
    return df.reset_index(drop=True)


AUSTIN_BBOX = (29.9, 30.8, -98.2, -97.3)  # lat_min, lat_max, lon_min, lon_max


def clean_pings(df: pd.DataFrame) -> pd.DataFrame:
    """Drop fixes that cannot be right. Logged counts become a monitoring metric later."""
    n0 = len(df)
    lat_min, lat_max, lon_min, lon_max = AUSTIN_BBOX
    ok = df["lat"].between(lat_min, lat_max) & df["lon"].between(lon_min, lon_max)
    # a fix stamped after we fetched it (clock skew) or hours older than the snapshot
    lag = (df["fetched_at"] - df["ts"]).dt.total_seconds()
    ok &= lag.between(-30, 3600)
    df = df[ok]
    if dropped := n0 - len(df):
        log.info("dropped %d of %d pings (outside Austin or bad timestamp)", dropped, n0)
    return df


def parse_trip_updates(raw: Path, since: pd.Timestamp | None = None) -> pd.DataFrame:
    """CapMetro's own arrival predictions: the numbers Ripple has to beat.

    To keep size sane we store a (trip, stop) prediction only when it changes. The
    prediction "in force" at time t is then the latest row with made_at <= t.
    """
    from google.transit import gtfs_realtime_pb2

    rows = []
    for fetched_at, payload in iter_snapshots(raw, "trip_updates", since):
        msg = gtfs_realtime_pb2.FeedMessage()
        try:
            msg.ParseFromString(payload)
        except Exception:
            log.warning("unparseable trip_updates snapshot at %s", fetched_at)
            continue
        for e in msg.entity:
            if not e.HasField("trip_update"):
                continue
            tu = e.trip_update
            for stu in tu.stop_time_update:
                t = stu.arrival.time or stu.departure.time
                if not t:
                    continue
                rows.append(
                    (
                        fetched_at,
                        tu.timestamp or msg.header.timestamp,
                        tu.trip.trip_id,
                        tu.trip.route_id,
                        tu.vehicle.id or None,
                        stu.stop_id,
                        stu.stop_sequence,
                        t,
                    )
                )
    df = pd.DataFrame(
        rows,
        columns=[
            "fetched_at", "update_ts", "trip_id", "route_id", "vehicle_id",
            "stop_id", "stop_sequence", "predicted",
        ],
    )
    if df.empty:
        return df
    df["update_ts"] = pd.to_datetime(df["update_ts"], unit="s", utc=True)
    df["predicted"] = pd.to_datetime(df["predicted"], unit="s", utc=True)
    df = df.sort_values("fetched_at")
    changed = df.groupby(["trip_id", "stop_id"])["predicted"].diff().ne(pd.Timedelta(0))
    df = df[changed].rename(columns={"fetched_at": "made_at"})
    df["date"] = _local_date(df["made_at"])
    return df.reset_index(drop=True)


# ------------------------------------------------------------------- incidents & weather


def parse_incidents(raw: Path, since: pd.Timestamp | None = None) -> pd.DataFrame:
    """One row per *version* of a report, with the window in which we saw that version."""
    rows = []
    for fetched_at, payload in iter_snapshots(raw, "incidents", since):
        for r in json.loads(payload):
            rows.append(
                {
                    "fetched_at": fetched_at,
                    "incident_id": r.get("traffic_report_id"),
                    "issue": r.get("issue_reported"),
                    "status": r.get("traffic_report_status"),
                    "status_time": r.get("traffic_report_status_date_time"),
                    "published": r.get("published_date"),
                    "lat": float(r["latitude"]) if r.get("latitude") else np.nan,
                    "lon": float(r["longitude"]) if r.get("longitude") else np.nan,
                    "address": r.get("address"),
                    "agency": (r.get("agency") or "").strip() or None,
                }
            )
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    for col in ("published", "status_time"):
        df[col] = pd.to_datetime(df[col], utc=True, errors="coerce")
    key = ["incident_id", "issue", "status", "status_time", "lat", "lon", "address"]
    versions = (
        df.groupby(key, dropna=False)
        .agg(
            published=("published", "first"),
            agency=("agency", "first"),
            first_seen=("fetched_at", "min"),
            last_seen=("fetched_at", "max"),
        )
        .reset_index()
        .sort_values(["incident_id", "first_seen"])
    )
    versions["version"] = versions.groupby("incident_id").cumcount()
    versions["date"] = _local_date(versions["first_seen"])
    return versions.reset_index(drop=True)


def parse_weather(raw: Path) -> pd.DataFrame:
    rows = []
    for fetched_at, payload in iter_snapshots(raw, "weather"):
        for r in json.loads(payload):
            visib = r.get("visib")
            rows.append(
                {
                    "fetched_at": fetched_at,
                    "obs_time": pd.Timestamp(r["obsTime"], unit="s", tz="UTC"),
                    "temp_c": r.get("temp"),
                    "wind_kt": r.get("wspd"),
                    "visibility_mi": 10.0 if visib == "10+" else pd.to_numeric(visib, "coerce"),
                    "precip_in": r.get("precip"),
                    "wx": r.get("wxString"),
                    "raw": r.get("rawOb"),
                }
            )
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    # keep the first time we saw each observation: that is when it became knowable
    df = df.sort_values("fetched_at").drop_duplicates("obs_time", keep="first")
    df["date"] = _local_date(df["obs_time"])
    return df.reset_index(drop=True)


def parse_road_conditions(raw: Path) -> pd.DataFrame:
    rows = []
    for fetched_at, payload in iter_snapshots(raw, "road_conditions"):
        for r in json.loads(payload):
            coords = (r.get("location") or {}).get("coordinates") or [np.nan, np.nan]
            rows.append(
                {
                    "fetched_at": fetched_at,
                    "sensor_id": r.get("sensor_id"),
                    "location_name": r.get("location_name"),
                    "lon": coords[0],
                    "lat": coords[1],
                    "obs_time": r.get("timestamp"),
                    "condition": r.get("condition_text_displayed"),
                    "surface_temp_c": pd.to_numeric(r.get("temp_surface"), "coerce"),
                    "air_temp_c": pd.to_numeric(r.get("air_temp_secondary"), "coerce"),
                }
            )
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    # sensor timestamps are local wall-clock time without an offset
    df["obs_time"] = (
        pd.to_datetime(df["obs_time"], errors="coerce")
        .dt.tz_localize(TZ, ambiguous="NaT", nonexistent="NaT")
        .dt.tz_convert("UTC")
    )
    df = df.dropna(subset=["obs_time"])
    df = df.sort_values("fetched_at").drop_duplicates(["sensor_id", "obs_time"], keep="first")
    df["date"] = _local_date(df["obs_time"])
    return df.reset_index(drop=True)


PARSERS = {
    "pings": parse_vehicle_positions,
    "official_predictions": parse_trip_updates,
    "incident_versions": parse_incidents,
    "weather": parse_weather,
    "road_conditions": parse_road_conditions,
}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for table, parser in PARSERS.items():
        df = parser(args.raw)
        paths = lake.write_partitioned(df, table, args.lake)
        log.info("%-22s %8d rows -> %d partitions", table, len(df), len(paths))


if __name__ == "__main__":
    main()
