"""Remove one input at a time from the arrival model and re-score (plan, Stage 3).

    python -m evaluation.ablation --lake data/lake --raw data/raw
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from evaluation.metrics import summarize
from evaluation.score_arrivals import replay
from pipeline import lake
from pipeline.gtfs import Schedule

VARIANTS = {
    "full (recent speeds + dwell)": {},
    "no recent speeds (timetable only)": {"use_recent": False},
    "no dwell": {"use_dwell": False},
    "plus trip pace": {"use_pace": True},
    "timetable x trip pace": {"use_recent": False, "use_pace": True},
}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lake", type=Path, default=lake.DEFAULT_ROOT)
    ap.add_argument("--raw", type=Path, default=Path("data/raw"))
    ap.add_argument("--warmup-min", type=float, default=20)
    ap.add_argument("--out", type=Path, default=Path("docs/results/arrival_ablation.json"))
    args = ap.parse_args(argv)
    tables = dict(
        schedule=Schedule.load(args.raw, args.lake / "gtfs"),
        segments=pd.read_parquet(args.lake / "segments.parquet"),
        matched=lake.read("matched_pings", args.lake),
        speeds=lake.read("segment_speeds", args.lake),
        actual=lake.read("actual_arrivals", args.lake),
        official=lake.read("official_predictions", args.lake),
    )
    out = {}
    for name, kw in VARIANTS.items():
        r = replay(**tables, warmup_min=args.warmup_min, **kw)
        out[name] = {
            "ripple": summarize(r["ripple_err_s"]),
            "capmetro": summarize(r["capmetro_err_s"]),
            "by_horizon_mae_s": {
                int(b): summarize(g["ripple_err_s"])["mae_s"] for b, g in r.groupby("bucket")
            },
        }
        print(f"{name:36s} ripple MAE {out[name]['ripple']['mae_s']:>6}  capmetro {out[name]['capmetro']['mae_s']}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
