"""Ripple recorder: saves every public feed as raw, timestamped snapshots.

Rule #1 of the project: save what was known *at the time*. Crash reports are edited after
they are posted, schedules change, and CapMetro's own predictions vanish once the bus
arrives. If we only kept the latest copy, models would train on information they could
never have had live. So the recorder never parses or cleans anything; it writes the exact
bytes each feed returned, named by the time we fetched them.

Layout on disk (one file per fetch, written atomically):

    data/raw/<feed>/<YYYY-MM-DD>/<HH>/<fetched_at_ms>.<ext>.gz

Identical consecutive payloads are skipped (the feed did not change), which roughly halves
disk use for the slow feeds without losing any information.

Usage:
    python -m recorder.recorder --check          # fetch each feed once and validate it
    python -m recorder.recorder                  # record forever
    python -m recorder.recorder --minutes 60 --out data/sample/raw   # one-hour sample
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import os
import random
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import requests

log = logging.getLogger("ripple.recorder")

USER_AGENT = "ripple-recorder/0.1 (+https://github.com/mahitCherkui/Ripple)"


def _incidents_url() -> str:
    # Everything that is active, or changed in the last 2 hours. Re-fetching changed rows
    # is what lets us rebuild each report's version history (incident_versions table).
    since = (datetime.now(UTC) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    where = (
        f"traffic_report_status='ACTIVE' OR traffic_report_status_date_time > '{since}'"
    )
    return (
        "https://data.austintexas.gov/resource/dx9v-zd7x.json"
        f"?$limit=5000&$order=published_date DESC&$where={where}"
    )


@dataclass
class Feed:
    name: str
    url: str | object  # a string, or a zero-arg callable that builds the URL at fetch time
    every_s: float
    ext: str
    validate: object = None  # callable(bytes) -> str summary; raises on bad payload
    last_hash: str | None = field(default=None, repr=False)

    def resolve_url(self) -> str:
        return self.url() if callable(self.url) else self.url


# ---------------------------------------------------------------------------- validators


def _validate_gtfs_rt(payload: bytes) -> str:
    from google.transit import gtfs_realtime_pb2

    msg = gtfs_realtime_pb2.FeedMessage()
    msg.ParseFromString(payload)
    if not msg.entity:
        raise ValueError("GTFS-realtime feed has no entities")
    age = time.time() - msg.header.timestamp
    if age > 300:
        raise ValueError(f"feed header is {age:.0f}s old")
    return f"{len(msg.entity)} entities, header {age:.0f}s old"


def _validate_json_list(payload: bytes) -> str:
    data = json.loads(payload)
    if not isinstance(data, list):
        raise ValueError(f"expected a JSON list, got {type(data).__name__}")
    return f"{len(data)} rows"


def _validate_zip(payload: bytes) -> str:
    if payload[:2] != b"PK":
        raise ValueError("not a zip file")
    return f"{len(payload) / 1e6:.1f} MB zip"


FEEDS: list[Feed] = [
    Feed(
        "vehicle_positions",
        "https://data.texas.gov/download/eiei-9rpf/application%2Foctet-stream",
        15,
        "pb",
        _validate_gtfs_rt,
    ),
    Feed(
        "trip_updates",
        "https://data.texas.gov/download/rmk2-acnw/application%2Foctet-stream",
        60,
        "pb",
        _validate_gtfs_rt,
    ),
    Feed("incidents", _incidents_url, 300, "json", _validate_json_list),
    Feed(
        "road_conditions",
        "https://data.austintexas.gov/resource/ypbq-i42h.json?$limit=500&$order=timestamp DESC",
        300,
        "json",
        _validate_json_list,
    ),
    Feed(
        "weather",
        "https://aviationweather.gov/api/data/metar?ids=KAUS&format=json&hours=2",
        600,
        "json",
        _validate_json_list,
    ),
    Feed(
        "gtfs_static",
        "https://data.texas.gov/download/r4v4-vz24/application%2Fx-zip-compressed",
        86400,
        "zip",
        _validate_zip,
    ),
]


# ---------------------------------------------------------------------------- recording


def snapshot_path(root: Path, feed: Feed, fetched_at: datetime) -> Path:
    ms = int(fetched_at.timestamp() * 1000)
    day = fetched_at.strftime("%Y-%m-%d")
    hour = fetched_at.strftime("%H")
    suffix = f".{feed.ext}" if feed.ext == "zip" else f".{feed.ext}.gz"
    return root / feed.name / day / hour / f"{ms}{suffix}"


def write_atomic(path: Path, payload: bytes, compress: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    data = gzip.compress(payload, compresslevel=6) if compress else payload
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)  # readers never see a half-written file


def fetch(session: requests.Session, feed: Feed, timeout: float = 30) -> bytes:
    resp = session.get(feed.resolve_url(), timeout=timeout)
    resp.raise_for_status()
    return resp.content


def record_once(session: requests.Session, feed: Feed, root: Path) -> Path | None:
    """Fetch one snapshot. Returns the written path, or None if the payload was unchanged."""
    fetched_at = datetime.now(UTC)
    payload = fetch(session, feed)
    if feed.validate:
        feed.validate(payload)
    digest = hashlib.sha256(payload).hexdigest()
    if digest == feed.last_hash:
        return None
    feed.last_hash = digest
    path = snapshot_path(root, feed, fetched_at)
    write_atomic(path, payload, compress=feed.ext != "zip")
    return path


class Recorder:
    """One thread per feed, so a slow 48 MB schedule download never delays bus positions."""

    def __init__(self, feeds: list[Feed], root: Path, until: float | None = None):
        self.feeds = feeds
        self.root = root
        self.until = until
        self.stop = threading.Event()
        self.stats = {f.name: {"saved": 0, "unchanged": 0, "errors": 0} for f in feeds}

    def _loop(self, feed: Feed) -> None:
        session = requests.Session()
        session.headers["User-Agent"] = USER_AGENT
        failures = 0
        next_at = time.monotonic()
        while not self.stop.is_set():
            if self.until and time.time() >= self.until:
                break
            try:
                path = record_once(session, feed, self.root)
                key = "saved" if path else "unchanged"
                self.stats[feed.name][key] += 1
                failures = 0
                next_at += feed.every_s
            except Exception as exc:  # keep recording no matter what one feed does
                failures += 1
                self.stats[feed.name]["errors"] += 1
                backoff = min(feed.every_s, 2**failures) + random.random()
                log.warning("%s failed (%s); retry in %.0fs", feed.name, exc, backoff)
                next_at = time.monotonic() + backoff
            # never drift: if a fetch took longer than the period, fetch again right away
            self._wait_until(next_at)
            next_at = max(next_at, time.monotonic())

    def _wait_until(self, next_at: float) -> None:
        """Wait for the next fetch, but never past the end of the recording.

        Waits in short steps against the wall clock: the monotonic clock stops while a Mac
        sleeps, so one long wait (the schedule feed's is a day) would outlive the deadline.
        """
        while not self.stop.is_set() and (left := next_at - time.monotonic()) > 0:
            if self.until:
                left = min(left, self.until - time.time())
                if left <= 0:
                    return
            self.stop.wait(min(left, 30.0))

    def run(self) -> None:
        threads = [
            threading.Thread(target=self._loop, args=(f,), name=f.name, daemon=True)
            for f in self.feeds
        ]
        for t in threads:
            t.start()
        last_report = time.monotonic()
        while any(t.is_alive() for t in threads) and not self.stop.is_set():
            self.stop.wait(1)
            if time.monotonic() - last_report > 300:
                log.info("stats %s", json.dumps(self.stats))
                last_report = time.monotonic()
        self.stop.set()
        for t in threads:
            t.join(timeout=35)
        log.info("final stats %s", json.dumps(self.stats))


def check(feeds: list[Feed]) -> int:
    """Fetch each feed once, validate it, print a line per feed. Exit 1 if any fail."""
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    bad = 0
    for feed in feeds:
        t0 = time.monotonic()
        try:
            summary = feed.validate(fetch(session, feed)) if feed.validate else "ok"
            print(f"  ok    {feed.name:<18} {summary}  ({time.monotonic() - t0:.1f}s)")
        except Exception as exc:
            bad += 1
            print(f"  FAIL  {feed.name:<18} {exc}")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--check", action="store_true", help="fetch each feed once and exit")
    ap.add_argument("--out", type=Path, default=Path("data/raw"), help="snapshot root")
    ap.add_argument("--minutes", type=float, help="stop after this many minutes")
    ap.add_argument("--feeds", help="comma-separated subset of feeds")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    feeds = FEEDS
    if args.feeds:
        wanted = set(args.feeds.split(","))
        feeds = [f for f in FEEDS if f.name in wanted]
        if missing := wanted - {f.name for f in feeds}:
            ap.error(f"unknown feeds: {', '.join(sorted(missing))}")

    if args.check:
        return check(feeds)

    until = time.time() + args.minutes * 60 if args.minutes else None
    rec = Recorder(feeds, args.out, until)
    signal.signal(signal.SIGTERM, lambda *_: rec.stop.set())
    signal.signal(signal.SIGINT, lambda *_: rec.stop.set())
    log.info("recording %d feeds to %s", len(feeds), args.out)
    rec.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
