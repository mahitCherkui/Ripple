"""The local data lake: Parquet files partitioned by service date, queried with DuckDB.

    data/lake/<table>/date=YYYY-MM-DD/<name>.parquet

Months of history fit on a laptop this way, and the same files load into PostGIS later.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

DEFAULT_ROOT = Path("data/lake")

TABLES = (
    "pings",
    "official_predictions",
    "incident_versions",
    "weather",
    "road_conditions",
    "matched_pings",
    "segment_speeds",
    "actual_arrivals",
    "arrivals",
)


def write_partitioned(
    df: pd.DataFrame, table: str, root: Path = DEFAULT_ROOT, name: str = "part", date_col="date"
) -> list[Path]:
    """Write one file per date partition, replacing any file with the same name."""
    paths = []
    if df.empty:
        return paths
    for date, part in df.groupby(date_col, sort=True):
        out = root / table / f"date={date}" / f"{name}.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        part.drop(columns=[date_col]).to_parquet(tmp, index=False)
        tmp.replace(out)
        paths.append(out)
    return paths


def read(table: str, root: Path = DEFAULT_ROOT) -> pd.DataFrame:
    files = sorted((root / table).glob("date=*/*.parquet"))
    if not files:
        return pd.DataFrame()
    frames = []
    for f in files:
        part = pd.read_parquet(f)
        part["date"] = f.parent.name.removeprefix("date=")
        frames.append(part)
    return pd.concat(frames, ignore_index=True)


def connect(root: Path = DEFAULT_ROOT) -> duckdb.DuckDBPyConnection:
    """A DuckDB connection with one view per table that exists under root."""
    con = duckdb.connect()
    for table in TABLES:
        if any((root / table).glob("date=*/*.parquet")):
            glob = (root / table / "date=*" / "*.parquet").as_posix()
            con.execute(
                f"CREATE VIEW {table} AS SELECT * FROM read_parquet('{glob}', hive_partitioning=true)"
            )
    return con
