"""HMM map matching on small hand-built street networks with known answers."""

import numpy as np

from pipeline.geo import PROJ
from pipeline.matching import HMMMatcher, StreetGraph


def ll(x, y):
    lat, lon = PROJ.to_latlon(x, y)
    return float(lat), float(lon)


def frontage_network():
    """A 2 km highway (H) going north and a frontage road (F) 25 m east of it, joined only
    by ramps at the ends. Driving from H to F means going to the end and back."""
    return StreetGraph.from_edges(
        {
            ("h0", "h1", 0): [ll(0, 0), ll(0, 2000)],
            ("f0", "f1", 0): [ll(25, 0), ll(25, 2000)],
            ("h1", "f1", 0): [ll(0, 2000), ll(25, 2000)],
            ("x", "h0", 0): [ll(0, -200), ll(0, 0)],
            ("x", "f0", 0): [ll(25, -200), ll(25, 0)],
        }
    )


def test_frontage_road_does_not_steal_highway_points():
    g = frontage_network()
    rng = np.random.default_rng(0)
    ys = np.arange(100, 1900, 150.0)  # a bus every 15 s at 10 m/s
    xs = rng.normal(0, 6, len(ys))
    xs[[3, 6, 8]] = [15.0, 16.0, 14.0]  # three noisy fixes closer to the frontage road
    lat, lon = PROJ.to_latlon(xs, ys)
    hmm = HMMMatcher(g, sigma_m=6, beta_m=4)
    nearest = [min(hmm.candidates(a, b), key=lambda c: c.dist_m).edge_id[0] for a, b in zip(lat, lon, strict=True)]
    assert nearest.count("f0") >= 3  # the naive answer is wrong for those points
    path = hmm.match(lat, lon, np.arange(len(ys)) * 15.0)
    assert all(c is not None and c.edge_id == ("h0", "h1", 0) for c in path)


def test_turn_at_intersection_is_followed():
    """North on one street, then east on another: the matcher must follow the turn."""
    g = StreetGraph.from_edges(
        {
            ("a", "b", 0): [ll(0, 0), ll(0, 1000)],
            ("b", "c", 0): [ll(0, 1000), ll(1000, 1000)],
            ("b", "d", 0): [ll(0, 1000), ll(0, 2000)],  # straight on: the wrong way
        }
    )
    pts = [(0, 200), (0, 500), (0, 800), (150, 1000), (450, 1000), (750, 1000)]
    lat, lon = PROJ.to_latlon(*np.array(pts, dtype=float).T)
    path = HMMMatcher(g).match(lat, lon, np.arange(len(pts)) * 30.0)
    assert [c.edge_id[1] for c in path] == ["b", "b", "b", "c", "c", "c"]


def test_chain_breaks_instead_of_forcing_a_bad_path():
    g = frontage_network()
    lat, lon = PROJ.to_latlon(np.array([0.0, 0.0, 5000.0, 0.0]), np.array([100.0, 250.0, 250.0, 400.0]))
    path = HMMMatcher(g).match(lat, lon, np.array([0, 15, 30, 45.0]))
    assert path[2] is None  # 5 km away from every street: no candidate
    assert path[0] is not None and path[3] is not None


def test_sigma_estimate_is_robust():
    offsets = np.concatenate([np.abs(np.random.default_rng(0).normal(0, 5, 1000)), [400, 900]])
    s = HMMMatcher.estimate_sigma(offsets)
    assert 2 < s < 6


def test_route_distance_on_same_edge_and_across_nodes():
    g = frontage_network()
    hmm = HMMMatcher(g)
    a = min(hmm.candidates(*ll(0, 500)), key=lambda c: c.dist_m)
    b = min(hmm.candidates(*ll(0, 900)), key=lambda c: c.dist_m)
    assert abs(hmm.route_distance(a, b, np.inf, {}) - 400) < 1
    f = [c for c in hmm.candidates(*ll(25, 900)) if c.edge_id[0] == "f0"][0]
    # highway -> frontage has no direct link in this direction (one-way ramp at the top
    # goes h1 -> f1, and f0 -> f1 is northbound), so it is unreachable going backward
    assert hmm.route_distance(a, f, 5000, {}) == np.inf
