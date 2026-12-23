"""Snap bus GPS points to streets.

Two matchers, following the build guide:

1. RouteProjectionMatcher (working). Every ping carries a trip_id, so we know the planned
   route. Project each point onto that route's shape, only allowing the bus to move forward
   a physically possible distance since its last point. Points more than 50 m from the
   route are flagged `off_route` (detour, deadhead, or a bad fix).

2. HMMMatcher. For off-route stretches (detours), choose among all nearby OpenStreetMap
   streets with a hidden Markov model + Viterbi. Once settled, port it to Rust in matcher/
   and check both give identical answers.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np
import pandas as pd

from pipeline.geo import PROJ, epoch_s
from pipeline.gtfs import Schedule

log = logging.getLogger("ripple.matching")

OFF_ROUTE_M = 50.0
MAX_SPEED_MPS = 35.8  # 80 mph: anything faster between two fixes is not a city bus
BACKTRACK_TOLERANCE_M = 30.0  # GPS noise can put a stopped bus a few metres "behind"


RUN_GAP_S = 3 * 3600


def trip_run(pings: pd.DataFrame) -> pd.Series:
    """Number the separate runs of each (vehicle, trip). Rows must be sorted by both, then ts.

    Trip ids repeat every service day. When the same bus drives the same trip again, it is a
    new run from the start of the route, not a bus that jumped backwards.
    """
    gap = pings.groupby(["vehicle_id", "trip_id"], sort=False)["ts"].diff().dt.total_seconds()
    return (gap > RUN_GAP_S).cumsum().rename("run")


@dataclass
class RouteProjectionMatcher:
    schedule: Schedule
    off_route_m: float = OFF_ROUTE_M

    def match_trip(self, pings: pd.DataFrame, shape_id: str) -> pd.DataFrame:
        """Match one vehicle's pings on one trip. `pings` must be sorted by ts."""
        line = self.schedule.polyline(shape_id)
        lat, lon = pings["lat"].to_numpy(), pings["lon"].to_numpy()
        ts = epoch_s(pings["ts"])
        n = len(pings)
        dist = np.empty(n)
        offset = np.empty(n)
        prev_d, prev_t = None, None
        for i in range(n):
            if prev_d is None:
                lo, hi = 0.0, np.inf
            else:
                dt = max(ts[i] - prev_t, 1.0)
                lo = prev_d - BACKTRACK_TOLERANCE_M
                hi = prev_d + MAX_SPEED_MPS * dt + self.off_route_m
            d, o = line.project(lat[i], lon[i], lo, hi)
            dist[i], offset[i] = d[0], o[0]
            if o[0] <= self.off_route_m or prev_d is None:  # only trust on-route points as the anchor
                prev_d, prev_t = d[0], ts[i]
        out = pings.copy()
        out["shape_id"] = shape_id
        out["dist_m"] = dist
        out["offset_m"] = offset
        out["off_route"] = offset > self.off_route_m
        return out

    def match(self, pings: pd.DataFrame) -> pd.DataFrame:
        """Match every (vehicle, trip) in a pings table."""
        pings = pings.dropna(subset=["trip_id"])
        pings = pings.sort_values(["vehicle_id", "trip_id", "ts"])
        parts, unknown = [], 0
        runs = pings.groupby(["vehicle_id", "trip_id", trip_run(pings)], sort=False)
        for (_vehicle, trip, _run), g in runs:
            shape_id = self.schedule.shape_of(trip)
            if shape_id is None:
                unknown += 1
                continue
            parts.append(self.match_trip(g, shape_id))
        if unknown:
            log.info("%d vehicle-trips had a trip_id missing from the schedule", unknown)
        if not parts:
            return pd.DataFrame()
        out = pd.concat(parts, ignore_index=True)
        log.info(
            "matched %d pings, %.1f%% off-route", len(out), 100 * out["off_route"].mean()
        )
        return out


# ------------------------------------------------------------------- HMM map matching


@dataclass
class Candidate:
    """One street a GPS point might belong to."""

    edge_id: tuple  # (u, v, key) of a directed street edge
    dist_m: float  # distance from the GPS point to the closest spot on that edge
    along_m: float  # how far along the edge that closest spot is
    x: float = 0.0  # the snapped position, local metres
    y: float = 0.0


class StreetGraph:
    """A directed street network with a grid index for "which edges are near this point?".

    Build from OpenStreetMap with `from_osmnx`, or from plain coordinates with `from_edges`
    (used in tests). Shortest paths run on a networkx DiGraph weighted by length.
    """

    CELL_M = 100.0

    def __init__(self, edges: dict[tuple, np.ndarray]):
        import networkx as nx

        self.edges = {}  # edge_id -> (xy array [n, 2], cumulative length)
        self.G = nx.DiGraph()
        self.grid: dict[tuple[int, int], set] = {}
        for eid, xy in edges.items():
            seg = np.hypot(*np.diff(xy, axis=0).T)
            cum = np.concatenate([[0.0], np.cumsum(seg)])
            self.edges[eid] = (xy, cum)
            u, v = eid[0], eid[1]
            length = float(cum[-1])
            # parallel edges between the same nodes: keep the shortest for routing
            if not self.G.has_edge(u, v) or self.G[u][v]["length"] > length:
                self.G.add_edge(u, v, length=length, key=eid)
            lo = np.floor(xy.min(axis=0) / self.CELL_M).astype(int)
            hi = np.floor(xy.max(axis=0) / self.CELL_M).astype(int)
            for cx in range(lo[0], hi[0] + 1):
                for cy in range(lo[1], hi[1] + 1):
                    self.grid.setdefault((cx, cy), set()).add(eid)

    @classmethod
    def from_edges(cls, edges: dict[tuple, list[tuple[float, float]]]) -> StreetGraph:
        """edges: {(u, v, key): [(lat, lon), ...]}"""
        out = {}
        for eid, pts in edges.items():
            lat, lon = np.array(pts).T
            x, y = PROJ.to_xy(lat, lon)
            out[eid] = np.column_stack([x, y])
        return cls(out)

    @classmethod
    def from_osmnx(cls, G) -> StreetGraph:
        out = {}
        for u, v, k, data in G.edges(keys=True, data=True):
            if "geometry" in data:
                lon, lat = np.array(data["geometry"].coords).T
            else:
                lat = np.array([G.nodes[u]["y"], G.nodes[v]["y"]])
                lon = np.array([G.nodes[u]["x"], G.nodes[v]["x"]])
            x, y = PROJ.to_xy(lat, lon)
            out[(u, v, k)] = np.column_stack([x, y])
        return cls(out)

    @classmethod
    def load(cls, path) -> StreetGraph:
        import osmnx as ox

        return cls.from_osmnx(ox.load_graphml(path))

    def near(self, x: float, y: float, radius: float) -> list[Candidate]:
        cx, cy = int(np.floor(x / self.CELL_M)), int(np.floor(y / self.CELL_M))
        r = int(np.ceil(radius / self.CELL_M))
        seen = set()
        for i in range(cx - r, cx + r + 1):
            for j in range(cy - r, cy + r + 1):
                seen |= self.grid.get((i, j), set())
        out = []
        for eid in seen:
            xy, cum = self.edges[eid]
            a, b = xy[:-1], xy[1:]
            d = b - a
            L2 = np.maximum((d**2).sum(axis=1), 1e-9)
            t = np.clip(((x - a[:, 0]) * d[:, 0] + (y - a[:, 1]) * d[:, 1]) / L2, 0, 1)
            px, py = a[:, 0] + t * d[:, 0], a[:, 1] + t * d[:, 1]
            dist = np.hypot(px - x, py - y)
            k = int(np.argmin(dist))
            if dist[k] <= radius:
                along = float(cum[k] + t[k] * np.sqrt(L2[k]))
                out.append(Candidate(eid, float(dist[k]), along, float(px[k]), float(py[k])))
        return out

    def length(self, eid) -> float:
        return float(self.edges[eid][1][-1])


class HMMMatcher:
    """Hidden Markov map matching (Newson & Krumm, 2009).

    Hidden states: candidate streets for each GPS point (all edges within radius_m).

    Emission, "how close is the point?":
        log p(z_t | r) = -0.5 (dist / sigma)^2 - log(sqrt(2 pi) sigma)
    Transition, "does the drive from the last point make sense?":
        log p(r_t | r_{t-1}) = -log(beta) - |great_circle - route| / beta
    where route is the driving distance between the two snapped positions on the directed
    street graph. A frontage road a few metres from the highway has a similar emission,
    but driving to it and back would make `route` much longer than the straight-line
    distance, so the transition term rejects it.

    Cost is bounded two ways: at most `max_candidates` per point (nearest first), and one
    Dijkstra per candidate per step, cut off at the furthest a bus could drive (max speed x
    dt), so a search never wanders across the city.
    """

    def __init__(self, graph: StreetGraph, sigma_m: float = 6.0, beta_m: float = 4.0,
                 radius_m: float = 50.0, max_candidates: int = 8, max_speed_mps: float = MAX_SPEED_MPS):
        self.graph = graph
        self.sigma_m = sigma_m
        self.beta_m = beta_m
        self.radius_m = radius_m
        self.max_candidates = max_candidates
        self.max_speed_mps = max_speed_mps

    @staticmethod
    def estimate_sigma(offsets_m: np.ndarray) -> float:
        """Robust GPS noise from on-route residuals: 1.4826 x median absolute deviation."""
        o = np.asarray(offsets_m, dtype=float)
        o = o[np.isfinite(o)]
        return float(1.4826 * np.median(np.abs(o - np.median(o)))) if len(o) else 6.0

    def candidates(self, lat: float, lon: float) -> list[Candidate]:
        x, y = PROJ.to_xy(lat, lon)
        c = self.graph.near(float(x), float(y), self.radius_m)
        c.sort(key=lambda k: k.dist_m)
        return c[: self.max_candidates]

    def emission_logprob(self, c: Candidate) -> float:
        return -0.5 * (c.dist_m / self.sigma_m) ** 2 - np.log(np.sqrt(2 * np.pi) * self.sigma_m)

    def route_distance(self, a: Candidate, b: Candidate, cutoff: float, sp_cache: dict) -> float:
        """Driving distance from snapped position a to snapped position b (inf if too far)."""
        if a.edge_id == b.edge_id and b.along_m >= a.along_m - 1.0:
            return max(b.along_m - a.along_m, 0.0)
        to_end = self.graph.length(a.edge_id) - a.along_m
        src = a.edge_id[1]
        if src not in sp_cache:
            import networkx as nx

            sp_cache[src] = nx.single_source_dijkstra_path_length(
                self.graph.G, src, cutoff=cutoff, weight="length"
            )
        mid = sp_cache[src].get(b.edge_id[0])
        return np.inf if mid is None else to_end + mid + b.along_m

    def transition_logprob(self, a: Candidate, b: Candidate, gc_dist_m: float, cutoff: float = np.inf,
                           sp_cache: dict | None = None) -> float:
        route = self.route_distance(a, b, cutoff, {} if sp_cache is None else sp_cache)
        if not np.isfinite(route):
            return -np.inf
        return -np.log(self.beta_m) - abs(gc_dist_m - route) / self.beta_m

    def match(self, lat: np.ndarray, lon: np.ndarray, ts: np.ndarray) -> list[Candidate | None]:
        """Most likely street position for each point (None where nothing was in range).

        When no candidate at step t is reachable from step t-1 (a gap, a bad fix, a missing
        street), the chain breaks and decoding restarts there instead of forcing a path.
        """
        lat, lon, ts = map(np.asarray, (lat, lon, ts))
        cands = [self.candidates(a, b) for a, b in zip(lat, lon, strict=True)]
        x, y = PROJ.to_xy(lat, lon)
        out: list[Candidate | None] = [None] * len(lat)
        chain_idx: list[int] = []
        emit: list[np.ndarray] = []
        trans: list[np.ndarray] = []

        def flush():
            if chain_idx:
                path = viterbi(emit, trans)
                for i, k in zip(chain_idx, path, strict=True):
                    out[i] = cands[i][k]
            chain_idx.clear()
            emit.clear()
            trans.clear()

        prev = None
        for i, c in enumerate(cands):
            if not c:
                flush()
                prev = None
                continue
            e = np.array([self.emission_logprob(k) for k in c])
            if prev is None:
                chain_idx.append(i)
                emit.append(e)
                prev = i
                continue
            gc = float(np.hypot(x[i] - x[prev], y[i] - y[prev]))
            dt = max(float(ts[i] - ts[prev]), 1.0)
            cutoff = self.max_speed_mps * dt + 2 * self.radius_m
            cache: dict = {}
            T = np.array([[self.transition_logprob(a, b, gc, cutoff, cache) for b in c] for a in cands[prev]])
            if not np.isfinite(T).any():
                flush()
                chain_idx.append(i)
                emit.append(e)
            else:
                chain_idx.append(i)
                emit.append(e)
                trans.append(T)
            prev = i
        flush()
        return out


def viterbi(log_emit: list[np.ndarray], log_trans: list[np.ndarray]) -> list[int]:
    """Most likely state sequence, in log space.

    log_emit[t]   shape (K_t,)          log p(z_t | state)
    log_trans[t]  shape (K_t, K_{t+1})  log p(state_{t+1} | state_t)
    Returns one state index per time step. O(sum_t K_t * K_{t+1}).
    """
    if not log_emit:
        return []
    if len(log_trans) != len(log_emit) - 1:
        raise ValueError("need exactly one transition matrix between each pair of steps")
    score = np.asarray(log_emit[0], dtype=float)
    back = []
    for t, T in enumerate(log_trans, start=1):
        T = np.asarray(T, dtype=float)
        total = score[:, None] + T  # [K_{t-1}, K_t]
        best_prev = np.argmax(total, axis=0)
        score = total[best_prev, np.arange(T.shape[1])] + np.asarray(log_emit[t], dtype=float)
        back.append(best_prev)
    path = [int(np.argmax(score))]
    for bp in reversed(back):
        path.append(int(bp[path[-1]]))
    return path[::-1]
