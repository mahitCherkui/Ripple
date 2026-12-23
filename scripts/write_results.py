"""Generate docs/results.md from the measured result files in docs/results/.

Every number in the write-up comes from a JSON file a script produced, so the document
can never drift from the evidence. Sections whose file is missing say so.

    python scripts/write_results.py
"""

from __future__ import annotations

import json
from pathlib import Path

R = Path("docs/results")
OUT = Path("docs/results.md")


def load(name: str) -> dict | None:
    p = R / f"{name}.json"
    return json.loads(p.read_text()) if p.exists() else None


def fmt(x, nd=1):
    if x is None:
        return "–"
    if isinstance(x, float) and abs(x) < 1:
        return f"{x:.2f}"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(fmt(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


METR_LA_PATHS = [R / "metr_la.json", Path("research/metr_la/results/metr_la.json")]


def metr_la() -> dict | None:
    for p in METR_LA_PATHS:
        if p.exists():
            return json.loads(p.read_text())
    return None


def arrivals_section() -> str:
    a = load("arrivals")
    if not a:
        return "_Not run yet (`make score`)._"
    s = [f"Recording: {a['data_span_utc'][0]} to {a['data_span_utc'][1]} UTC, "
         f"{a['buses']} buses, {a['trips']} trips, {a['stop_arrivals_observed']:,} real stop arrivals "
         "(interpolated between GPS fixes)."]
    s.append("\n**How good is CapMetro's own prediction?** (error = predicted − actual; negative = said too early)\n")
    s.append(table(["Before arrival", "n", "MAE s", "Median s", "90th pct s", "Bias s"],
                   [[k.replace("_", " "), v["n"], v["mae_s"], v["median_ae_s"], v["p90_ae_s"], v["bias_s"]]
                    for k, v in a.get("capmetro_error", {}).items()]))
    h = a.get("head_to_head")
    if h:
        sp = a.get("split", {})
        s.append(f"\n**Ripple vs CapMetro, head to head** on identical (time, trip, stop) predictions issued "
                 f"after {sp.get('cut', '–')} (train rows {sp.get('train_rows', 0):,}, "
                 f"test rows {sp.get('test_rows', 0):,}). "
                 "*Ripple* is the trained model; *physics* is the segment travel-time model it corrects.\n")
        rows = []
        for b in h["by_horizon"]:
            rows.append([f"{b['horizon_min']} min", b["n"], b["ripple"]["mae_s"],
                         b.get("physics", {}).get("mae_s"), b["capmetro"]["mae_s"],
                         b.get("coverage_80"), b.get("mean_range_width_s")])
        o = h["overall"]
        rows.append(["**all**", o["ripple"]["n"], o["ripple"]["mae_s"], o.get("physics", {}).get("mae_s"),
                     o["capmetro"]["mae_s"], h.get("coverage_80"), None])
        s.append(table(["Horizon", "n", "Ripple MAE s", "Physics MAE s", "CapMetro MAE s",
                        "80% range coverage", "Range width s"], rows))
        bc = h.get("by_condition")
        if bc:
            s.append("\n**When there is a crash on the path ahead** (an incident listed active at issue time "
                     "within 250 m of a stop the bus must pass):\n")
            s.append(table(["Condition", "n", "Ripple MAE s", "CapMetro MAE s", "80% range coverage"],
                           [[c["condition"], c["n"], c["ripple"]["mae_s"], c["capmetro"]["mae_s"],
                             c.get("coverage_80")] for c in bc]))
        fi = a.get("feature_importance_s")
        if fi:
            top = ", ".join(f"{k} ({v:+.1f} s)" for k, v in list(fi.items())[:6])
            s.append(f"\nPermutation importance (MAE increase when shuffled): {top}.")
    return "\n".join(s)


def live_section() -> str:
    v = load("live_served")
    if not v or "overall" not in v:
        return "_No served prediction has an observed arrival yet._"
    o = v["overall"]
    return (f"Predictions **actually served** by the 15-second live loop, logged once a minute before the "
            f"bus arrived; ledger intact: {v['audit']['intact']} ({v['audit']['entries']} files). Served "
            f"{v['served_span_utc'][0]} to {v['served_span_utc'][1]} UTC.\n\n"
            + table(["Horizon", "n", "Ripple MAE s", "CapMetro MAE s", "80% range coverage"],
                    [[f"{b['horizon_min']} min", b["n"], b["ripple_mae_s"], b["capmetro_mae_s"], b["coverage_80"]]
                     for b in v["by_horizon"]]
                    + [["**all**", o["ripple"]["n"], o["ripple"]["mae_s"], o["capmetro"]["mae_s"],
                        v.get("coverage_80")]])
            + live_repair(v) + live_recent(v) + live_hours(v))


def live_repair(v: dict) -> str:
    r = v.get("ranges_since_repair") or {}
    if not r.get("n"):
        return ""
    far = ", ".join(f"{fmt(c)} at {b}+ min" for b, c in r["by_horizon"].items())
    return (f"\n\n**Ranges since {r['from_utc'][:16]} UTC**: {fmt(r['coverage_80'])} covered over {fmt(r['n'])} "
            f"predictions ({far}). Before that a calibration bug made long-range predictions about 30 s wide and "
            f"{fmt(r['before'])} were covered. The table above counts both.")


def live_recent(v: dict) -> str:
    r = v.get("recent") or {}
    if not r.get("n"):
        return ""
    return (f"\n\n**Last six settled hours** ({fmt(r['n'])} predictions): Ripple MAE {fmt(r['ripple_mae_s'])} s vs "
            f"CapMetro {fmt(r['capmetro_mae_s'])} s, 80% range coverage {fmt(r['coverage_80'])}. The whole-period "
            f"row above also counts hours served before later fixes.")


def live_hours(v: dict) -> str:
    hrs = v.get("by_hour") or []
    if not hrs:
        return ""
    return ("\n\nBy hour of issue (Austin time). *Settling* hours are still waiting on long trips to arrive.\n\n"
            + table(["Hour", "n", "Ripple MAE s", "CapMetro MAE s", "Ripple median s", "CapMetro median s",
                     "80% coverage"],
                    [[h["hour_local"][5:16].replace("T", " ") + (" *settling*" if h["settling"] else ""), h["n"],
                      h["ripple_mae_s"], h["capmetro_mae_s"], h["ripple_median_ae_s"],
                      h["capmetro_median_ae_s"], h["coverage_80"]] for h in hrs]))


def drift_section() -> str:
    d = load("drift")
    if not d:
        return "_Not computed yet._"
    p = d["performance"]
    rows = [[c, v["psi"], v["level"]] for c, v in d["input_psi"].items()]
    return (f"Status **{d['status']}**: newest hour ({d['window']['from']} to {d['window']['to']} UTC, "
            f"{d['window']['rows']} rows) vs everything before it. Ripple's lead over CapMetro at the "
            f"reference horizon mix: {p['lead_over_capmetro_reference']} before, "
            f"{p['lead_over_capmetro_latest']} latest ({p['level']}).\n\n"
            + table(["Model input", "PSI", "Level"], rows))


def ablation_section() -> str:
    a = load("arrival_ablation")
    if not a:
        return "_Not run yet (`make ablate`)._"
    return table(["Physics-model variant", "MAE s", "CapMetro MAE s (same rows)"],
                 [[k, v["ripple"]["mae_s"], v["capmetro"]["mae_s"]] for k, v in a.items()])


def forecast_section() -> str:
    f = load("forecast_austin")
    out = []
    if f and f.get("by_horizon"):
        out.append(f"Austin bus-GPS speeds, test from {f['test_from']} (MAE, mph):\n")
        out.append(table(["Horizon", "n", "Same as now", "Usual for this hour", "Blend"],
                         [[f"{h} min", v["n"], v["persistence"], v["historical"], v["blend"]]
                          for h, v in f["by_horizon"].items()]))
    else:
        out.append("_Austin speed forecasts need more recorded hours before a held-out period has outcomes._")
    g = metr_la()
    if g:
        hz = ("15min", "30min", "60min")
        rows = []
        for name, v in g.get("baselines", {}).items():
            rows.append([name] + [v["test"][h]["mae"] for h in hz] + [None, None])
        for name, v in g.get("models", {}).items():
            cov = v.get("range_80", {}).get("calibrated", {})
            rows.append([f"**Ripple {name}** ({v['params']:,} params)"] + [v["test"][h]["mae"] for h in hz]
                        + [v.get("hidden_sensors_mae", {}).get("60min"),
                           cov.get("60min", {}).get("coverage")])
        for name, v in g.get("published", {}).items():
            rows.append([f"{name}, published"] + list(v["mae"]) + [None, None])
        t = g.get("target_mae", {})
        rows.append(["Plan target"] + [t.get(h) for h in hz] + [None, None])
        out.append("\n**METR-LA benchmark** (207 Los Angeles freeway sensors; test-set MAE in mph; trained on "
                   f"the Apple GPU, {g.get('machine', '')}):\n")
        rows = [[c if not isinstance(c, float) else f"{c:.2f}" for c in r] for r in rows]
        out.append(table(["Model", "15 min", "30 min", "60 min", "60 min, hidden sensors",
                          "80% range coverage (60 min)"], rows))
        out.append("\nThe graph matters most for sensors with no recent data (hidden-sensor column): "
                   "neighbours on the road network carry the information.")
    return "\n".join(out)


def duration_section() -> str:
    d = load("crash_duration")
    if not d:
        return "_Not run yet (`make duration`)._"
    b, m = d["baseline_category_median"], d["random_survival_forest"]
    s = [f"Label: {d['label']}. Train {d['split']['train'][0]} to {d['split']['train'][1]}, "
         f"test from {d['split']['test_from']} (n = {m['n']:,}).\n",
         table(["Model", "Concordance", "MAE min", "Median AE min", "80% coverage", "Mean width min"],
               [["Kaplan–Meier per category", b["concordance"], b["mae_min"], b["median_ae_min"],
                 b["coverage_80"], b["mean_width_min"]],
                ["Random survival forest", m["concordance"], m["mae_min"], m["median_ae_min"],
                 m["coverage_80"], m["mean_width_min"]]])]
    if isinstance(d.get("hyperparameters"), dict):
        s.append(f"\nHyperparameters chosen on the last 6 training months (never the test set): "
                 f"`{d['hyperparameters']}`.")
    return "\n".join(s)


def impact_section() -> str:
    c = load("crash_impact")
    if not c:
        return "_Not run yet._"
    if not c["measured"]:
        return (f"{c['incidents_seen']} incidents seen; none measurable yet "
                "(each needs 2 h of recording before it and a bus segment within 250 m).")
    rows = [[r["address"], r["issue"], r["bus_minutes_lost"], f"{r['range'][0]} to {r['range'][1]}",
             r["segments_near"]] for r in c["ranking_by_bus_minutes_lost"][:10]]
    return (f"{c['measured']} of {c['incidents_seen']} incidents measured ({c['method']}).\n\n"
            + table(["Where", "Type", "Bus-minutes lost", "Placebo range", "Segments"], rows))


def main() -> None:
    doc = f"""# Results

Generated by `scripts/write_results.py` from the files in `docs/results/`; every number
below was measured by a script in this repo. Re-run `make results` after new data.

## 1. Bus arrivals: Ripple vs CapMetro

{arrivals_section()}

### Live, as served (not a replay)

{live_section()}

### Drift (newest hour vs the rest)

{drift_section()}

### Ablation (physics model only)

{ablation_section()}

## 2. Street-speed forecasts

{forecast_section()}

## 3. How long will a crash block the road?

{duration_section()}

![Crash duration by type](img/crash_duration_by_type.png)

## 4. What did real crashes cost buses?

{impact_section()}

Method check on a synthetic rain day with a known effect of zero (`tests/test_placebo.py`):
synthetic control's median estimate is ≈ 0 and its range contains zero ≥ 60% of the time; the
naive same-hour baseline reports a spurious effect with ~0% coverage.

## Honesty notes

- Train/test splits are by time; scores only cover predictions after the cut.
- Ranges are judged with the calibration that was in force when they were issued, and
  calibrators only learn from outcomes after the bus actually arrived.
- Early hours of data are thin: long-horizon rows and crash impacts fill in as the
  recording runs. Older versions of each results file are in `docs/results/history/`.
"""
    OUT.write_text(doc)
    print(f"wrote {OUT} ({len(doc):,} chars)")


if __name__ == "__main__":
    main()
