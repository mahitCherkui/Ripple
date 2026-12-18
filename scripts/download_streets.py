"""Download Austin's drivable street network from OpenStreetMap (once) for HMM map matching.

    python scripts/download_streets.py      # -> data/external/austin_drive.graphml

The polygon covers CapMetro's service core. Edges carry length (m) and geometry.
"""

from __future__ import annotations

import sys
from pathlib import Path

import osmnx as ox

OUT = Path("data/external/austin_drive.graphml")
# north, south, east, west: Austin plus the main suburbs CapMetro serves
BBOX = (-98.00, 30.10, -97.55, 30.55)  # left, bottom, right, top


MIRRORS = [
    "https://overpass-api.de/api",
    "https://overpass.private.coffee/api",
    "https://overpass.kumi.systems/api",
    "https://maps.mail.ru/osm/tools/overpass/api",
]


def main() -> int:
    ox.settings.use_cache = True
    ox.settings.requests_timeout = 300
    ox.settings.cache_folder = "data/external/osm_cache"
    G, last_error = None, None
    for url in MIRRORS:  # the main Overpass server is often overloaded; try mirrors in turn
        ox.settings.overpass_url = url
        try:
            print(f"trying {url}", flush=True)
            G = ox.graph_from_bbox(BBOX, network_type="drive", simplify=True, retain_all=False)
            break
        except Exception as exc:
            last_error = exc
            print(f"  failed: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
    if G is None:
        raise SystemExit(f"all Overpass mirrors failed: {last_error}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    ox.save_graphml(G, OUT)
    print(f"{G.number_of_nodes():,} nodes, {G.number_of_edges():,} edges -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
