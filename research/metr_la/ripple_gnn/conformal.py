"""Conformalized quantile regression (Romano et al., 2019), one correction per horizon step.

The model's 0.1/0.9 quantiles are only approximately right. On held-out validation
data, measure how far outside the range each real value fell (negative = inside), take
the ⌈(n+1)·0.8⌉/n quantile of that, and widen (or narrow) every range by it. If the
validation and test periods behave alike, test coverage is then close to 80%.
"""

from __future__ import annotations

import math

import torch


def fit(pred: torch.Tensor, y: torch.Tensor, level: float = 0.8) -> torch.Tensor:
    """pred [S, H, N, 3], y [S, H, N] (NaN = missing) → correction per step [H] in mph."""
    out = []
    for h in range(pred.shape[1]):
        lo, hi, t = pred[:, h, :, 0], pred[:, h, :, 2], y[:, h]
        m = ~torch.isnan(t)
        score = torch.maximum(lo[m] - t[m], t[m] - hi[m])
        n = score.numel()
        q = min(1.0, math.ceil((n + 1) * level) / n)
        out.append(
            torch.quantile(
                score.float()[torch.randperm(n, generator=torch.Generator().manual_seed(0))[: min(n, 2_000_000)]], q
            )
        )
    return torch.stack(out)


def apply(pred: torch.Tensor, correction: torch.Tensor) -> torch.Tensor:
    c = correction.view(1, -1, 1).to(pred)
    lo = torch.minimum(pred[..., 0] - c, pred[..., 1])
    hi = torch.maximum(pred[..., 2] + c, pred[..., 1])
    return torch.stack([lo, pred[..., 1], hi], dim=-1)
