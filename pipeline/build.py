"""Run the whole pipeline: raw snapshots -> lake tables -> segments, speeds, arrivals.

    python -m pipeline.build --raw data/raw --lake data/lake

Same input, same output: replaying an old hour through this produces identical tables,
which tests/test_replay.py checks.
"""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

import pandas as pd

from pipeline import lake, parse
from pipeline.gtfs import Schedule
from pipeline.matching import RouteProjectionMatcher
from pipeline.speeds import actual_arrivals, build_segments, intervals, segment_speeds

log = logging.getLogger("ripple.build")


STREETS = Path("data/external/austin_drive.graphml")


def build(raw: Path, lake_root: Path, streets: Path | None = None) -> dict:
    t0 = time.perf_counter()
    stats = {}
    tables = {}
    for table, parser in parse.PARSERS.items():
        tables[table] = df = parser(raw)
        lake.write_partitioned(df, table, lake_root)
        stats[table] = len(df)

    schedule = Schedule.load(raw, lake_root / "gtfs")
    pings = tables["pings"]
    if pings.empty:
        log.warning("no pings; nothing more to build")
        return stats

    t = time.perf_counter()
    matched = RouteProjectionMatcher(schedule).match(pings.drop(columns=["date"]))
    stats["match_points_per_s"] = round(len(matched) / (time.perf_counter() - t))
    if streets is not None and streets.exists():
        from pipeline.detours import match_detours
        from pipeline.matching import StreetGraph

        graph = StreetGraph.load(streets)
        matched, det = match_detours(matched, graph)
        stats.update(det)
    matched["date"] = parse._local_date(matched["ts"])
    lake.write_partitioned(matched, "matched_pings", lake_root)
    stats["matched_pings"] = len(matched)
    stats["off_route_pct"] = round(100 * float(matched["off_route"].mean()), 2)

    # Shapes buses have driven, plus every shape scheduled from the first recorded day to two
    # days past the last: weekend and holiday trips use shapes a weekday never shows, and the
    # live loop can only predict a trip whose shape has segments.
    days = pd.date_range(matched["date"].min(), matched["date"].max(), freq="D").union(
        pd.date_range(matched["date"].max(), periods=3, freq="D"))
    shapes = set(matched["shape_id"].dropna()) | schedule.shapes_in_service(days.strftime("%Y%m%d"))
    segments = build_segments(schedule, sorted(shapes))
    segments.to_parquet(lake_root / "segments.parquet", index=False)
    stats["segments"] = len(segments)

    iv = intervals(matched, schedule)
    speeds = segment_speeds(iv, segments)
    if not speeds.empty:
        speeds["date"] = parse._local_date(speeds["block"])
        lake.write_partitioned(speeds, "segment_speeds", lake_root)
    stats["segment_speeds"] = len(speeds)

    arr = actual_arrivals(matched, schedule)
    if not arr.empty:
        arr["date"] = parse._local_date(arr["actual"])
        lake.write_partitioned(arr, "actual_arrivals", lake_root)
    stats["actual_arrivals"] = len(arr)
    stats["seconds"] = round(time.perf_counter() - t0, 1)
    return stats


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    ap.add_argument("--streets", type=Path, default=STREETS,
                    help="OSM graph for HMM detour matching (scripts/download_streets.py); skipped if missing")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    for k, v in build(args.raw, args.lake, args.streets).items():
        print(f"  {k:<22} {v}")


if __name__ == "__main__":
    main()
