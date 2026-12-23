"""Live arrival predictions, refreshed every 15 seconds (serving, separate from training).

The hourly refresh (scripts/refresh_once.sh) rebuilds the lake and retrains; that is the
right way to *train* and far too slow to *serve*. This loop keeps the trained model, the
schedule, street segments and usual speeds in memory, and on every tick:

  1. reads only the newest raw snapshots (last 15 min of bus positions, 30 min of CapMetro
     predictions, 2 h of incident versions),
  2. matches those pings to routes and measures live segment speeds from them,
  3. predicts every upcoming stop for every bus, corrects with the trained model, adds the
     calibrated 80% range, flags crashes on the path ahead,
  4. swaps a complete new arrivals/ folder into the export in one rename.

It reloads the model and lake-derived state whenever the hourly refresh replaces them.
Per-tick timing goes to <out>/live.json, so latency is measured, not claimed.

    python -m evaluation.live            # until Ctrl-C
    python -m evaluation.live --once     # one tick, for testing
"""

from __future__ import annotations

import argparse
import logging
import os
import pickle
import shutil
import time
from pathlib import Path

import pandas as pd

from evaluation.export import active_incidents as export_active_incidents
from evaluation.export import arrivals, iso, write
from models.arrival import ArrivalPredictor
from pipeline import lake
from pipeline.gtfs import Schedule
from pipeline.matching import RouteProjectionMatcher
from pipeline.parse import parse_incidents, parse_trip_updates, parse_vehicle_positions
from pipeline.speeds import intervals, segment_speeds

log = logging.getLogger("ripple.live")
PING_WINDOW = pd.Timedelta("15min")  # history for matching, pace and live speeds
OFFICIAL_WINDOW = pd.Timedelta("30min")
INCIDENT_WINDOW = pd.Timedelta("2h")
SWAP_LOCK = "data/export/.swap.lock"  # shared with scripts/refresh_once.sh


class SwapLock:
    """mkdir lock shared with the hourly refresh, so neither swaps folders mid-way of the other."""

    def __init__(self, path: str = SWAP_LOCK, wait_s: float = 10.0):
        self.path, self.wait_s = Path(path), wait_s

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        t0 = time.monotonic()
        while True:
            try:
                self.path.mkdir()
                return self
            except FileExistsError:
                if time.monotonic() - t0 > self.wait_s:
                    raise TimeoutError(f"{self.path} held") from None
                time.sleep(0.2)

    def __exit__(self, *exc):
        self.path.rmdir()


class LiveState:
    """Everything that changes hourly at most; reloaded when the refresh replaces it."""

    def __init__(self, raw: Path, lake_root: Path, model_path: Path):
        self.raw, self.lake_root, self.model_path = raw, lake_root, model_path
        self._stamp = None
        self.reload_if_changed()

    def _current_stamp(self):
        files = [self.lake_root / "segments.parquet", self.model_path]
        return tuple(f.stat().st_mtime if f.exists() else 0 for f in files)

    def reload_if_changed(self) -> bool:
        stamp = self._current_stamp()
        if stamp == self._stamp:
            return False
        t = time.perf_counter()
        self.schedule = Schedule.load(self.raw, self.lake_root / "gtfs")
        self.matcher = RouteProjectionMatcher(self.schedule)
        self.segments = pd.read_parquet(self.lake_root / "segments.parquet")
        self.lake_speeds = lake.read("segment_speeds", self.lake_root)
        matched = lake.read("matched_pings", self.lake_root)
        # dwell per stop from the whole recording, not a 15-minute window
        self.predictor = ArrivalPredictor(self.schedule, self.segments).fit_dwell(intervals(matched, self.schedule))
        self.bundle = None
        if self.model_path.exists():
            with open(self.model_path, "rb") as fh:
                self.bundle = pickle.load(fh)
        self._stamp = stamp
        log.info("loaded state in %.1fs (model %s)", time.perf_counter() - t,
                 "present" if self.bundle else "missing")
        return True


def tick(state: LiveState, out: Path, now: pd.Timestamp | None = None, log_dir: Path | None = None) -> dict:
    now = now or pd.Timestamp.now(tz="UTC")
    t0 = time.perf_counter()
    timing = {}

    pings = parse_vehicle_positions(state.raw, since=now - PING_WINDOW)
    if pings.empty:
        return {"generated_at": iso(now), "status": "no recent bus positions"}
    timing["read_s"] = time.perf_counter() - t0

    t = time.perf_counter()
    matched = state.matcher.match(pings.drop(columns=["date"], errors="ignore"))
    iv = intervals(matched, state.schedule)
    live_speeds = segment_speeds(iv, state.segments) if not iv.empty else pd.DataFrame()
    speeds = pd.concat([state.lake_speeds, live_speeds], ignore_index=True)
    speeds = speeds.drop_duplicates(["segment_id", "block"], keep="last")  # live blocks win
    timing["match_speeds_s"] = time.perf_counter() - t

    t = time.perf_counter()
    official = parse_trip_updates(state.raw, since=now - OFFICIAL_WINDOW)
    versions = parse_incidents(state.raw, since=now - INCIDENT_WINDOW)
    at = matched["fetched_at"].max()
    inc = export_active_incidents(versions, at) if not versions.empty else pd.DataFrame(columns=["lat", "lon"])
    timing["read_other_s"] = time.perf_counter() - t

    t = time.perf_counter()
    staging = out.parent / f".{out.name}_live_staging"  # outside out/: the hourly swap replaces out/
    shutil.rmtree(staging, ignore_errors=True)
    served: list = []
    n = arrivals(state.schedule, state.segments, matched, speeds, official, inc, at, None, staging,
                 predictor=state.predictor, bundle=state.bundle, rows_out=served)
    timing["predict_write_s"] = time.perf_counter() - t
    # no bus has an upcoming stop (e.g. 5 am before service): publish an empty arrivals set
    # rather than failing; stale per-stop files from the last tick must not linger
    (staging / "arrivals").mkdir(parents=True, exist_ok=True)

    # swap the complete folder in: no stale stop files, no half-updated set
    with SwapLock():
        target, old = out / "arrivals", out / ".arrivals_old"
        shutil.rmtree(old, ignore_errors=True)
        if target.exists():
            os.replace(target, old)
        os.replace(staging / "arrivals", target)
    shutil.rmtree(old, ignore_errors=True)
    shutil.rmtree(staging, ignore_errors=True)

    info = {
        "generated_at": iso(now),
        "data_as_of": iso(at),
        "data_age_s": round((now - at).total_seconds(), 1),
        "tick_s": round(time.perf_counter() - t0, 2),
        "steps_s": {k: round(v, 2) for k, v in timing.items()},
        "buses": int(matched.loc[~matched["off_route"], "vehicle_id"].nunique()),
        "stops_with_arrivals": n,
        "active_incidents": len(inc),
        "model": "trained" if state.bundle else "physics only",
        "status": "ok",
    }
    if served and log_dir is not None:
        info["logged"] = log_served(served[0], log_dir, now)
    write(out / "live.json", info)
    return info


def log_served(p: pd.DataFrame, log_dir: Path, now: pd.Timestamp) -> bool:
    """Save what was served, once a minute, before any of those buses arrive.

    One Parquet file per minute; its SHA-256 goes into a hash-chained ledger, so a logged
    prediction cannot be edited afterward without breaking every later hash.
    """
    import hashlib

    from evaluation.ledger import Ledger

    minute = now.floor("min")
    day = minute.tz_convert("America/Chicago").strftime("%Y-%m-%d")
    f = log_dir / f"date={day}" / f"{minute.strftime('%Y%m%dT%H%M')}.parquet"
    if f.exists():
        return False
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    p.rename(columns={"shown": "predicted"}).to_parquet(tmp, index=False)
    os.replace(tmp, f)
    digest = hashlib.sha256(f.read_bytes()).hexdigest()
    Ledger(log_dir / "ledger.jsonl").append({"file": str(f.relative_to(log_dir)), "sha256": digest,
                                             "rows": int(len(p))})
    return True


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    ap.add_argument("--model", type=Path, default=Path("data/models/arrival_gbm.pkl"))
    ap.add_argument("--out", type=Path, default=Path("data/export/v1"))
    ap.add_argument("--every", type=float, default=15.0, help="seconds between ticks")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--log", type=Path, default=Path("data/live_log"), help="served-prediction log")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    state = LiveState(args.raw, args.lake, args.model)
    while True:
        started = time.monotonic()
        try:
            state.reload_if_changed()
            info = tick(state, args.out, log_dir=args.log)
            log.info("tick %.2fs, data %.0fs old, %s buses, %s stops", info.get("tick_s", 0),
                     info.get("data_age_s", -1), info.get("buses"), info.get("stops_with_arrivals"))
        except Exception:  # keep serving: one bad snapshot must not stop the loop
            log.exception("tick failed")
        if args.once:
            break
        time.sleep(max(0.0, args.every - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
