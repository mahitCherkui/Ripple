"""Download Austin's full traffic-incident history (~500k reports since Sept 2017).

The portal's one-click CSV export is deprecated, so this pages through the SODA API and
writes a single Parquet file. Re-running only fetches what is newer than the file you have.

    python scripts/download_crash_history.py            # -> data/external/crash_history.parquet

Important caveat (see docs/design.md): this table holds each report's *latest* version.
It is fine for the crash-duration model, whose label is "when did the report leave the
feed", but live features must come from the recorder's snapshots, never from this table.
"""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

import pandas as pd
import requests

URL = "https://data.austintexas.gov/resource/dx9v-zd7x.csv"
COLUMNS = [
    "traffic_report_id",
    "published_date",
    "issue_reported",
    "latitude",
    "longitude",
    "address",
    "traffic_report_status",
    "traffic_report_status_date_time",
    "agency",
]
PAGE = 50_000


def fetch_page(session: requests.Session, offset: int, since: str | None) -> pd.DataFrame:
    params = {
        "$select": ",".join(COLUMNS),
        "$order": "published_date, traffic_report_id",
        "$limit": PAGE,
        "$offset": offset,
    }
    if since:
        params["$where"] = f"published_date > '{since}'"
    resp = session.get(URL, params=params, timeout=120)
    resp.raise_for_status()
    return pd.read_csv(io.StringIO(resp.text), dtype=str)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("data/external/crash_history.parquet"))
    args = ap.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)

    old = pd.read_parquet(args.out) if args.out.exists() else None
    since = None
    if old is not None and len(old):
        since = old["published_date"].max().strftime("%Y-%m-%dT%H:%M:%S")
        print(f"have {len(old):,} rows; fetching reports after {since}")

    session = requests.Session()
    frames, offset = [], 0
    while True:
        page = fetch_page(session, offset, since)
        frames.append(page)
        offset += len(page)
        print(f"  {offset:,} rows", flush=True)
        if len(page) < PAGE:
            break

    new = pd.concat(frames, ignore_index=True)
    for col in ("published_date", "traffic_report_status_date_time"):
        new[col] = pd.to_datetime(new[col], utc=True, errors="coerce")
    for col in ("latitude", "longitude"):
        new[col] = pd.to_numeric(new[col], errors="coerce")

    df = new if old is None else pd.concat([old, new], ignore_index=True)
    df = df.drop_duplicates("traffic_report_id", keep="last").reset_index(drop=True)
    df.to_parquet(args.out, index=False)
    print(f"wrote {len(df):,} reports to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
