"""GraphWaveNetLite: a Graph WaveNet-style speed forecaster with an 80% range.

Graph WaveNet (Wu et al., IJCAI 2019) alternates two kinds of layer:

* a *time* layer, a gated dilated causal convolution that reads the last hour of
  each road segment (dilations 1, 2, 1, 2, ... so 8 layers see 13 steps);
* a *graph* layer, a diffusion convolution that mixes each segment with the
  segments that lead into it and out of it, up to two hops, over the road graph
  plus an *adaptive* graph learned from node embeddings, softmax(relu(E1·E2ᵀ)).
  The adaptive graph finds links the map doesn't show, such as two ramps whose
  traffic moves together.

Ripple's changes to the original:

* Inputs carry an observed mask, so the model knows when a value is missing
  rather than reading a 0 as "stopped", plus the usual speed for that time of week.
* It predicts the *deviation from the usual speed*, not the speed itself, so
  an untrained model already predicts the usual speed.
* The head outputs three quantiles (0.1, 0.5, 0.9). low and high are built as
  mid ∓ softplus(·), so low ≤ mid ≤ high always holds.
"""

from __future__ import annotations

import torch
import torch.nn.functional as fn
from torch import nn

from .harness import QUANTILES


class DiffusionConv(nn.Module):
    """Mixes each node with its neighbors: concat of A^k·x over supports and hops, then a 1×1 conv."""

    def __init__(self, c_in: int, c_out: int, n_supports: int, order: int = 2, dropout: float = 0.3):
        super().__init__()
        self.order = order
        self.mlp = nn.Conv2d(c_in * (1 + n_supports * order), c_out, kernel_size=1)
        self.dropout = dropout

    def forward(self, x: torch.Tensor, supports: list[torch.Tensor]) -> torch.Tensor:
        # x [B, C, N, T]; a[i, j] = weight of i → j (row-normalized), so out[j] = Σ_i x[i]·a[i, j].
        out = [x]
        for a in supports:
            h = x
            for _ in range(self.order):
                h = torch.einsum("bcit,ij->bcjt", h, a)
                out.append(h)
        h = self.mlp(torch.cat(out, dim=1))
        return fn.dropout(h, self.dropout, self.training)


class GraphWaveNetLite(nn.Module):
    def __init__(
        self,
        supports: list[torch.Tensor],
        num_nodes: int,
        in_dim: int = 6,
        horizon: int = 12,
        channels: int = 32,
        blocks: int = 4,
        embed_dim: int = 10,
        *,
        layers_per_block: int = 2,
        skip_channels: int = 256,
        end_channels: int = 512,
        dropout: float = 0.3,
        adaptive: bool = True,
        mean: float = 0.0,
        std: float = 1.0,
    ):
        """`mean`/`std` are the training speed normalizer, used to turn outputs into mph.

        Pass them (e.g. ``mean=norm.mean, std=norm.std``); the defaults suit already-mph data.
        """
        super().__init__()
        self.horizon = horizon
        self.num_nodes = num_nodes
        self.register_buffer("mean", torch.tensor(float(mean)))
        self.register_buffer("std", torch.tensor(float(std)))
        for k, a in enumerate(supports):
            self.register_buffer(f"support_{k}", torch.as_tensor(a, dtype=torch.float32))
        self.n_fixed = len(supports)
        self.adaptive = adaptive
        if adaptive:
            self.e1 = nn.Parameter(torch.randn(num_nodes, embed_dim) * 0.1)
            self.e2 = nn.Parameter(torch.randn(num_nodes, embed_dim) * 0.1)
        n_supports = self.n_fixed + int(adaptive)

        self.start = nn.Conv2d(in_dim, channels, kernel_size=1)
        self.filters, self.gates, self.skips, self.graphs, self.norms = (nn.ModuleList() for _ in range(5))
        self.dilations: list[int] = []
        for _ in range(blocks):
            d = 1
            for _ in range(layers_per_block):
                self.dilations.append(d)
                self.filters.append(nn.Conv2d(channels, channels, (1, 2), dilation=(1, d)))
                self.gates.append(nn.Conv2d(channels, channels, (1, 2), dilation=(1, d)))
                self.skips.append(nn.Conv2d(channels, skip_channels, kernel_size=1))
                if n_supports:
                    self.graphs.append(DiffusionConv(channels, channels, n_supports, dropout=dropout))
                else:
                    self.graphs.append(nn.Conv2d(channels, channels, kernel_size=1))
                self.norms.append(nn.BatchNorm2d(channels))
                d *= 2
        self.receptive_field = 1 + sum(self.dilations)
        self.end1 = nn.Conv2d(skip_channels, end_channels, kernel_size=1)
        self.end2 = nn.Conv2d(end_channels, horizon * len(QUANTILES), kernel_size=1)
        # Start the deviation at zero so an untrained model predicts the usual speed.
        nn.init.zeros_(self.end2.weight)
        nn.init.zeros_(self.end2.bias)

    def supports(self) -> list[torch.Tensor]:
        s = [getattr(self, f"support_{k}") for k in range(self.n_fixed)]
        if self.adaptive:
            s.append(self.adaptive_adjacency())
        return s

    def adaptive_adjacency(self) -> torch.Tensor:
        return torch.softmax(torch.relu(self.e1 @ self.e2.T), dim=1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        b, t, n, _ = x.shape
        usual_now = x[:, -1, :, 2] * self.std + self.mean  # [B, N] mph
        h = x.permute(0, 3, 2, 1)  # [B, F, N, T]
        if t < self.receptive_field:
            h = fn.pad(h, (self.receptive_field - t, 0))
        h = self.start(h)
        supports = self.supports()
        skip = 0
        for i in range(len(self.dilations)):
            res = h
            g = torch.tanh(self.filters[i](h)) * torch.sigmoid(self.gates[i](h))
            s = self.skips[i](g)
            skip = s + (skip[..., -s.shape[-1] :] if torch.is_tensor(skip) else 0)
            graph = self.graphs[i]
            g = graph(g, supports) if isinstance(graph, DiffusionConv) else graph(g)
            h = self.norms[i](g + res[..., -g.shape[-1] :])
        out = self.end2(torch.relu(self.end1(torch.relu(skip))))  # [B, H*3, N, 1]
        out = out[..., -1].view(b, self.horizon, len(QUANTILES), n).permute(0, 1, 3, 2)  # [B, H, N, 3]
        mid = usual_now.unsqueeze(1) + out[..., 1] * self.std
        low = mid - fn.softplus(out[..., 0]) * self.std
        high = mid + fn.softplus(out[..., 2]) * self.std
        return torch.stack([low, mid, high], dim=-1)


def transition_supports(adj, self_loops: bool = True) -> list[torch.Tensor]:
    """Forward and backward row-normalized transition matrices, as the contract asks."""
    a = torch.as_tensor(adj, dtype=torch.float32).clone()
    if self_loops:
        a = a + torch.eye(a.shape[0])
    a = (a > 0).float() * a  # keep weights, drop negatives
    fwd = a / a.sum(1, keepdim=True).clamp(min=1e-8)
    bwd = a.T / a.T.sum(1, keepdim=True).clamp(min=1e-8)
    return [fwd, bwd]
