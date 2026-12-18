"""Health report: is every feed arriving, and is every model fresh? (monitoring)

Reads only the raw snapshot folders and model files, so it works even when the lake
build has failed. Writes health.json next to the website export:

  feeds:   last snapshot age, snapshots in the last hour vs expected, longest gap
  models:  file age of each trained model
  status:  "ok" / "late" / "down" per feed (late > 3x its interval, down > 15 min)

    python -m evaluation.health --raw data/raw --out data/export/v1/health.json
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from recorder.recorder import FEEDS

MODELS = ["data/models/crash_duration.pkl", "data/models/arrival_gbm.pkl"]


def feed_health(raw: Path, now: float) -> list[dict]:
    out = []
    for f in FEEDS:
        files = sorted((raw / f.name).glob("*/*/*.*"))
        stamps = sorted(int(p.name.split(".")[0]) / 1000 for p in files)
        hour = [t for t in stamps if t > now - 3600]
        gaps = [b - a for a, b in zip(hour, hour[1:], strict=False)]
        age = now - stamps[-1] if stamps else None
        # only fast feeds are judged on age; changes-only storage means a quiet slow feed
        # (incidents, weather) can go a long time without a new file and still be healthy
        fast = f.every_s <= 60
        if age is None or (fast and age > 900):
            status = "down"
        elif fast and age > 3 * f.every_s + 30:
            status = "late"
        else:
            status = "ok"
        out.append({
            "feed": f.name,
            "interval_s": f.every_s,
            "last_snapshot_age_s": round(age, 1) if age is not None else None,
            # changes-only storage: slow feeds legitimately save fewer files than polls
            "snapshots_last_hour": len(hour),
            "polls_expected_last_hour": int(3600 // f.every_s),
            "longest_gap_last_hour_s": round(max(gaps), 1) if gaps else None,
            "total_snapshots": len(stamps),
            "status": status,
        })
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--out", type=Path, default=Path("data/export/v1/health.json"))
    args = ap.parse_args(argv)
    now = time.time()
    feeds = feed_health(args.raw, now)
    models = [{"model": m, "age_h": round((now - Path(m).stat().st_mtime) / 3600, 2) if Path(m).exists() else None}
              for m in MODELS]
    res = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
           "overall": "ok" if all(f["status"] == "ok" for f in feeds) else "degraded",
           "feeds": feeds, "models": models}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
