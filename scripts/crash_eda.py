"""Stage 1: chart Austin's crash history by hour, type and area.

    python scripts/crash_eda.py   # -> docs/img/crashes_*.png, docs/results/crash_eda.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from models.duration import km, km_quantile, prepare  # noqa: E402

BLUE, INK, MUTED, GRID = "#257de0", "#191919", "#666666", "#e6e6e6"


def style(ax, title, subtitle):
    ax.set_title(title, loc="left", fontsize=13, color=INK, pad=22, fontweight="bold")
    ax.text(0, 1.02, subtitle, transform=ax.transAxes, fontsize=9.5, color=MUTED)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=9, length=0)
    ax.set_axisbelow(True)


def main() -> None:
    raw = pd.read_parquet(ROOT / "data/external/crash_history.parquet")
    d = prepare(raw)
    d = d[d["published"] >= "2021-01-01"]
    crashes = d[d["category"].str.startswith("crash")]
    out = ROOT / "docs/img"
    out.mkdir(parents=True, exist_ok=True)

    # 1. by hour of day (weekdays), share of crash reports
    wk = crashes[crashes["dow"] < 5]
    by_hour = wk.groupby("hour").size()
    fig, ax = plt.subplots(figsize=(8, 3.6), dpi=150)
    ax.bar(by_hour.index, by_hour.values / len(wk) * 100, color=BLUE, width=0.8)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_xticks(range(0, 24, 3), [f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}" for h in range(0, 24, 3)])
    ax.set_ylabel("% of weekday crash reports", color=MUTED, fontsize=9)
    peak = int(by_hour.idxmax())
    ax.annotate(f"peak {peak % 12 or 12} PM", (peak, by_hour.max() / len(wk) * 100), xytext=(0, 6),
                textcoords="offset points", ha="center", fontsize=9, color=INK)
    style(ax, "Crashes peak in the evening rush", f"Austin crash reports by hour, weekdays 2021-2026 (n = {len(wk):,})")
    fig.tight_layout()
    fig.savefig(out / "crashes_by_hour.png")

    # 2. median time listed, by report type (Kaplan-Meier, so open reports count)
    rows = []
    for cat, g in d.groupby("category"):
        if len(g) < 500:
            continue
        t, s = km(g["duration_min"].to_numpy(), g["event"].to_numpy())
        rows.append((cat.replace("_", " "), km_quantile(t, s, 0.5), km_quantile(t, s, 0.1),
                     km_quantile(t, s, 0.9), len(g)))
    med = pd.DataFrame(rows, columns=["type", "median", "p10", "p90", "n"]).sort_values("median")
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=150)
    y = np.arange(len(med))
    ax.hlines(y, med["p10"], med["p90"], color="#9dc3ef", linewidth=2)
    ax.scatter(med["median"], y, color=BLUE, s=36, zorder=3)
    for yi, (m, p90) in enumerate(zip(med["median"], med["p90"], strict=True)):
        ax.text(p90 + 4, yi, f"{m:.0f} min", va="center", fontsize=8.5, color=INK)
    ax.set_yticks(y, med["type"])
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_xlabel("minutes listed in the city feed (dot = median, line = 10th to 90th percentile)",
                  color=MUTED, fontsize=9)
    style(ax, "How long each kind of report stays open",
          "Kaplan-Meier estimates, 2021-2026; the simple baseline Ripple's model must beat")
    fig.tight_layout()
    fig.savefig(out / "crash_duration_by_type.png")

    # 3. where: crash density on a lat/lon grid
    fig, ax = plt.subplots(figsize=(6, 6.4), dpi=150)
    hb = ax.hexbin(crashes["lon"], crashes["lat"], gridsize=70, bins="log", cmap="Blues", mincnt=1,
                   linewidths=0.2, edgecolors="white")
    ax.set_aspect(1 / np.cos(np.radians(30.3)))
    ax.set_xticks([])
    ax.set_yticks([])
    cb = fig.colorbar(hb, ax=ax, shrink=0.6, pad=0.02)
    cb.set_label("crash reports (log scale)", color=MUTED, fontsize=9)
    cb.ax.tick_params(labelsize=8, colors=MUTED)
    style(ax, "Crashes follow the highways",
          "Densest along the I-35 corridor and the major arterials; 2021-2026 crash reports")
    ax.spines["bottom"].set_visible(False)
    fig.tight_layout()
    fig.savefig(out / "crashes_map.png")

    summary = {
        "reports_since_2021": int(len(d)),
        "crash_reports_since_2021": int(len(crashes)),
        "weekday_peak_hour": peak,
        "median_minutes_by_type": {r.type: round(r.median, 1) for r in med.itertuples()},
    }
    (ROOT / "docs/results/crash_eda.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
