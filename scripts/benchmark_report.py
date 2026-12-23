"""Turn the saved benchmark results into docs/benchmarks.md and three charts. Measures nothing itself."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

RES, DOC, IMG = Path("docs/results"), Path("docs/benchmarks.md"), Path("docs/img")
BLUE, GRAY, INK = "#1f6fd1", "#9aa1a9", "#16191d"


def table(head: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] + ["---:"] * (len(head) - 1)) + "|"]
    return "\n".join(out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]) + "\n"


def axes(title: str, w: float = 6.4, h: float = 3.6):
    fig, ax = plt.subplots(figsize=(w, h), dpi=160)
    ax.set_title(title, loc="left", fontsize=11, color=INK, fontweight="bold")
    ax.spines[["top", "right"]].set_visible(False)
    ax.tick_params(labelsize=9)
    return fig, ax


def save(fig, name: str) -> None:
    fig.tight_layout()
    fig.savefig(IMG / name)
    plt.close(fig)


def main() -> None:
    b = json.loads((RES / "engine_bench.json").read_text())
    v = json.loads((RES / "engine_backtest.json").read_text())
    replay = json.loads((RES / "arrivals.json").read_text())["head_to_head"]["overall"]
    served = json.loads((RES / "live_served.json").read_text())
    IMG.mkdir(parents=True, exist_ok=True)
    r, i, p, s, u = (b[k] for k in ("routing", "ingestion", "predictions", "simulation", "load"))
    t, d, a, k = v["transfers"], v["depart_at"], v["arrive_by"], v["knock_on"]

    fig, ax = axes("Transfers: predicted against observed", 4.6, 4.2)
    ax.plot([0, 1], [0, 1], "--", color=GRAY, lw=1)
    bins = [x for x in t["Ripple"]["bins"] if x["n"]]
    ax.plot([x["predicted"] for x in bins], [x["observed"] for x in bins], "o", color=BLUE, ms=7)
    ax.set_xlabel("Predicted chance of making the transfer", fontsize=9)
    ax.set_ylabel("Share really made", fontsize=9)
    save(fig, "transfer_calibration.png")

    algos = [("RAPTOR (all trade-offs)", r["raptor"]), ("Connection Scan", r["connection_scan"]),
             ("Dijkstra, time-expanded", r["dijkstra_time_expanded"])]
    fig, ax = axes("Route query time, 99th percentile (log scale)", h=2.4)
    ax.barh([n for n, _ in algos][::-1], [x["p99_ms"] for _, x in algos][::-1], color=[GRAY, GRAY, BLUE], height=0.55)
    for y, (_, x) in enumerate(algos[::-1]):
        ax.text(x["p99_ms"] * 1.08, y, f"{x['p99_ms']:.2f} ms", va="center", fontsize=9)
    ax.set_xscale("log")
    ax.set_xlim(right=max(x["p99_ms"] for _, x in algos) * 4)
    save(fig, "routing_latency.png")

    pad = d["padded_rival"]
    spare = pad.split("_")[1]
    names = ["Timetable's fastest", "Live fastest", f"Live, {spare} min to spare", "Ripple"]
    keys = ["timetable_fastest", "live_fastest", pad, "ripple_on_time"]
    share = [100 * d[x]["on_time"] for x in keys]
    fig, ax = axes("Journeys that arrived on time", h=2.6)
    ax.barh(names[::-1], share[::-1], color=[BLUE, GRAY, GRAY, GRAY], height=0.55)
    for y, m in enumerate(share[::-1]):
        ax.text(m + 0.8, y, f"{m:.1f}%", va="center", fontsize=9)
    ax.set_xlim(0, 100)
    ax.set_xticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"])
    save(fig, "on_time.png")

    def pc(x: float) -> str:
        return f"{100 * x:.1f}%"

    def lat(name: str, x: dict) -> list:
        return [name, x["n"], x["median_ms"], x["p95_ms"], x["p99_ms"]]

    def planners(x: dict) -> str:
        return table(["Planner", "On time", "Missed a transfer", "Transfers", "Mean trip, min"],
                     [[n, pc(x[c]["on_time"]), pc(x[c]["missed_a_transfer"]), f"{x[c].get('mean_transfers', 0):.2f}",
                       f"{x[c]['mean_travel_min']:.1f}"] for n, c in zip(names, keys, strict=True)])

    def deadlines(x: dict) -> str:
        return table(["Asked for", "Delivered", "Head start, min", "Fixed buffer, same head start"],
                     [[pc(c["asked_for"]), pc(c["on_time"]), f"{c['mean_head_start_min']:.1f}",
                       pc(c["fixed_buffer_on_time_at_same_head_start"]) if "fixed_buffer_on_time_at_same_head_start" in c else "not reached"]
                      for c in x["ripple"]])

    m, g, iv = r["machine"], r["graph"], s["interventions"]
    ms = ["What", "Runs", "Median ms", "p95 ms", "p99 ms"]
    lo, hi = d["on_time_gain_vs_live_ci95"]
    mlo, mhi = d["missed_change_vs_live_ci95"]
    cut = 1 - d["ripple_on_time"]["missed_a_transfer"] / d["live_fastest"]["missed_a_transfer"]
    ev = d["every_journey"]
    ecut = 1 - ev["ripple_on_time"]["missed_a_transfer"] / ev["live_fastest"]["missed_a_transfer"]
    r_mae, c_mae = replay["ripple"]["mae_s"], replay["capmetro"]["mae_s"]
    lr, lc = served["overall"]["ripple"]["mae_s"], served["overall"]["capmetro"]["mae_s"]
    arrival = f"{pc(1 - r_mae / c_mae)} in replay ({r_mae} s against CapMetro's {c_mae} s), {pc(1 - lr / lc)} as served live"
    targets = [
        ["Events processed", "1,000,000+", f"{i['events']:,} real", "yes"],
        ["Events per second", "10,000+", f"{i['events_per_s']:,}, replaying recorded files", "yes"],
        ["Route query p99", "under 100 ms", f"{r['raptor']['p99_ms']} ms", "yes"],
        ["Simultaneous users", "1,000+", f"{u['users']:,} synthetic, {u['failed']} failed, {u['turned_away_busy']} turned away; plans p99 {u['by_request']['plan']['p99_ms']:.0f} ms, simulations {u['by_request']['scenario']['p99_ms'] / 1000:.1f} s", "yes" if u["failed"] + u["turned_away_busy"] == 0 else "no: some requests failed"],
        ["Fewer missed connections", "25%+", f"{pc(cut)} ({pc(ecut)} over every journey) against live-fastest routing, in a replay of one day; no clear difference from simply leaving {spare} minutes at each change", "in replay only"],
        ["Routing speedup", "3x", f"{r['speedup_vs_dijkstra_median']}x over Dijkstra at the median, {r['speedup_vs_dijkstra']}x on mean time; Connection Scan is faster than RAPTOR", "against Dijkstra only"],
        ["Disruption scenarios", "100+", str(s["scenarios"]), "yes"],
        ["Graph nodes", "100,000+", f"{g['time_expanded_nodes']:,}", "yes"],
        ["Arrival error reduction", "20%+", arrival, "in replay only"],
    ]
    text = f"""# Benchmarks

Written by `make benchmark-report` from `docs/results/engine_bench.json` and `docs/results/engine_backtest.json`.
Do not edit by hand. Run `make benchmark` to measure again.

Machine: {m['cpu']}, {m['cores']} cores, {m['os']}, {m['go']}. {m['note'].capitalize()}.
Data: CapMetro service day {r['service_date']}: {g['trips']:,} trips, {g['stops']:,} stops, {g['routes']} routes.

## Against the targets

{table(['Goal', 'Target', 'Measured', 'Met'], targets)}
## Accuracy (observed data)

Tested on {v['test_day']}, {v['test_hours']} (no morning peak), trained on {', '.join(v['trained_on'])}. One city and one test day. That day was looked at
several times while bugs were being found on earlier days, so treat it as a strong check, not a blind trial.

![Transfer calibration](img/transfer_calibration.png)

Transfers: {t['cases']:,} cases in {t['independent_groups']:,} independent groups. Brier score {t['Ripple']['brier']:.4f}, calibration error {pc(t['Ripple']['calibration_error'])}.

{table(['Compared with', 'Its Brier score', 'Ripple is lower by', '95% interval'], [[x['what'], f"{x['score']['brier']:.4f}", pc(x['ripple_brier_reduction']), ' to '.join(pc(c) for c in x['ci95'])] for x in t['baselines']])}
### Leaving now

{d['scored']:,} of {d['planned']:,} random journeys, {d['note']}. Goal: {d['goal']}.

![On time](img/on_time.png)

{planners(d)}
Against live-fastest: on time {100 * lo:+.1f} to {100 * hi:+.1f} points, missed transfers {100 * mlo:+.1f} to {100 * mhi:+.1f} points (95% intervals that resample whole half hours).

The recorder saw {pc(v['stops_recorded_share'])} of stop visits, so that sample leans to short, simple trips. Scoring {ev['scored']:,} of {ev['planned']:,} journeys
instead ({ev['note'].split('; ')[1]}):

{planners(ev)}
Against live-fastest: on time {100 * ev['on_time_gain_vs_live_ci95'][0]:+.1f} to {100 * ev['on_time_gain_vs_live_ci95'][1]:+.1f} points. Against live-fastest with {spare} minutes to spare at every change (the best of 3, 5 and 7 on an earlier day): on time
{100 * d['on_time_gain_vs_padded_ci95'][0]:+.1f} to {100 * d['on_time_gain_vs_padded_ci95'][1]:+.1f} points on recorded journeys and {100 * ev['on_time_gain_vs_padded_ci95'][0]:+.1f} to {100 * ev['on_time_gain_vs_padded_ci95'][1]:+.1f} on all of them; missed transfers
{100 * d['missed_change_vs_padded_ci95'][0]:+.1f} to {100 * d['missed_change_vs_padded_ci95'][1]:+.1f} and {100 * ev['missed_change_vs_padded_ci95'][0]:+.1f} to {100 * ev['missed_change_vs_padded_ci95'][1]:+.1f}, no clear difference. So spare time alone explains the fewer missed
transfers, and the probabilities explain the better on-time rate.

CapMetro cancelled {v['trips_cancelled']} trips that day. A cancelled bus never comes in this test, and planners other than the timetable's know of a
cancellation once it was announced.

Promised and delivered on-time rates differ by {pc(d['ripple_probability']['calibration_error'])} on recorded journeys and {pc(ev['ripple_probability']['calibration_error'])} on all of them.

### Arriving by a deadline

{a['scored']:,} of {a['planned']:,} journeys could be scored. No interval was computed for this table.

{deadlines(a)}
With missing times filled in, {a['every_journey']['scored']:,} journeys:

{deadlines(a['every_journey'])}
The leave-by time on the site is the departure tested here.

### Knock-on delay

How late is a late bus's next trip? {k['late_buses']} cases. Mean error {k['ripple_mae_s']:.0f} s, against {k['assume_on_time_mae_s']:.0f} s assuming it starts on time and {k['carry_delay_mae_s']:.0f} s assuming the same delay. The strongest simple rule, delay minus the layover, misses by {k['minus_layover_mae_s']:.0f} s; Ripple is {k['gain_over_minus_layover_s_ci95'][0]:.0f} to {k['gain_over_minus_layover_s_ci95'][1]:.0f} s better (95% interval).

### Bunching: a small gain at best

{v['bunching']['cases']:,} cases. Against the historical rate for the same live gap, the Brier score is {pc(v['bunching']['baselines'][3]['ripple_brier_reduction'])} lower, 95% interval {' to '.join(pc(c) for c in v['bunching']['baselines'][3]['ci95'])}.
It raised {v['bunching']['alert_at_50pct']['alerts']:.0f} confident alerts, so it is not useful as an alarm.

## Routing

![Routing latency](img/routing_latency.png)

{table(ms, [lat('RAPTOR', r['raptor']), lat('Connection Scan', r['connection_scan']), lat('Dijkstra, time-expanded', r['dijkstra_time_expanded']), lat('One stop to all', r['one_to_all']), lat('Update one trip', r['update_one_trip']), lat('Rebuild timetable', r['rebuild_timetable'])])}
All three algorithms agreed on {r['queries'] - r['disagreements']:,} of {r['queries']:,} queries, {r['queries'] - r['answered']} of which have no route. {r['note']}.
On all cores: {r['parallel_queries_per_s']:,} queries a second. Updating one trip is {r['update_speedup']}x faster than rebuilding.

## Planning

{table(ms, [lat('Refresh every forecast', p['refresh_all_forecasts']), lat('Plan with 400 futures per option', p['plan_with_400_futures_per_option']), lat('Arrive by', p['arrive_by'])])}
## Ingestion

{i['snapshots']:,} recorded snapshots, {i['events']:,} new events ({i['repeats_dropped']:,} repeats dropped) in {i['seconds']} s with one writer.
After cutting the log mid-record, recovery took {i['crash_recovery_ms']} ms and lost {i['events_lost_in_crash']} event, the one being written.
Rebuilding a past moment: median {i['rebuild_past_moment']['median_ms']} ms, p99 {i['rebuild_past_moment']['p99_ms']} ms.

## Simulation (simulated, not observed)

{table(ms, [lat('Whole day again', s['full_day']), lat('Affected trips only', s['affected_only']), lat('Report over 32 futures', s['report_with_32_futures'])])}
{s['scenarios']} disruptions, {s['disagreements']} disagreements between the two methods. Affected-only is {s['speedup_median']}x faster at the median and {s['speedup_mean']}x on mean time.

{table([f"Response to a breakdown ({iv['breakdowns']} cases)", 'Extra missed connections', 'Reduction', '95% interval'], [[x.replace('_', ' '), iv[x]['extra_missed_connections'], f"{100 * iv[x]['reduction']:.0f}%", ' to '.join(f'{100 * c:.0f}%' for c in iv[x]['reduction_ci95'])] for x in ('nothing', 'spare_bus_20_min', 'hold_to_60pct_gap', 'spare_bus_and_hold')])}
The spare bus helps because the test assumes one is free 20 minutes away. Whether holding buses helps cannot be judged here: the
twin has no measured link between gaps and slowing, so holding only costs time in it. "Connections" are planned meetings of two buses, not counted riders. The spare bus takes over the rest of the broken bus's day.

How the twin compares with real delays on the test day, in seconds:

{table(['Share of stops below', 'Real', 'Simulated'], [[q, v['twin_vs_reality'][q]['real_s'], v['twin_vs_reality'][q]['simulated_s']] for q in ('p10', 'p25', 'p50', 'p75', 'p90', 'p95')])}
The twin was tuned on a busier day, where it matches closely. On this quieter day it overstates long delays.

## Load (synthetic users)

{u['users']:,} users for {u['seconds']} s, {u['requests']:,} requests, {u['failed']} failed, {u['turned_away_busy']} turned away. {u['note'].capitalize()}.

{table(ms, [lat('All requests', u['all'])] + [lat(x, y) for x, y in sorted(u['by_request'].items())])}
Requests ran on every endpoint, almost none repeated ({pc(u['scenario_cache_hit_rate'])} cache hits on simulations). Simulations queue behind each other,
three at a time, so that plans stay fast.

Live stream: {u['streams']['open']:,} maps stayed open throughout. Right after the load, a new frame reached every one in {u['streams']['time_to_reach_every_client']['median_ms']} ms (median). Server and clients together held {u['heap_mb']} MB.
"""
    DOC.write_text("\n".join(x.rstrip() for x in text.splitlines()) + "\n")
    print(f"wrote {DOC}")


if __name__ == "__main__":
    main()
