"""Score trained models and the two simple baselines on the METR-LA test split.

    python -m ripple_gnn.evaluate                       # every checkpoint in checkpoints/
    python -m ripple_gnn.evaluate --models gwnet

Writes results/metr_la.json and results/metr_la.md. Every number comes from the
test split (the last 20% of time), which training never sees. The 80% range is
calibrated on the validation split, never on test.
"""

from __future__ import annotations

import argparse
import json
import platform
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import torch

from . import conformal, data
from .harness import STEPS, LastValueNet, Normalizer
from .metr_la import UsualSpeed, Windows, interval_stats, metrics
from .model import GraphWaveNetLite, transition_supports

ROOT = Path(__file__).resolve().parent.parent

# Published test MAE / RMSE / MAPE(%) at 15, 30, 60 minutes, same split and masking.
PUBLISHED = {
    "DCRNN (Li et al., 2018)": {"mae": [2.77, 3.15, 3.60], "rmse": [5.38, 6.45, 7.60], "mape": [7.30, 8.80, 10.50]},
    "Graph WaveNet (Wu et al., 2019)": {
        "mae": [2.69, 3.07, 3.53],
        "rmse": [5.15, 6.22, 7.37],
        "mape": [6.90, 8.37, 10.01],
    },
}
# Ripple's project-plan target: within 5% of DCRNN.
TARGET_MAE = {"15min": 2.91, "30min": 3.31, "60min": 3.78}
HIDE_SHARE = 0.2


def load_model(path: Path, device: str) -> tuple[GraphWaveNetLite, dict]:
    ck = torch.load(path, map_location="cpu", weights_only=False)
    a = ck["args"]
    supports = [] if a["no_graph"] else transition_supports(data.load_adjacency())
    model = GraphWaveNetLite(
        supports,
        num_nodes=207,
        channels=a["channels"],
        blocks=a["blocks"],
        adaptive=not (a["no_graph"] or a["no_adaptive"]),
        dropout=a["dropout"],
        mean=ck["norm"]["mean"],
        std=ck["norm"]["std"],
    )
    model.load_state_dict(ck["state_dict"])
    return model.to(device).eval(), ck


@torch.no_grad()
def run(model, windows: Windows, device: str, hide: np.ndarray | None = None, batch: int = 256):
    preds, ys = [], []
    for i in range(0, len(windows), batch):
        idx = np.arange(i, min(i + batch, len(windows)))
        x, y = windows.batch(idx, None if hide is None else hide[idx])
        preds.append(model(x.to(device)).float().cpu())
        ys.append(y)
    return torch.cat(preds), torch.cat(ys)


def historical_average(windows: Windows) -> torch.Tensor:
    """ "Usual for this hour": each sensor's training-period average for that slot of the week."""
    u = torch.from_numpy(windows.usual_out)
    return u.unsqueeze(-1).expand(-1, -1, -1, 3).contiguous()


def hidden_mae(pred: torch.Tensor, y: torch.Tensor, hide: np.ndarray) -> dict[str, float]:
    """MAE on the sensors that were hidden from the input only."""
    h = torch.from_numpy(hide)
    out = {}
    for name, i in STEPS.items():
        t, p = y[:, i], pred[:, i, :, 1]
        m = ~torch.isnan(t) & h
        out[name] = float((p[m] - t[m]).abs().mean())
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="*", help="checkpoint names (default: all in checkpoints/)")
    ap.add_argument("--device", default="mps" if torch.backends.mps.is_available() else "cpu")
    args = ap.parse_args(argv)

    train, val, test = data.load("train"), data.load("val"), data.load("test")
    norm = Normalizer.fit(train.x[:, -1, :, 0])
    usual = UsualSpeed.fit(train)
    w_val, w_test = Windows(val, norm, usual), Windows(test, norm, usual)
    rng = np.random.default_rng(2026)
    hide = rng.random((len(test), test.y.shape[2])) < HIDE_SHARE  # same hidden sensors for every model

    results: dict = {"models": {}, "baselines": {}}
    lv, y_test = run(LastValueNet(norm), w_test, "cpu")
    lv_hidden, _ = run(LastValueNet(norm), w_test, "cpu", hide)
    ha = historical_average(w_test)
    results["baselines"]["Same as now (last value)"] = {
        "test": metrics(lv, y_test),
        "hidden_sensors_mae": hidden_mae(lv_hidden, y_test, hide),
    }
    results["baselines"]["Usual for this time of week"] = {
        "test": metrics(ha, y_test),
        "hidden_sensors_mae": hidden_mae(ha, y_test, hide),
    }

    names = args.models or sorted(p.stem for p in (ROOT / "checkpoints").glob("*.pt"))
    for name in names:
        model, ck = load_model(ROOT / "checkpoints" / f"{name}.pt", args.device)
        pred_val, y_val = run(model, w_val, args.device)
        pred, _ = run(model, w_test, args.device)
        correction = conformal.fit(pred_val, y_val)
        calibrated = conformal.apply(pred, correction)
        pred_hidden, _ = run(model, w_test, args.device, hide)
        results["models"][name] = {
            "params": ck["params"],
            "best_epoch": ck["epoch"],
            "settings": {
                k: ck["args"][k]
                for k in ("epochs", "batch", "lr", "channels", "blocks", "hide", "no_graph", "no_adaptive", "seed")
            },
            "val": {k: float(v) for k, v in ck["val"].items()},
            "test": metrics(pred, y_test),
            "range_80": {
                "raw": interval_stats(pred, y_test),
                "calibrated": interval_stats(calibrated, y_test),
                "correction_mph": {k: float(correction[i]) for k, i in STEPS.items()},
            },
            "hidden_sensors_mae": hidden_mae(pred_hidden, y_test, hide),
        }
        print(f"{name}: {json.dumps(results['models'][name]['test'])}")

    results["published"] = PUBLISHED
    results["target_mae"] = TARGET_MAE
    results["data"] = {
        "dataset": "METR-LA (207 loop detectors, Los Angeles, Mar–Jun 2012), DCRNN windows via huggingface.co/datasets/witgaw/METR-LA",
        "windows": {"train": len(train), "val": len(val), "test": len(test)},
        "masking": "targets equal to 0 (no reading) are excluded from every metric, as in the published results",
        "hidden_sensor_test": f"{int(HIDE_SHARE * 100)}% of sensors hidden from the whole input hour, seed 2026",
    }
    results["generated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    results["machine"] = f"{platform.machine()} {platform.system()}, torch {torch.__version__}, device {args.device}"

    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    (out / "metr_la.json").write_text(json.dumps(results, indent=2) + "\n")
    (out / "metr_la.md").write_text(markdown(results))
    print(f"wrote {out / 'metr_la.json'} and {out / 'metr_la.md'}")


def markdown(r: dict) -> str:
    h = list(STEPS)
    lines = ["# METR-LA results", "", f"Generated {r['generated_at']} on {r['machine']}.", ""]
    lines += [
        "## Test error (mph)",
        "",
        "| Model | MAE 15 / 30 / 60 min | RMSE 15 / 30 / 60 | MAPE 15 / 30 / 60 |",
        "|---|---|---|---|",
    ]

    def row(name, m):
        def f(k, pct=False):
            return " / ".join(f"{m[x][k]:.2f}" + ("%" if pct else "") for x in h)
        return f"| {name} | {f('mae')} | {f('rmse')} | {f('mape', True)} |"

    for name, b in r["baselines"].items():
        lines.append(row(name, b["test"]))
    for name, m in r["models"].items():
        lines.append(row(f"**Ripple {name}** ({m['params']:,} params)", m["test"]))
    for name, p in r["published"].items():
        lines.append(
            f"| {name}, published | {' / '.join(f'{v:.2f}' for v in p['mae'])} | {' / '.join(f'{v:.2f}' for v in p['rmse'])} | {' / '.join(f'{v:.2f}%' for v in p['mape'])} |"
        )
    t = r["target_mae"]
    lines += ["", f"Plan target: MAE at most {t['15min']} / {t['30min']} / {t['60min']} (within 5% of DCRNN).", ""]

    if r["models"]:
        lines += [
            "## 80% range",
            "",
            "| Model | Coverage raw 15 / 30 / 60 | Coverage calibrated | Width calibrated (mph) |",
            "|---|---|---|---|",
        ]
        for name, m in r["models"].items():
            raw, cal = m["range_80"]["raw"], m["range_80"]["calibrated"]
            lines.append(
                f"| {name} | {' / '.join(f'{raw[x]["coverage"]:.1%}' for x in h)} | "
                f"{' / '.join(f'{cal[x]["coverage"]:.1%}' for x in h)} | {' / '.join(f'{cal[x]["width_mph"]:.1f}' for x in h)} |"
            )
        lines += ["", "Target: 77–83%. Calibrated on the validation split with conformalized quantile regression.", ""]

    lines += [
        "## Sensors with no data",
        "",
        f"{r['data']['hidden_sensor_test']}. MAE on those sensors only:",
        "",
        "| Model | MAE 15 / 30 / 60 min |",
        "|---|---|",
    ]
    for name, b in r["baselines"].items():
        lines.append(f"| {name} | {' / '.join(f'{b["hidden_sensors_mae"][x]:.2f}' for x in h)} |")
    for name, m in r["models"].items():
        lines.append(f"| Ripple {name} | {' / '.join(f'{m["hidden_sensors_mae"][x]:.2f}' for x in h)} |")
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
