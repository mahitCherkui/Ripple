"""Score the predictions the live loop actually served against what really happened.

Replays (evaluation/score_arrivals.py) recompute predictions from recorded data; this
scores the *served* ones, logged once a minute before the bus arrived
(evaluation/live.py), against actual arrivals from the lake. The ledger is verified
first, so every scored file is provably unedited since it was written.

    python -m evaluation.score_live --log data/live_log --lake data/lake
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import pandas as pd

from evaluation.ledger import Ledger
from evaluation.metrics import coverage, horizon_bucket, summarize
from pipeline import lake


def verified_files(log_dir: Path) -> tuple[list[Path], dict]:
    led = log_dir / "ledger.jsonl"
    if not led.exists():
        return [], {"intact": None, "entries": 0}
    intact, n = Ledger.verify(led)
    files, bad = [], 0
    for line in led.read_text().splitlines()[:n]:
        body = json.loads(line)["body"]
        f = log_dir / body["file"]
        if f.exists() and hashlib.sha256(f.read_bytes()).hexdigest() == body["sha256"]:
            files.append(f)
        else:
            bad += 1
    return files, {"intact": intact, "entries": n, "files_failing_hash": bad}


def score(log_dir: Path, lake_root: Path) -> dict:
    files, audit = verified_files(log_dir)
    if not files:
        return {"audit": audit, "note": "no served predictions logged yet"}
    p = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    actual = lake.read("actual_arrivals", lake_root)
    key = actual.drop_duplicates(["trip_id", "stop_sequence"]).set_index(["trip_id", "stop_sequence"])["actual"]
    p["actual"] = key.reindex(pd.MultiIndex.from_frame(p[["trip_id", "stop_sequence"]])).to_numpy()
    p = p.dropna(subset=["actual", "capmetro"])
    p = p[p["actual"] > p["issued_at"]]
    if p.empty:
        return {"audit": audit, "logged_rows": 0, "note": "no logged prediction has an observed arrival yet"}
    p["bucket"] = horizon_bucket((p["actual"] - p["issued_at"]).dt.total_seconds() / 60)
    p["ripple_err_s"] = (p["predicted"] - p["actual"]).dt.total_seconds()
    p["capmetro_err_s"] = (p["capmetro"] - p["actual"]).dt.total_seconds()
    ranged = p.dropna(subset=["low", "high"])

    def cov(g):
        g = g.dropna(subset=["low", "high"])
        return coverage(g["actual"].astype("int64"), g["low"].astype("int64"), g["high"].astype("int64")) \
            if len(g) else None

    return {
        "audit": audit,
        "served_span_utc": [str(p["issued_at"].min()), str(p["issued_at"].max())],
        "overall": {"ripple": summarize(p["ripple_err_s"]), "capmetro": summarize(p["capmetro_err_s"])},
        "coverage_80": cov(ranged),
        "by_horizon": [{"horizon_min": int(b), "n": int(len(g)), "ripple_mae_s": summarize(g["ripple_err_s"])["mae_s"],
                        "capmetro_mae_s": summarize(g["capmetro_err_s"])["mae_s"], "coverage_80": cov(g)}
                       for b, g in p.groupby("bucket")],
        "note": "served live, logged before arrival, ledger-verified; not a replay",
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", type=Path, default=Path("data/live_log"))
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    ap.add_argument("--out", type=Path, default=Path("docs/results/live_served.json"))
    args = ap.parse_args(argv)
    res = score(args.log, args.lake)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=2, default=str))
    print(json.dumps({k: res.get(k) for k in ("audit", "overall", "coverage_80")}, indent=1, default=str))


if __name__ == "__main__":
    main()
