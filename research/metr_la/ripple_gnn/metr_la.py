"""METR-LA windows in the forecasting contract's format, plus the benchmark metrics."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
import torch

from . import data
from .harness import STEPS, Normalizer, build_features, time_features

SLOTS = 7 * 288  # five-minute slots in a week
STEP_S = 300


def step_times(t0: np.ndarray) -> np.ndarray:
    """[S] last-input times → [S, 24] times of the 12 input and 12 target steps (unix s, local wall time)."""
    return t0[:, None] + np.arange(-11, 13)[None, :] * STEP_S


def week_slot(ts: np.ndarray) -> np.ndarray:
    # Unix epoch day 0 was a Thursday; shift so Monday = 0, like pandas.
    return (((ts // 86400 + 3) % 7) * 288 + (ts % 86400) // STEP_S).astype(np.int64)


@dataclass
class UsualSpeed:
    """Average real speed per sensor and five-minute slot of the week, from training data only."""

    table: np.ndarray  # [SLOTS, N]

    @classmethod
    def fit(cls, train: data.Split) -> UsualSpeed:
        v = train.x[:, -1, :, 0]  # each training time point exactly once
        slot = week_slot(train.t0)
        n = v.shape[1]
        total = np.zeros((SLOTS, n))
        count = np.zeros((SLOTS, n))
        real = v > 0
        np.add.at(total, slot, np.where(real, v, 0))
        np.add.at(count, slot, real)
        sensor_mean = total.sum(0) / np.maximum(count.sum(0), 1)
        table = np.where(count > 0, total / np.maximum(count, 1), sensor_mean[None, :])
        return cls(table.astype(np.float32))

    def at(self, ts: np.ndarray) -> np.ndarray:
        """[..., T] times → [..., T, N] usual speed."""
        return self.table[week_slot(ts)]


class Windows:
    """Batches of (x [B,12,N,6], y [B,12,N] mph with NaN = missing) for one split."""

    def __init__(self, split: data.Split, norm: Normalizer, usual: UsualSpeed):
        self.split = split
        self.norm = norm
        times = step_times(split.t0)
        self.in_times, self.out_times = times[:, :12], times[:, 12:]
        self.usual_in = usual.at(self.in_times)  # [S, 12, N]
        self.usual_out = usual.at(self.out_times)
        stamps = pd.to_datetime(self.in_times.ravel(), unit="s")
        self.tfeat = time_features(pd.DatetimeIndex(stamps)).reshape(len(split), 12, 3)

    def __len__(self) -> int:
        return len(self.split)

    def batch(self, idx: np.ndarray, hide: np.ndarray | None = None) -> tuple[torch.Tensor, torch.Tensor]:
        speed = self.split.x[idx, :, :, 0].copy()
        speed[speed <= 0] = np.nan
        if hide is not None:  # [B, N] bool: pretend these sensors sent nothing for the whole hour
            speed[np.broadcast_to(hide[:, None, :], speed.shape)] = np.nan
        x = build_features(speed, self.usual_in[idx], self.tfeat[idx], self.norm)
        y = self.split.y[idx].copy()
        y[y <= 0] = np.nan
        return torch.from_numpy(x), torch.from_numpy(y)

    def loader(self, size: int, shuffle: bool = False, rng: np.random.Generator | None = None, hide_p: float = 0.0):
        idx = np.arange(len(self))
        if shuffle:
            (rng or np.random.default_rng()).shuffle(idx)
        n = self.split.y.shape[2]
        for i in range(0, len(idx), size):
            j = idx[i : i + size]
            hide = None
            if hide_p > 0:
                hide = (rng or np.random.default_rng()).random((len(j), n)) < hide_p
            yield self.batch(j, hide)


def metrics(pred: torch.Tensor, y: torch.Tensor) -> dict[str, dict[str, float]]:
    """MAE, RMSE and MAPE of the middle output at 15/30/60 min, over real targets (the benchmark's way)."""
    out = {}
    for name, i in STEPS.items():
        p, t = pred[:, i, :, 1], y[:, i]
        m = ~torch.isnan(t)
        e = p[m] - t[m]
        out[name] = {
            "mae": float(e.abs().mean()),
            "rmse": float(torch.sqrt((e**2).mean())),
            "mape": float((e.abs() / t[m]).mean() * 100),
        }
    return out


def interval_stats(pred: torch.Tensor, y: torch.Tensor) -> dict[str, dict[str, float]]:
    """How often the real speed fell inside (low, high), and how wide the range was, per horizon."""
    out = {}
    for name, i in STEPS.items():
        lo, hi, t = pred[:, i, :, 0], pred[:, i, :, 2], y[:, i]
        m = ~torch.isnan(t)
        inside = (t[m] >= lo[m]) & (t[m] <= hi[m])
        out[name] = {"coverage": float(inside.float().mean()), "width_mph": float((hi[m] - lo[m]).mean())}
    return out
