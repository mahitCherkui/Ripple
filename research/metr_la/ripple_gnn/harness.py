"""The forecasting contract shared with Ripple's models/forecast_gnn.py.

These pieces are written to that module's spec so this package runs on its own.
After the branches merge, import them from models.forecast_gnn and delete this file.

Contract:
  input  x  float32 [B, T_in=12, N, F=6], channels in order:
            0 speed, normalized with the training mean/std, 0 where missing
            1 observed mask (1 = real reading, 0 = missing)
            2 usual speed for that time of week, normalized the same way
            3 sin(2π·tod)   4 cos(2π·tod)   (tod = minutes since local midnight / 1440)
            5 weekend flag
  output    float32 [B, H=12, N, 3] in raw mph: (low, mid, high) = quantiles (0.1, 0.5, 0.9)
  targets y float32 [B, H, N] in raw mph, NaN = missing
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
import torch
from torch import nn
from torch.utils.data import Dataset

QUANTILES = (0.1, 0.5, 0.9)
T_IN = 12
F = 6
STEPS = {"15min": 2, "30min": 5, "60min": 11}  # 0-based index of 3, 6 and 12 steps ahead


@dataclass
class Normalizer:
    """Mean and standard deviation of real (finite, positive) speeds in the training data."""

    mean: float
    std: float

    @classmethod
    def fit(cls, speeds: np.ndarray) -> Normalizer:
        v = np.asarray(speeds, dtype=np.float64)
        v = v[np.isfinite(v) & (v > 0)]
        return cls(float(v.mean()), float(v.std()) or 1.0)

    def norm(self, x):
        return (x - self.mean) / self.std

    def denorm(self, x):
        return x * self.std + self.mean


def time_features(times: pd.DatetimeIndex) -> np.ndarray:
    """[T, 3]: sin and cos of time of day, and a weekend flag, from local times."""
    tod = (times.hour * 60 + times.minute).to_numpy() / 1440.0
    weekend = (times.day_of_week >= 5).astype(np.float32)
    return np.stack([np.sin(2 * math.pi * tod), np.cos(2 * math.pi * tod), weekend], axis=-1).astype(np.float32)


def build_features(speed: np.ndarray, usual: np.ndarray, tfeat: np.ndarray, norm: Normalizer) -> np.ndarray:
    """speed/usual [..., T, N] in mph (NaN = missing), tfeat [..., T, 3] → [..., T, N, 6]."""
    observed = np.isfinite(speed) & (speed > 0)
    s = np.where(observed, norm.norm(np.nan_to_num(speed)), 0.0)
    u = norm.norm(usual)
    t = np.broadcast_to(tfeat[..., None, :], s.shape + (3,))
    return np.concatenate([s[..., None], observed[..., None], u[..., None], t], axis=-1).astype(np.float32)


class SpeedTensorDataset(Dataset):
    """Sliding windows over a time-indexed frame: 12 steps in, `horizon` steps out.

    df: rows = 5-minute times, columns = segments, values = mph (NaN = missing).
    usual: same shape as df, the usual speed for each row's time of week.
    """

    def __init__(self, df: pd.DataFrame, usual: np.ndarray, norm: Normalizer, horizon: int = 12, tz: str | None = None):
        idx = df.index
        if tz and idx.tz is not None:
            idx = idx.tz_convert(tz)
        speed = np.array(df.to_numpy(np.float32), copy=True)
        self.x = build_features(speed, np.asarray(usual, np.float32), time_features(idx), norm)
        self.y = speed
        self.horizon = horizon
        self.n = max(0, len(df) - T_IN - horizon + 1)

    def __len__(self) -> int:
        return self.n

    def __getitem__(self, i: int):
        x = torch.from_numpy(self.x[i : i + T_IN])
        y = torch.from_numpy(self.y[i + T_IN : i + T_IN + self.horizon])
        return x, y


def masked_mae(pred: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
    """Mean |pred − y| over real targets only (NaN = missing)."""
    pred = torch.as_tensor(pred, dtype=torch.float32)
    y = torch.as_tensor(y, dtype=torch.float32, device=pred.device)
    m = ~torch.isnan(y)
    if not m.any():
        return torch.tensor(float("nan"), device=pred.device)
    return (pred[m] - y[m]).abs().mean()


def masked_pinball(pred_q: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
    """Sum over q ∈ (0.1, 0.5, 0.9) of the mean pinball loss on real targets."""
    m = ~torch.isnan(y)
    yy = y[m]
    total = pred_q.new_zeros(())
    for k, q in enumerate(QUANTILES):
        e = yy - pred_q[..., k][m]
        total = total + torch.maximum(q * e, (q - 1) * e).mean()
    return total


class LastValueNet(nn.Module):
    """Persistence: the last real reading, or the usual speed if there's none in the hour."""

    def __init__(self, norm: Normalizer, horizon: int = 12):
        super().__init__()
        self.norm = norm
        self.horizon = horizon

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        speed, mask, usual = x[..., 0], x[..., 1] > 0.5, x[..., 2]
        # Index of the most recent real reading per (batch, node); -1 if none.
        t = torch.arange(x.shape[1], device=x.device).view(1, -1, 1).expand_as(speed)
        last = torch.where(mask, t, torch.full_like(t, -1)).amax(dim=1)
        has = last >= 0
        picked = torch.gather(speed, 1, last.clamp(min=0).unsqueeze(1)).squeeze(1)
        value = torch.where(has, picked, usual[:, -1])
        mph = self.norm.denorm(value)
        return mph.unsqueeze(1).unsqueeze(-1).expand(-1, self.horizon, -1, 3).contiguous()


@torch.no_grad()
def predict(model: nn.Module, loader, device: str = "cpu") -> tuple[torch.Tensor, torch.Tensor]:
    model.eval()
    outs, ys = [], []
    for x, y in loader:
        outs.append(model(x.to(device)).float().cpu())
        ys.append(y)
    return torch.cat(outs), torch.cat(ys)


def evaluate(model: nn.Module, loader, device: str = "cpu") -> dict[str, float]:
    """Masked MAE of the middle output at 15, 30 and 60 minutes ahead."""
    pred, y = predict(model, loader, device)
    return {f"mae_{k}": float(masked_mae(pred[:, i, :, 1], y[:, i])) for k, i in STEPS.items()}


def train(
    model: nn.Module, train_loader, val_loader, epochs: int = 30, lr: float = 1e-3, device: str = "cpu"
) -> nn.Module:
    """Minimal loop with the contract's loss. The full METR-LA run uses ripple_gnn.train."""
    model.to(device)
    opt = torch.optim.Adam(model.parameters(), lr=lr, weight_decay=1e-4)
    for _ in range(epochs):
        model.train()
        for x, y in train_loader:
            x, y = x.to(device), y.to(device)
            opt.zero_grad()
            loss = masked_pinball(model(x), y)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            opt.step()
    return model
