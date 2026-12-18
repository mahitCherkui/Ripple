# Ripple

When a crash is reported in Austin, Ripple predicts which streets will slow down, how late
each bus will be, and when things will return to normal. CapMetro carries about 83,400
boardings on a weekday (CapMetro, August 2026), so a better late-bus estimate helps a lot
of people.

Austin has had no public live road-speed feed since its radar counts stopped in 2021, so
Ripple works out street speeds from the GPS of CapMetro's own buses, then scores itself
against CapMetro's official arrival predictions on the same buses, live.

> Predictions are estimates. They don't come from CapMetro or the City of Austin and
> shouldn't be used in an emergency.

## Status

Stages 1 to 3 foundation, built on real recorded data. See [`docs/results.md`](docs/results.md).

| Part | State |
|---|---|
| Recorder for 6 public feeds (bus GPS every 15 s, CapMetro predictions, crashes, road sensors, weather, schedule) | ✅ running, `--check` passes |
| Snapshots → Parquet lake (DuckDB), with incident version history | ✅ |
| Map matching: route projection with a physical-motion window | ✅ 6–7% of points off-route on real data |
| Map matching: HMM + Viterbi on OpenStreetMap for detours | ✅ frontage-road test passes ([study guide](docs/study-guide.md)) |
| Street speeds (dwell removed, space-mean, 5-min blocks) and actual stop arrivals | ✅ |
| CapMetro's own error, 5/10/20 min before arrival | ✅ measured |
| Arrival prediction: segment travel-time model, corrected by a gradient-boosted model trained on recorded outcomes (time split) | ✅ beats CapMetro overall, 136 s vs 159 s mean error on 174k held-out predictions ([results](docs/results.md)) |
| Adaptive conformal prediction ranges (online, no peeking) | ✅ |
| Crash duration: survival forest vs Kaplan–Meier baseline on 498k reports, tuned on a later validation period | ✅ concordance 0.618 vs 0.586 |
| Speed forecast GNN: Graph WaveNet on METR-LA, trained on the Apple GPU | ✅ 2.70 / 3.06 / 3.48 mph MAE at 15/30/60 min (published Graph WaveNet: 2.69 / 3.07 / 3.53); model on branch `coordigent/local/e4eb72bc` |
| Crash impact: synthetic control (de-meaned, placebo-in-space ranges) vs same-hour baseline | ✅ rain-day placebo test passes; runs on real crashes (pooled street cells, 15-min blocks) |
| Austin street-speed forecast scoring (same-as-now, usual-for-hour, blend) at 15/30/60 min | ✅ |
| Feed and model health report (`health.json`, site `/status/`) | ✅ |
| Hourly refresh loop: rebuild, retrain (with walk-forward tuning), rescore, re-export, regenerate results | ✅ `make refresh` |
| Live arrival serving: trained model in memory, new predictions every 15 s from the newest snapshots | ✅ `make live`, about 0.9 s per tick, data under 20 s old |
| Leakage guards, date splits, hash-chained prediction ledger | ✅ tested |
| JSON export in the API's shape | ✅ read by the website in [`web/`](web/README.md) |
| Rust matcher, Java API, Docker/AWS | ⏳ Stage 2/4 (see each folder's README) |

## Quick start

```bash
make setup       # Python 3.11+ virtualenv with everything
make test        # offline unit tests + replay of the committed real-data sample
make demo        # run the whole pipeline on the committed 40-minute sample
```

Live:

```bash
make check       # fetch every feed once and validate it
make record      # record until Ctrl-C (about 15 MB/hour)
make build score export
make forecast impact health results   # speed forecasts, real-crash impact, feed health, docs/results.md
make refresh     # all of the above every hour while recording (training)
make live        # arrivals every 15 s from the newest data (serving)
make crashes duration eda    # crash history, duration model, charts
```

## How it fits together

```
recorder ─▶ raw snapshots (never edited) ─▶ parse ─▶ Parquet lake
   ─▶ route matching ─▶ segment speeds + actual arrivals
   ─▶ arrival model + conformal ranges ─▶ scored vs CapMetro (same buses, same moments)
   ─▶ export (/v1 JSON) ─▶ web: My stop · Live map · Scoreboard
```

Every row carries the time it became known, and replaying an old hour gives identical
tables. That's what makes "test a new model on last week's crashes, exactly as they
happened" possible. Why each piece works the way it does is in
[`docs/design.md`](docs/design.md).

## Repository

```
recorder/     recorder.py: saves every feed as raw timestamped snapshots
pipeline/     parse, GTFS, geometry, map matching, speeds, actual arrivals, build
models/       baselines, arrival, conformal, crash duration, GNN harness, crash impact
evaluation/   CapMetro error, head-to-head replay, ablation, leakage, ledger, placebo, export
scripts/      crash history download, charts, sample builder
tests/        unit tests on a synthetic city + replay of the real sample
docs/         design notes, results, guide to the parts you write
web/          Next.js + MapLibre site (see web/README.md)
matcher/ backend/ infra/   Rust matcher, Java API, Docker/AWS (later stages)
data/sample/  one real hour of every feed, so anyone can run the project
```

## Data and terms

All sources are free and public: CapMetro GTFS and GTFS-realtime (via data.texas.gov),
City of Austin real-time traffic incidents and road-condition sensors, and aviationweather.gov
METARs for KAUS. CapMetro allows use and sharing of its data but not its logos or trademarks,
and it can change or end the feed at any time. Recorded data stays out of git, apart from the
one-hour sample.
