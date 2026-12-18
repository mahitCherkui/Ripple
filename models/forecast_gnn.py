"""Speed forecast with a graph neural network, 15 / 30 / 60 minutes ahead.

What is here (working):
  * SpeedTensorDataset: segment_speeds -> sliding windows (X, mask, Y, Y_mask) with
    time-of-day features, the "is this value real?" mask, and the usual speed.
  * adjacency_from_segments: the graph (segment -> the segments it leads into).
  * masked_mae / masked_pinball: losses that score ONLY real speeds, never filled ones.
  * train / evaluate loops with a strict date split, early stopping, and per-horizon MAE.
  * LastValueNet: a no-learning reference model so the whole loop runs end to end.

The model itself: GraphWaveNetLite. It is built and benchmarked on METR-LA on the branch
coordigent/local/e4eb72bc (research/metr_la/, models/gwnet_layers.py); once merged this stub
imports it. The docstring below is the design and the contract it follows.

Run on METR-LA first (data/external/metr-la.h5, adj_mx.pkl from the DCRNN repo):
    python -m models.forecast_gnn --dataset metr-la
Targets (plan): MAE <= 2.91 / 3.31 / 3.78 mph at 15 / 30 / 60 min (DCRNN + 5%).
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset

log = logging.getLogger("ripple.gnn")
STEP_MIN = 5
HORIZON_STEPS = {15: 3, 30: 6, 60: 12}  # 5-minute steps ahead
QUANTILES = (0.1, 0.5, 0.9)  # low, middle, high


# ---------------------------------------------------------------------------- data


def pivot_speeds(speeds: pd.DataFrame, segment_ids: list[str], freq="5min") -> pd.DataFrame:
    """Time x segment matrix of speeds, NaN where no bus measured that block."""
    wide = speeds.pivot_table(index="block", columns="segment_id", values="speed_mph")
    full = pd.date_range(wide.index.min(), wide.index.max(), freq=freq, tz="UTC")
    return wide.reindex(index=full, columns=segment_ids)


def adjacency_from_segments(segments: pd.DataFrame) -> tuple[list[str], np.ndarray]:
    """Directed adjacency: A[i, j] = 1 if segment i leads into segment j."""
    ids = segments["segment_id"].tolist()
    pos = {s: i for i, s in enumerate(ids)}
    A = np.eye(len(ids), dtype=np.float32)
    for s, nxt in zip(segments["segment_id"], segments["next_segment"], strict=True):
        if isinstance(nxt, str) and nxt in pos:
            A[pos[s], pos[nxt]] = 1.0
    return ids, A


@dataclass
class Normalizer:
    mean: float
    std: float

    @classmethod
    def fit(cls, values: np.ndarray) -> Normalizer:
        v = values[~np.isnan(values)]
        return cls(float(v.mean()), float(v.std() + 1e-6))

    def __call__(self, x):
        return (x - self.mean) / self.std

    def inverse(self, x):
        return x * self.std + self.mean


class SpeedTensorDataset(Dataset):
    """Windows of `history` steps in, `max(HORIZON_STEPS)` steps out.

    X  [history, N, F]  features: speed (normalized, 0 where missing), observed mask,
                        usual speed, sin/cos time of day, weekend flag
    Y  [H, N]           future speeds (raw mph, NaN where missing)
    Only windows whose *target* times fall in the split are used, and the scaler and usual
    speed are fit on the training split alone.
    """

    def __init__(self, wide: pd.DataFrame, usual: np.ndarray, norm: Normalizer, history: int = 12):
        self.history = history
        self.horizon = max(HORIZON_STEPS.values())
        v = wide.to_numpy(dtype=np.float32)
        mask = ~np.isnan(v)
        local = wide.index.tz_convert("America/Chicago")
        tod = (local.hour * 60 + local.minute).to_numpy() / 1440.0
        T, N = v.shape
        feats = np.zeros((T, N, 6), dtype=np.float32)
        feats[..., 0] = np.where(mask, norm(np.nan_to_num(v)), 0.0)
        feats[..., 1] = mask
        feats[..., 2] = norm(usual)
        feats[..., 3] = np.sin(2 * np.pi * tod)[:, None]
        feats[..., 4] = np.cos(2 * np.pi * tod)[:, None]
        feats[..., 5] = np.asarray(local.day_of_week >= 5)[:, None]
        self.X = torch.from_numpy(feats)
        self.Y = torch.from_numpy(v.copy())
        self.n = max(0, T - history - self.horizon + 1)

    def __len__(self):
        return self.n

    def __getitem__(self, i):
        x = self.X[i : i + self.history]
        y = self.Y[i + self.history : i + self.history + self.horizon]
        return x, y


# --------------------------------------------------------------------------- losses


def masked_mae(pred: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
    """MAE over real observations only. Filled-in values are never scored."""
    m = ~torch.isnan(y)
    if m.sum() == 0:
        return pred.sum() * 0.0
    return (pred[m] - y[m]).abs().mean()


def masked_pinball(pred_q: torch.Tensor, y: torch.Tensor, qs=QUANTILES) -> torch.Tensor:
    """Quantile loss for low / middle / high outputs. pred_q: [..., len(qs)]."""
    m = ~torch.isnan(y)
    if m.sum() == 0:
        return pred_q.sum() * 0.0
    losses = []
    for k, q in enumerate(qs):
        e = y[m] - pred_q[..., k][m]
        losses.append(torch.maximum(q * e, (q - 1) * e).mean())
    return torch.stack(losses).sum()


# --------------------------------------------------------------------------- models


class LastValueNet(nn.Module):
    """Reference model: repeat the last real speed (else the usual speed). No learning.

    Output [B, H, N, 3] like the real model, with low = middle = high.
    """

    def __init__(self, norm: Normalizer, horizon: int):
        super().__init__()
        self.norm = norm
        self.horizon = horizon
        self.dummy = nn.Parameter(torch.zeros(1), requires_grad=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        speed, mask, usual = x[..., 0], x[..., 1], x[..., 2]
        idx = torch.arange(x.shape[1], device=x.device).view(1, -1, 1)
        last_idx = torch.where(mask.bool(), idx, -1).amax(dim=1)  # [B, N]
        has = last_idx >= 0
        gathered = speed.gather(1, last_idx.clamp(min=0).unsqueeze(1)).squeeze(1)
        last = torch.where(has, gathered, usual[:, -1])
        out = self.norm.inverse(last).unsqueeze(1).expand(-1, self.horizon, -1)
        return out.unsqueeze(-1).expand(-1, -1, -1, len(QUANTILES))


class GraphWaveNetLite(nn.Module):
    """A small Graph WaveNet (Wu et al., IJCAI 2019). Implementation lives on the GNN branch.

    Input  x: [B, T_in, N, F]   (F = 6 features, see SpeedTensorDataset)
    Output    [B, H, N, 3]      low / middle / high speed in mph for each future step

    Suggested design (about 150 lines):
      1. Start: 1x1 conv F -> C channels (C = 32). Work in [B, C, N, T] layout.
      2. K blocks of:
           a. gated dilated causal temporal conv:  tanh(conv_f(h)) * sigmoid(conv_g(h)),
              dilation 1, 2, 1, 2, ... so 12 input steps are covered
           b. graph conv mixing information between connected segments:
                h' = sum_k  (A_fwd^k h W_k + A_bwd^k h V_k) + (A_adp h U)
              A_fwd / A_bwd: row-normalized forward / backward adjacency (supports)
              A_adp = softmax(relu(E1 @ E2.T)): an adaptive adjacency learned from node
              embeddings, which finds links the street graph misses
           c. residual + skip connections, batch norm
      3. End: relu -> 1x1 conv -> relu -> 1x1 conv to H*3 outputs; reshape; add the
         usual speed as a base so the network learns the deviation.
      4. Sort the 3 outputs (or predict middle + softplus widths) so low <= mid <= high.

    Questions you should be able to answer:
      * What does the model do on a street with no buses? (mask feature + usual speed +
        neighbours through the graph conv; show it with the hidden-segments test)
      * Why a GNN over gradient boosting per segment? (shared weights across segments,
        spatial propagation of congestion; prove it with the ablation, not by assertion)
      * How do crash features enter? (add a channel: distance-weighted active incidents)
    """

    def __init__(self, supports: list[torch.Tensor], num_nodes: int, in_dim: int = 6,
                 horizon: int = 12, channels: int = 32, blocks: int = 4, embed_dim: int = 10,
                 *, mean: float = 0.0, std: float = 1.0):
        """mean / std: the training Normalizer, so outputs can be returned in raw mph."""
        super().__init__()
        self.supports = supports
        self.horizon = horizon
        raise NotImplementedError("GraphWaveNetLite: build the layers described above")

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        raise NotImplementedError


# ----------------------------------------------------------------------- train / eval


def evaluate(model: nn.Module, loader: DataLoader, device="cpu") -> dict:
    model.eval()
    sums = {h: [0.0, 0] for h in HORIZON_STEPS}
    with torch.no_grad():
        for x, y in loader:
            out = model(x.to(device))[..., 1]  # middle quantile
            y = y.to(device)
            for h, step in HORIZON_STEPS.items():
                p, t = out[:, step - 1], y[:, step - 1]
                m = ~torch.isnan(t)
                sums[h][0] += float((p[m] - t[m]).abs().sum())
                sums[h][1] += int(m.sum())
    return {f"mae_{h}min": round(s / max(n, 1), 3) for h, (s, n) in sums.items()}


def train(model: nn.Module, train_loader, val_loader, epochs=50, lr=1e-3, patience=5,
          device="cpu") -> dict:
    if not any(p.requires_grad for p in model.parameters()):
        return {"epochs": 0, "val": evaluate(model, val_loader, device)}
    opt = torch.optim.Adam(model.parameters(), lr=lr, weight_decay=1e-4)
    best, best_state, bad = np.inf, None, 0
    for epoch in range(epochs):
        model.train()
        t0 = time.time()
        for x, y in train_loader:
            opt.zero_grad()
            loss = masked_pinball(model(x.to(device)), y.to(device))
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            opt.step()
        val = evaluate(model, val_loader, device)
        score = float(np.mean(list(val.values())))
        log.info("epoch %d  val %s  (%.0fs)", epoch, val, time.time() - t0)
        if score < best - 1e-3:
            best, bad = score, 0
            best_state = {k: v.detach().clone() for k, v in model.state_dict().items()}
        else:
            bad += 1
            if bad >= patience:
                break
    if best_state:
        model.load_state_dict(best_state)
    return {"epochs": epoch + 1, "val": evaluate(model, val_loader, device)}


def load_metr_la(path: Path) -> pd.DataFrame:
    """METR-LA speeds (mph). Zeros in the file mean 'missing' and are treated as NaN."""
    df = pd.read_hdf(path)
    df.index = pd.DatetimeIndex(df.index).tz_localize("America/Los_Angeles").tz_convert("UTC")
    df.columns = df.columns.astype(str)
    return df.replace(0.0, np.nan)


def split_by_time(wide: pd.DataFrame, train=0.7, val=0.1):
    """Chronological split (the DCRNN protocol for METR-LA is 70/10/20 by time)."""
    T = len(wide)
    a, b = int(T * train), int(T * (train + val))
    return wide.iloc[:a], wide.iloc[a:b], wide.iloc[b:]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", choices=["metr-la", "austin"], default="metr-la")
    ap.add_argument("--model", choices=["last-value", "gwnet"], default="last-value")
    ap.add_argument("--epochs", type=int, default=50)
    ap.add_argument("--out", type=Path, default=Path("docs/results/forecast.json"))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.dataset == "metr-la":
        wide = load_metr_la(Path("data/external/metr-la.h5"))
    else:
        from pipeline import lake

        segs = pd.read_parquet(lake.DEFAULT_ROOT / "segments.parquet")
        ids, _ = adjacency_from_segments(segs)
        wide = pivot_speeds(lake.read("segment_speeds"), ids)
    tr, va, te = split_by_time(wide)
    norm = Normalizer.fit(tr.to_numpy())
    usual = np.nan_to_num(np.nanmedian(tr.to_numpy(), axis=0), nan=norm.mean)
    usual = np.broadcast_to(usual, wide.shape)

    def loader(part, shuffle):
        ds = SpeedTensorDataset(part, usual[: len(part)], norm)
        return DataLoader(ds, batch_size=64, shuffle=shuffle)

    horizon = max(HORIZON_STEPS.values())
    if args.model == "last-value":
        model = LastValueNet(norm, horizon)
    else:
        if args.dataset == "austin":
            _, A = adjacency_from_segments(segs)
        else:  # METR-LA's sensor graph (adj_mx.pkl) is loaded by research/metr_la on the GNN branch
            A = np.eye(wide.shape[1], dtype=np.float32)
        sup = [torch.from_numpy(A / A.sum(1, keepdims=True)), torch.from_numpy(A.T / A.T.sum(1, keepdims=True))]
        model = GraphWaveNetLite(sup, num_nodes=wide.shape[1], horizon=horizon, mean=norm.mean, std=norm.std)
    fit = train(model, loader(tr, True), loader(va, False), epochs=args.epochs)
    result = {"dataset": args.dataset, "model": args.model, "fit": fit,
              "test": evaluate(model, loader(te, False))}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
