"""METR-LA: download, convert to arrays, normalize, and batch.

Source: the DCRNN windows of METR-LA (Li et al., ICLR 2018) mirrored on Hugging
Face as Parquet (witgaw/METR-LA). The split is the standard one used by DCRNN and
Graph WaveNet: the earliest 70% of time for training, the next 10% for validation
and the last 20% for testing, so no future information reaches training.

Each sample is 12 five-minute steps in (one hour) and 12 steps out. Speeds are in
mph, and 0 means the sensor reported nothing; those are left in the input as is (as
the published models do) and excluded from every loss and metric.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import torch

HERE = Path(__file__).resolve().parent.parent
DATA = HERE / "data"
RAW = DATA / "raw"
PROCESSED = DATA / "processed"
MIRROR = "https://huggingface.co/datasets/witgaw/METR-LA/resolve/main"
FILES = ["train.parquet", "val.parquet", "test.parquet", "sensor_graph/adj_mx.npy", "sensor_graph/adj_mx_mapping.json"]
SPLITS = ("train", "val", "test")
T = 12  # steps in and out


def download(force: bool = False) -> None:
    """Fetches the mirror's files into data/raw (about 220 MB)."""
    for name in FILES:
        dest = RAW / name
        if dest.exists() and not force:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"downloading {name}")
        urllib.request.urlretrieve(f"{MIRROR}/{name}", dest)


def _convert(split: str) -> dict[str, np.ndarray]:
    """Long table (one row per window and sensor) → dense arrays."""
    import pandas as pd

    df = pd.read_parquet(RAW / f"{split}.parquet")
    df = df.sort_values(["t0_timestamp", "node_id"], kind="stable")
    times = df["t0_timestamp"].unique()
    nodes = np.sort(df["node_id"].unique())
    s, n = len(times), len(nodes)
    if len(df) != s * n:
        raise ValueError(f"{split}: {len(df)} rows is not {s} windows × {n} sensors")

    def block(prefix: str, steps: range, d: int) -> np.ndarray:
        cols = [f"{prefix}_t{'+' if k >= 0 else ''}{k}_d{d}" for k in steps]
        return df[cols].to_numpy(np.float32).reshape(s, n, len(cols)).transpose(0, 2, 1)  # [S, T, N]

    x_speed = block("x", range(-11, 1), 0)
    x_tod = block("x", range(-11, 1), 1)
    y_speed = block("y", range(1, 13), 0)
    t0 = pd.to_datetime(pd.Series(times))
    return {
        "x": np.stack([x_speed, x_tod], axis=-1),  # [S, 12, N, 2]: mph, time of day (0-1)
        "y": y_speed,  # [S, 12, N] mph, 0 = missing
        # Unix seconds of the last input step. Convert through datetime64[s]: pandas may store
        # datetimes in ns or µs, so dividing the raw integer by a fixed power of ten is wrong.
        "t0": t0.to_numpy().astype("datetime64[s]").astype(np.int64),
    }


def prepare(force: bool = False) -> None:
    """Converts each split once and caches it as .npz (about 1 GB)."""
    PROCESSED.mkdir(parents=True, exist_ok=True)
    for split in SPLITS:
        out = PROCESSED / f"{split}.npz"
        if out.exists() and not force:
            continue
        print(f"converting {split}")
        np.savez(out, **_convert(split))


@dataclass
class Split:
    x: np.ndarray  # [S, 12, N, 2]
    y: np.ndarray  # [S, 12, N]
    t0: np.ndarray  # [S] unix seconds

    def __len__(self) -> int:
        return len(self.y)


def load(split: str) -> Split:
    path = PROCESSED / f"{split}.npz"
    if not path.exists():
        download()
        prepare()
    z = np.load(path)
    return Split(z["x"], z["y"], z["t0"])


def load_adjacency() -> np.ndarray:
    """The 207 × 207 road-distance graph DCRNN built (Gaussian kernel, thresholded)."""
    a = np.load(RAW / "sensor_graph" / "adj_mx.npy").astype(np.float32)
    return a


def sensor_ids() -> list[str]:
    return json.loads((RAW / "sensor_graph" / "adj_mx_mapping.json").read_text())["sensor_ids"]


@dataclass
class Scaler:
    """Standardizes speed using training data only, ignoring missing (0) readings."""

    mean: float
    std: float

    @classmethod
    def fit(cls, speeds: np.ndarray) -> Scaler:
        v = speeds[speeds > 0]
        return cls(float(v.mean()), float(v.std()))

    def transform(self, x: torch.Tensor) -> torch.Tensor:
        return (x - self.mean) / self.std

    def inverse(self, x: torch.Tensor) -> torch.Tensor:
        return x * self.std + self.mean


def batches(split: Split, size: int, shuffle: bool, rng: np.random.Generator | None = None):
    """Yields (x, y) numpy batches. Shuffling only within the training split."""
    idx = np.arange(len(split))
    if shuffle:
        (rng or np.random.default_rng()).shuffle(idx)
    for i in range(0, len(idx), size):
        j = idx[i : i + size]
        yield split.x[j], split.y[j]
