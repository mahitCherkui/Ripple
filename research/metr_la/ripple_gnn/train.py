"""Train GraphWaveNetLite on METR-LA.

    python -m ripple_gnn.train                    # full model, about 30 epochs
    python -m ripple_gnn.train --name no_graph --no-graph
    python -m ripple_gnn.train --epochs 2 --limit 2000   # quick smoke run

Saves the best epoch (lowest validation MAE) to checkpoints/<name>.pt and logs one
JSON line per epoch to results/logs/<name>.jsonl. The test split is never touched here.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import torch

from . import data
from .harness import Normalizer, masked_mae, masked_pinball
from .metr_la import UsualSpeed, Windows
from .model import GraphWaveNetLite, transition_supports

ROOT = Path(__file__).resolve().parent.parent


def pick_device(want: str) -> str:
    if want != "auto":
        return want
    if torch.backends.mps.is_available():
        return "mps"
    return "cuda" if torch.cuda.is_available() else "cpu"


def build(args, norm: Normalizer, num_nodes: int) -> GraphWaveNetLite:
    supports = [] if args.no_graph else transition_supports(data.load_adjacency())
    return GraphWaveNetLite(
        supports,
        num_nodes=num_nodes,
        channels=args.channels,
        blocks=args.blocks,
        adaptive=not (args.no_graph or args.no_adaptive),
        dropout=args.dropout,
        mean=norm.mean,
        std=norm.std,
    )


def setup(args):
    train, val = data.load("train"), data.load("val")
    norm = Normalizer.fit(train.x[:, -1, :, 0])
    usual = UsualSpeed.fit(train)
    if args.limit:
        train = data.Split(train.x[: args.limit], train.y[: args.limit], train.t0[: args.limit])
        val = data.Split(val.x[: args.limit // 5], val.y[: args.limit // 5], val.t0[: args.limit // 5])
    return Windows(train, norm, usual), Windows(val, norm, usual), norm, usual


@torch.no_grad()
def validate(model, windows: Windows, device: str, batch: int) -> dict[str, float]:
    model.eval()
    abs_sum = np.zeros(12)
    count = np.zeros(12)
    for x, y in windows.loader(batch):
        mid = model(x.to(device))[..., 1].float().cpu()
        m = ~torch.isnan(y)
        err = torch.where(m, (mid - torch.nan_to_num(y)).abs(), torch.zeros_like(mid))
        abs_sum += err.sum((0, 2)).double().numpy()
        count += m.sum((0, 2)).double().numpy()
    mae = abs_sum / np.maximum(count, 1)
    return {"mae": float(abs_sum.sum() / count.sum()), "mae_15min": mae[2], "mae_30min": mae[5], "mae_60min": mae[11]}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", default="gwnet")
    p.add_argument("--epochs", type=int, default=30)
    p.add_argument("--batch", type=int, default=64)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--weight-decay", type=float, default=1e-4)
    p.add_argument("--dropout", type=float, default=0.3)
    p.add_argument("--channels", type=int, default=32)
    p.add_argument("--blocks", type=int, default=4)
    p.add_argument(
        "--hide", type=float, default=0.1, help="share of sensors hidden per training window, to learn gap filling"
    )
    p.add_argument("--no-graph", action="store_true", help="ablation: no road graph and no adaptive graph")
    p.add_argument("--no-adaptive", action="store_true", help="ablation: road graph only")
    p.add_argument("--patience", type=int, default=8)
    p.add_argument("--limit", type=int, default=0, help="use only the first N training windows (smoke tests)")
    p.add_argument("--device", default="auto")
    p.add_argument("--seed", type=int, default=0)
    args = p.parse_args(argv)

    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    device = pick_device(args.device)
    tr, va, norm, _ = setup(args)
    model = build(args, norm, tr.split.y.shape[2]).to(device)
    n_params = sum(p.numel() for p in model.parameters())
    opt = torch.optim.Adam(model.parameters(), lr=args.lr, weight_decay=args.weight_decay)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs, eta_min=args.lr * 0.05)

    ckpt = ROOT / "checkpoints" / f"{args.name}.pt"
    log = ROOT / "results" / "logs" / f"{args.name}.jsonl"
    ckpt.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("")
    print(f"{args.name}: {n_params:,} parameters on {device}, {len(tr):,} training windows")

    best, stale = float("inf"), 0
    for epoch in range(1, args.epochs + 1):
        model.train()
        t = time.time()
        losses, maes = [], []
        for x, y in tr.loader(args.batch, shuffle=True, rng=rng, hide_p=args.hide):
            x, y = x.to(device), y.to(device)
            opt.zero_grad(set_to_none=True)
            out = model(x)
            loss = masked_pinball(out, y)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            opt.step()
            losses.append(loss.item())
            maes.append(masked_mae(out[..., 1].detach(), y).item())
        sched.step()
        v = validate(model, va, device, 256)
        row = {
            "epoch": epoch,
            "seconds": round(time.time() - t, 1),
            "lr": opt.param_groups[0]["lr"],
            "train_pinball": float(np.mean(losses)),
            "train_mae": float(np.mean(maes)),
            **{f"val_{k}": round(float(val), 4) for k, val in v.items()},
        }
        with log.open("a") as f:
            f.write(json.dumps(row) + "\n")
        better = v["mae"] < best
        print(
            f"epoch {epoch:3d}  {row['seconds']:5.1f}s  train MAE {row['train_mae']:.3f}  "
            f"val MAE {v['mae']:.3f} (15/30/60 min: {v['mae_15min']:.2f} / {v['mae_30min']:.2f} / {v['mae_60min']:.2f})"
            + ("  *" if better else ""),
            flush=True,
        )
        if better:
            best, stale = v["mae"], 0
            torch.save(
                {
                    "state_dict": model.state_dict(),
                    "args": vars(args),
                    "norm": {"mean": norm.mean, "std": norm.std},
                    "epoch": epoch,
                    "val": v,
                    "params": n_params,
                },
                ckpt,
            )
        else:
            stale += 1
            if stale >= args.patience:
                print(f"stopping: no improvement in {args.patience} epochs")
                break
    print(f"best val MAE {best:.3f} → {ckpt}")


if __name__ == "__main__":
    main()
