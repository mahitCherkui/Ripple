"""Small, fast geometry for one city.

Austin spans ~50 km, so a local equirectangular projection around the city centre is
accurate to well under a metre per kilometre, which is far below GPS noise (~10 m). That
lets every distance be plain numpy arithmetic instead of a GIS library call.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

EARTH_RADIUS_M = 6_371_008.8
AUSTIN_LAT0, AUSTIN_LON0 = 30.2672, -97.7431
MPS_TO_MPH = 2.236936


def haversine_m(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = (
        np.sin((lat2 - lat1) / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * np.arcsin(np.sqrt(a))


@dataclass(frozen=True)
class LocalProjection:
    lat0: float = AUSTIN_LAT0
    lon0: float = AUSTIN_LON0

    def to_xy(self, lat, lon) -> tuple[np.ndarray, np.ndarray]:
        lat = np.asarray(lat, dtype=float)
        lon = np.asarray(lon, dtype=float)
        k = np.pi / 180 * EARTH_RADIUS_M
        x = (lon - self.lon0) * k * np.cos(np.radians(self.lat0))
        y = (lat - self.lat0) * k
        return x, y

    def to_latlon(self, x, y) -> tuple[np.ndarray, np.ndarray]:
        k = np.pi / 180 * EARTH_RADIUS_M
        lat = np.asarray(y) / k + self.lat0
        lon = np.asarray(x) / (k * np.cos(np.radians(self.lat0))) + self.lon0
        return lat, lon


PROJ = LocalProjection()


class Polyline:
    """A route shape with linear referencing ("how far along the route is this point?")."""

    def __init__(self, lat, lon):
        x, y = PROJ.to_xy(lat, lon)
        if len(x) < 2:
            raise ValueError("a polyline needs at least two points")
        self.x, self.y = x, y
        seg = np.hypot(np.diff(x), np.diff(y))
        self.cum = np.concatenate([[0.0], np.cumsum(seg)])
        self.length = float(self.cum[-1])
        self._dx, self._dy = np.diff(x), np.diff(y)
        self._len2 = np.maximum(self._dx**2 + self._dy**2, 1e-9)

    def project(
        self, lat, lon, lo: np.ndarray | float = 0.0, hi: np.ndarray | float = np.inf
    ) -> tuple[np.ndarray, np.ndarray]:
        """Project points onto the line, optionally restricted to a distance window.

        Returns (distance along the line in metres, perpendicular offset in metres).
        The window [lo, hi] is how the matcher keeps a bus from jumping to the other leg
        of a route that doubles back on itself.
        """
        px, py = PROJ.to_xy(np.atleast_1d(lat), np.atleast_1d(lon))
        lo = np.broadcast_to(np.asarray(lo, dtype=float), px.shape)
        hi = np.broadcast_to(np.asarray(hi, dtype=float), px.shape)
        # (points x segments) matrices; shapes are a few thousand vertices, fine for numpy
        t = ((px[:, None] - self.x[:-1]) * self._dx + (py[:, None] - self.y[:-1]) * self._dy)
        t = np.clip(t / self._len2, 0.0, 1.0)
        cx = self.x[:-1] + t * self._dx
        cy = self.y[:-1] + t * self._dy
        d2 = (px[:, None] - cx) ** 2 + (py[:, None] - cy) ** 2
        along = self.cum[:-1] + t * np.sqrt(self._len2)
        outside = (along < lo[:, None]) | (along > hi[:, None])
        d2 = np.where(outside, np.inf, d2)
        best = np.argmin(d2, axis=1)
        rows = np.arange(len(px))
        offset = np.sqrt(d2[rows, best])
        dist = along[rows, best]
        # If the window excluded everything, fall back to an unconstrained projection.
        if np.isinf(offset).any():
            bad = np.isinf(offset)
            d_all, o_all = self.project(np.atleast_1d(lat)[bad], np.atleast_1d(lon)[bad])
            dist[bad], offset[bad] = d_all, o_all
        return dist, offset

    def point_at(self, dist) -> tuple[np.ndarray, np.ndarray]:
        dist = np.clip(np.asarray(dist, dtype=float), 0, self.length)
        x = np.interp(dist, self.cum, self.x)
        y = np.interp(dist, self.cum, self.y)
        return PROJ.to_latlon(x, y)

    def slice_latlon(self, start: float, end: float) -> list[tuple[float, float]]:
        """Coordinates of the piece between two distances, as (lon, lat) pairs for GeoJSON."""
        inner = (self.cum > start) & (self.cum < end)
        ds = np.concatenate([[start], self.cum[inner], [end]])
        lat, lon = self.point_at(ds)
        return [(round(float(a), 6), round(float(b), 6)) for a, b in zip(lon, lat, strict=True)]


def epoch_s(ts) -> np.ndarray:
    """Seconds since 1970 for a datetime Series, whatever its unit (ns, us, ms)."""
    import pandas as pd

    ts = pd.to_datetime(ts, utc=True)
    return ((ts - pd.Timestamp(0, tz="UTC")) / pd.Timedelta(seconds=1)).to_numpy(dtype=float)
