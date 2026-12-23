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
from evaluation.metrics import coverage, epoch_s, horizon_bucket, summarize
from evaluation.outcomes import match_actual
from pipeline import lake

# Before this moment a calibration bug narrowed ranges below the model's own band (30 s wide at
# 30+ minutes ahead). The repair is visible in the log itself: from 15:25 UTC the same ranges are
# over 450 s wide. Both periods are reported; the total is never replaced by the better one.
RANGES_REPAIRED = pd.Timestamp("2026-12-18 15:30", tz="UTC")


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
    p["actual"] = match_actual(p, actual)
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
        return coverage(epoch_s(g["actual"]), epoch_s(g["low"]), epoch_s(g["high"])) \
            if len(g) else None

    return {
        "audit": audit,
        "served_span_utc": [str(p["issued_at"].min()), str(p["issued_at"].max())],
        "overall": {"ripple": summarize(p["ripple_err_s"]), "capmetro": summarize(p["capmetro_err_s"])},
        "coverage_80": cov(ranged),
        "ranges_since_repair": since_repair(ranged),
        "by_horizon": [{"horizon_min": int(b), "n": int(len(g)), "ripple_mae_s": summarize(g["ripple_err_s"])["mae_s"],
                        "capmetro_mae_s": summarize(g["capmetro_err_s"])["mae_s"], "coverage_80": cov(g)}
                       for b, g in p.groupby("bucket")],
        "by_hour": by_hour(p),
        "recent": recent(p),
        "note": "served live, logged before arrival, ledger-verified; not a replay",
    }


def since_repair(ranged: pd.DataFrame) -> dict:
    """Range coverage since the calibration bug was fixed, by how far ahead the bus was."""
    g = ranged[ranged["issued_at"] >= RANGES_REPAIRED]

    def cov(x):
        return coverage(epoch_s(x["actual"]), epoch_s(x["low"]), epoch_s(x["high"])) if len(x) else None

    return {"from_utc": str(RANGES_REPAIRED), "n": int(len(g)), "coverage_80": cov(g),
            "before": cov(ranged[ranged["issued_at"] < RANGES_REPAIRED]),
            "by_horizon": {int(b): cov(x) for b, x in g.groupby("bucket")}}


LOCAL_TZ = "America/Chicago"
RECENT = pd.Timedelta(hours=6)
# A prediction can only be scored once its bus arrives, so the newest hour holds mostly short
# trips until about an hour has passed. Those hours are reported but flagged as settling.
SETTLE = pd.Timedelta(minutes=60)


def _summary(g: pd.DataFrame) -> dict:
    r, c = summarize(g["ripple_err_s"]), summarize(g["capmetro_err_s"])
    ranged = g.dropna(subset=["low", "high"])
    cov = coverage(epoch_s(ranged["actual"]), epoch_s(ranged["low"]), epoch_s(ranged["high"])) \
        if len(ranged) else None
    return {"n": int(len(g)), "ripple_mae_s": r["mae_s"], "capmetro_mae_s": c["mae_s"],
            "ripple_median_ae_s": r["median_ae_s"], "capmetro_median_ae_s": c["median_ae_s"],
            "coverage_80": cov}


def by_hour(p: pd.DataFrame) -> list[dict]:
    """One row per local hour of issue, so a fix or a regression shows up when it happened
    instead of being averaged into the whole day."""
    last = p["actual"].max()
    hours = p["issued_at"].dt.tz_convert(LOCAL_TZ).dt.floor("h")
    out = []
    for h, g in p.groupby(hours):
        row = {"hour_local": h.isoformat(), **_summary(g)}
        row["settling"] = bool(h.tz_convert("UTC") + pd.Timedelta(hours=1) + SETTLE > last)
        out.append(row)
    return out


def recent(p: pd.DataFrame) -> dict:
    """The last six settled hours: what riders are getting now, not what they got overnight."""
    end = p["actual"].max() - SETTLE
    g = p[(p["issued_at"] > end - RECENT) & (p["issued_at"] <= end)]
    return {"window_utc": [end - RECENT, end], **(_summary(g) if len(g) else {"n": 0})}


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
