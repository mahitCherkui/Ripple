# Ripple

When a crash is reported in Austin, Ripple predicts which streets will slow down, how late
each bus will be, and when things will return to normal. It also plans trips by probability:
how likely you are to make a transfer, and when to leave to be 95% sure.

| Result | Ripple | Compared with | Where measured |
|---|---|---|---|
| Mean arrival error | **115 s** | 144 s, CapMetro's own predictions | 1.78M held-out predictions, four service days in a 5-day span ([results](docs/results.md)) |
| Journeys on time | **73.9%** | 68.8%, fastest live route with 3 minutes to spare at each change | 2,129 journeys replayed on one recorded day ([benchmarks](docs/benchmarks.md)) |
| Rerun after a disruption | **0.07 ms** | 5.2 ms, simulating the whole day | medians over 180 simulated disruptions, same answers |

The arrival model starts from CapMetro's estimate and corrects it, so it improves on CapMetro rather than replacing it.

We found no public live road-speed feed for Austin, so Ripple works out street speeds from the GPS of CapMetro's own buses, then scores itself
against CapMetro's official arrival predictions on the same buses, live.

> Predictions are estimates. They don't come from CapMetro or the City of Austin and
> shouldn't be used in an emergency.

## Status

Built on real recorded data. See [arrival results](docs/results.md), [engine benchmarks](docs/benchmarks.md), [engine design](docs/engine.md) and [research](docs/research.md).

| Part | State |
|---|---|
| Recorder for 6 public feeds (bus GPS every 15 s, CapMetro predictions, crashes, road sensors, weather, schedule) | ✅ running, `--check` passes |
| Snapshots → Parquet lake (DuckDB), with incident version history | ✅ |
| Map matching: route projection with a physical-motion window | ✅ 6–7% of points off-route on real data |
| Map matching: HMM + Viterbi on OpenStreetMap for detours | ✅ frontage-road test passes ([study guide](docs/study-guide.md)) |
| Street speeds (dwell removed, space-mean, 5-min blocks) and actual stop arrivals | ✅ |
| CapMetro's own error, 5/10/20 min before arrival | ✅ measured |
| Arrival prediction: segment travel-time model, corrected by a gradient-boosted model trained on recorded outcomes (time split) | ✅ beats CapMetro overall: 115.4 s vs 144.5 s mean error on 1.78M held-out predictions, and 129.2 s vs 156.8 s as served live ([results](docs/results.md)) |
| 80% arrival ranges: adaptive conformal correction in the replay; the live service widens the model's ranges from recent outcomes | ✅ 81.5% covered in replay, 81.8% as served live since a calibration bug was fixed on Dec 18 (74.7% counting the hours before it) |
| Crash duration: survival forest vs Kaplan–Meier baseline on 498k reports, tuned on a later validation period | ✅ concordance 0.618 vs 0.586 |
| Speed forecast GNN: Graph WaveNet on METR-LA, trained on the Apple GPU | ✅ 2.70 / 3.06 / 3.48 mph MAE at 15/30/60 min (published Graph WaveNet: 2.69 / 3.07 / 3.53); code in [`research/metr_la`](research/metr_la/README.md) |
| Crash impact: synthetic control (de-meaned, placebo-in-space ranges) vs same-hour baseline | ✅ rain-day placebo test passes; runs on real crashes (pooled street cells, 15-min blocks) |
| Austin street-speed forecast scoring (same-as-now, usual-for-hour, blend) at 15/30/60 min | ✅ |
| Feed and model health report (`health.json`, site `/status/`) | ✅ |
| Hourly refresh loop: rebuild, retrain (with walk-forward tuning), rescore, re-export, regenerate results | ✅ `make refresh` |
| Live arrival serving: trained model in memory, new predictions every 15 s from the newest snapshots | ✅ `make live`, about 0.9 s per tick, data under 20 s old |
| Hourly per-horizon blend with CapMetro's estimate, weights fitted only on earlier hours | ✅ `models/blend.py` |
| Model registry: versioned models with model cards; a new model goes live only if it is at least as accurate as the current one on fresh data | ✅ `models/registry.py` |
| Served predictions logged before arrival to a hash-chained ledger, then scored against reality | ✅ `evaluation/score_live.py` |
| Drift monitoring: input PSI and horizon-matched lead over CapMetro, hourly | ✅ `make drift` |
| Data contract: JSON Schemas for every export file; a breaking export is never published | ✅ `schemas/`, `make contract` |
| Java HTTP API: nearest stops, arrivals, incidents, speeds, forecasts, live event stream, Prometheus metrics | ✅ `make api`, `backend/` |
| Website: My stop, Commute, Network, Simulate, Speeds, Scoreboard, Status, About (Next.js, static export), contract-tested against real exports | ✅ `make web`, `web/` |
| Docker: one image per side, compose for recorder / refresh / live / API, built in CI | ✅ `infra/docker-compose.yml` (not built locally: no Docker on this laptop) |
| Leakage guards, date splits, hash-chained prediction ledger | ✅ tested |
| JSON export in the API's shape | ✅ read by the website in [`web/`](web/README.md) |
| Trip planning by probability: 400 simulated futures per option, chance of each transfer, leave-by time, backup | ✅ Go engine, `make engine`, `/commute/` |
| Delay cascades and digital twin: break something, watch it spread, compare responses, repeatable by seed | ✅ `/simulate/` |
| Network view: live buses, reach at 90% certainty, bunching odds, route reliability, replay of any recorded moment | ✅ `/network/` |
| Rust matcher, AWS deployment | ⏳ not started |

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
make api         # Java API over the export on :8080
make delay-model engine   # trip planner, simulator and live stream on :8090
make benchmark   # measure speed, accuracy, recovery and load; writes docs/benchmarks.md
make web         # the website (web/) on live data from the API: http://localhost:3000
make crashes duration eda    # crash history, duration model, charts
```

## How it fits together

```
recorder ─▶ raw snapshots (never edited) ─▶ parse ─▶ Parquet lake
   ─▶ route matching ─▶ segment speeds + actual arrivals
   ─▶ arrival model + conformal ranges ─▶ scored vs CapMetro (same buses, same moments)
   ─▶ export (/v1 JSON) ─▶ web: My stop · Speeds · Scoreboard
raw snapshots ─▶ Go engine (event log, planner, twin) ─▶ web: Commute · Network · Simulate
```

Every row carries the time it became known, and replaying an old hour gives identical
tables. That's what makes "test a new model on last week's crashes, exactly as they
happened" possible. Why each piece works the way it does is in
[`docs/design.md`](docs/design.md).

## Repository

```
recorder/     recorder.py: saves every feed as raw timestamped snapshots
pipeline/     parse, GTFS, geometry, map matching, speeds, actual arrivals, build
engine/       Go: routing, probability planner, digital twin, event log, live API
models/       baselines, arrival, conformal, crash duration, GNN harness, crash impact
evaluation/   CapMetro error, head-to-head replay, ablation, leakage, ledger, placebo, export
scripts/      crash history download, charts, sample builder
tests/        unit tests on a synthetic city + replay of the real sample
docs/         design notes, results, guide to the parts you write
web/          Next.js + MapLibre site (see web/README.md)
matcher/ backend/ infra/   Rust matcher (not started), Java API, Docker
data/sample/  one real hour of every feed, so anyone can run the project
```

## Data and terms

All sources are free and public: CapMetro GTFS and GTFS-realtime (via data.texas.gov),
City of Austin real-time traffic incidents and road-condition sensors, and aviationweather.gov
METARs for KAUS. CapMetro allows use and sharing of its data but not its logos or trademarks,
and it can change or end the feed at any time. Recorded data stays out of git, apart from the
one-hour sample.
