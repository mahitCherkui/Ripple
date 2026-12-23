"""CapMetro's static schedule (GTFS): routes, stops, trips, stop times and shapes.

The 48 MB zip is parsed once into Parquet under data/lake/gtfs/<feed_version>/ and reused.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import numpy as np
import pandas as pd

from pipeline.geo import Polyline

FILES = {
    "routes": ["route_id", "route_short_name", "route_long_name", "route_color"],
    "stops": ["stop_id", "stop_name", "stop_lat", "stop_lon", "stop_code"],
    "trips": ["route_id", "service_id", "trip_id", "trip_headsign", "direction_id", "shape_id"],
    "stop_times": ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"],
    "shapes": ["shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"],
    "calendar_dates": ["service_id", "date", "exception_type"],
}


def latest_zip(raw: Path) -> Path:
    zips = sorted((raw / "gtfs_static").glob("*/*/*.zip"))
    if not zips:
        raise FileNotFoundError(f"no GTFS zip under {raw / 'gtfs_static'}; run the recorder")
    return zips[-1]


def gtfs_seconds(hhmmss: pd.Series) -> pd.Series:
    """GTFS times can exceed 24:00:00 for trips after midnight, so parse by hand."""
    parts = hhmmss.str.split(":", expand=True).astype(int)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def extract(zip_path: Path, out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for name, cols in FILES.items():
            with zf.open(f"{name}.txt") as fh:
                df = pd.read_csv(
                    io.TextIOWrapper(fh, encoding="utf-8-sig"), usecols=cols, dtype=str
                )
            if name == "stop_times":
                df["arrival_s"] = gtfs_seconds(df.pop("arrival_time"))
                df["departure_s"] = gtfs_seconds(df.pop("departure_time"))
                df["stop_sequence"] = df["stop_sequence"].astype(int)
            if name == "shapes":
                df["shape_pt_lat"] = df["shape_pt_lat"].astype(float)
                df["shape_pt_lon"] = df["shape_pt_lon"].astype(float)
                df["shape_pt_sequence"] = df["shape_pt_sequence"].astype(int)
                df = df.sort_values(["shape_id", "shape_pt_sequence"])
            if name == "stops":
                df["stop_lat"] = df["stop_lat"].astype(float)
                df["stop_lon"] = df["stop_lon"].astype(float)
            if name == "trips":
                df["direction_id"] = df["direction_id"].astype(int)
            df.to_parquet(out / f"{name}.parquet", index=False)
    return out


@dataclass
class Schedule:
    root: Path

    @classmethod
    def load(cls, raw: Path = Path("data/raw"), cache: Path = Path("data/lake/gtfs")) -> Schedule:
        z = latest_zip(raw)
        out = cache / z.stem
        if not (out / "shapes.parquet").exists():
            extract(z, out)
        return cls(out)

    def _read(self, name: str) -> pd.DataFrame:
        return pd.read_parquet(self.root / f"{name}.parquet")

    @cached_property
    def routes(self) -> pd.DataFrame:
        return self._read("routes")

    @cached_property
    def stops(self) -> pd.DataFrame:
        return self._read("stops")

    @cached_property
    def trips(self) -> pd.DataFrame:
        return self._read("trips")

    @cached_property
    def stop_times(self) -> pd.DataFrame:
        return self._read("stop_times")

    @cached_property
    def shapes(self) -> pd.DataFrame:
        return self._read("shapes")

    @cached_property
    def _shape_groups(self) -> dict[str, pd.DataFrame]:
        return dict(tuple(self.shapes.groupby("shape_id", sort=False)))

    def shapes_in_service(self, dates) -> set[str]:
        """Shapes of trips that run on any of these local dates (YYYY-MM-DD or YYYYMMDD).

        CapMetro publishes service days in calendar_dates only. A feed without it gives no
        shapes here, and callers fall back to the shapes they have seen buses drive.
        """
        f = self.root / "calendar_dates.parquet"
        if not f.exists():
            return set()
        cal = pd.read_parquet(f)
        days = {str(d).replace("-", "") for d in dates}
        on = cal[(cal["exception_type"].astype(str) == "1") & cal["date"].astype(str).isin(days)]
        return set(self.trips.loc[self.trips["service_id"].isin(on["service_id"]), "shape_id"])

    def polyline(self, shape_id: str) -> Polyline:
        cache = self.__dict__.setdefault("_polylines", {})
        if shape_id not in cache:
            g = self._shape_groups[shape_id]
            cache[shape_id] = Polyline(g["shape_pt_lat"].to_numpy(), g["shape_pt_lon"].to_numpy())
        return cache[shape_id]

    def trip_stops(self, trip_id: str) -> pd.DataFrame:
        """Stops of one trip with their distance along the trip's shape, in metres."""
        cache = self.__dict__.setdefault("_trip_stops", {})
        if trip_id in cache:
            return cache[trip_id]
        st = self._stop_times_by_trip.get(trip_id)
        if st is None:
            raise KeyError(trip_id)
        shape_id = self._trip_shape[trip_id]
        line = self.polyline(shape_id)
        st = st.merge(self.stops[["stop_id", "stop_lat", "stop_lon"]], on="stop_id")
        st = st.sort_values("stop_sequence").reset_index(drop=True)
        # walk the stops in order so a stop on a return leg projects onto the return leg
        dists, prev = [], 0.0
        for lat, lon in zip(st["stop_lat"], st["stop_lon"], strict=True):
            d, _ = line.project(lat, lon, lo=prev - 50, hi=np.inf)
            dists.append(float(d[0]))
            prev = float(d[0])
        st["dist_m"] = dists
        cache[trip_id] = st
        return st

    @cached_property
    def _stop_times_by_trip(self) -> dict[str, pd.DataFrame]:
        return dict(tuple(self.stop_times.groupby("trip_id", sort=False)))

    @cached_property
    def _trip_shape(self) -> dict[str, str]:
        return dict(zip(self.trips["trip_id"], self.trips["shape_id"], strict=True))

    def shape_of(self, trip_id: str) -> str | None:
        return self._trip_shape.get(trip_id)
