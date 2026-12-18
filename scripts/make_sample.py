"""Build the committed one-hour sample: data/sample/raw/ (small enough for git, real data).

Copies the raw snapshots for a window and writes a trimmed GTFS zip holding only the trips
seen in that window (the full schedule is 48 MB, mostly shapes and stop times).

    python scripts/make_sample.py --raw data/raw --minutes 60
"""

from __future__ import annotations

import argparse
import gzip
import io
import shutil
import sys
import zipfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.parse import parse_vehicle_positions  # noqa: E402

FEEDS = ["vehicle_positions", "trip_updates", "incidents", "road_conditions", "weather"]


def snapshot_files(raw: Path, feed: str):
    for p in sorted((raw / feed).glob("*/*/*")):
        if not p.name.endswith(".tmp"):
            yield int(p.name.split(".")[0]), p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--out", type=Path, default=Path("data/sample/raw"))
    ap.add_argument("--minutes", type=float, default=60)
    args = ap.parse_args()

    vp = list(snapshot_files(args.raw, "vehicle_positions"))
    start = vp[0][0]
    end = start + int(args.minutes * 60 * 1000)
    if args.out.exists():
        shutil.rmtree(args.out)

    for feed in FEEDS:
        n = 0
        for ms, p in snapshot_files(args.raw, feed):
            # slow feeds: keep the snapshot just before the window too, it was "known" at start
            if ms <= end and (ms >= start or feed in ("incidents", "road_conditions", "weather")):
                dest = args.out / p.relative_to(args.raw)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dest)
                n += 1
        print(f"  {feed:<18} {n} snapshots")

    pings = parse_vehicle_positions(args.out)
    trips = set(pings["trip_id"].dropna())

    gtfs = sorted((args.raw / "gtfs_static").glob("*/*/*.zip"))[-1]
    dest = args.out / gtfs.relative_to(args.raw)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(gtfs) as zin, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zout:
        def read(name):
            return pd.read_csv(io.TextIOWrapper(zin.open(name), encoding="utf-8-sig"), dtype=str)

        t = read("trips.txt")
        t = t[t["trip_id"].isin(trips)]
        shapes = set(t["shape_id"])
        st = read("stop_times.txt")
        st = st[st["trip_id"].isin(trips)]
        tables = {
            "trips.txt": t,
            "stop_times.txt": st,
            "shapes.txt": read("shapes.txt").pipe(lambda d: d[d["shape_id"].isin(shapes)]),
            "stops.txt": read("stops.txt"),  # all stops: the site's stop search needs them
            "routes.txt": read("routes.txt"),
            "calendar_dates.txt": read("calendar_dates.txt"),
        }
        for name in zin.namelist():
            if name in tables:
                zout.writestr(name, tables[name].to_csv(index=False))
            elif name.endswith(".txt") and zin.getinfo(name).file_size < 1_000_000:
                zout.writestr(name, zin.read(name))
    print(f"  gtfs               {len(trips)} trips, {len(shapes)} shapes -> {dest.stat().st_size / 1e6:.1f} MB")
    total = sum(p.stat().st_size for p in args.out.rglob("*") if p.is_file())
    print(f"sample: {total / 1e6:.1f} MB in {args.out}")
    _ = gzip  # snapshots are copied as-is (already gzipped by the recorder)
    return 0


if __name__ == "__main__":
    sys.exit(main())
