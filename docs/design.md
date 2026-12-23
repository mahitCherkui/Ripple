# Design notes

These notes cover the decisions, and the reasons for them, that aren't obvious from the code.
Read this before an interview.

## Data flow

```
recorder/  ──raw snapshots──▶  data/raw/<feed>/<date>/<hour>/<ms>.pb.gz     (never edited)
                                   │
pipeline/parse.py ──────────────▶  data/lake/<table>/date=YYYY-MM-DD/*.parquet
                                   │   pings, official_predictions, incident_versions,
                                   │   weather, road_conditions
pipeline/matching.py ───────────▶  matched_pings   (distance along route, offset, off_route)
pipeline/speeds.py ─────────────▶  segment_speeds  (5-min space-mean speed, n_buses)
                                   actual_arrivals (interpolated, with uncertainty)
models/ + evaluation/ ──────────▶  arrivals (source = ripple | capmetro), results JSON
evaluation/export.py ───────────▶  data/export/v1/*.json  (the API contract, read by web/)
```

`python -m pipeline.build` runs the first four steps. Replaying the same raw hour gives
identical tables (`tests/test_replay.py`). That property is what lets you test a new model on
last week's crashes exactly as they happened.

## Saving what was known at the time

* The recorder writes the exact bytes each feed returned, named by fetch time. It never
  parses anything, so a parser bug never loses data. Fix the parser and re-run.
* Every derived row carries a knowledge time: `fetched_at`, `made_at` or `first_seen`.
* **Speed blocks have a subtle knowledge time.** A 5-minute block is keyed by each interval's
  *midpoint*, and an interval can be up to 5 minutes long, so its last GPS fix can arrive up
  to 2.5 minutes after the block closes. `models/arrival.py` treats a block as known only
  7.5 minutes after it starts (`BLOCK_KNOWN_AFTER`), and `tests/test_models.py` checks this.
* **Prediction clocks start at the GPS fix, not at the issue time.** A bus's last fix is often
  30–90 s old when we predict. Starting the clock at the issue time with the old position made
  every prediction late. Fixing this cut the bias substantially (see results).
* `official_predictions` stores a CapMetro (trip, stop) prediction only when it changes.
  The prediction "in force" at time t is the latest row with `made_at <= t`, found with
  `merge_asof` and a 10-minute staleness limit.
* Crash reports are edited after posting, so `incident_versions` keeps every version with
  its `first_seen` and `last_seen`. The bulk history download holds only the *latest*
  version, so it is used only for the duration label, never for live features.

## Map matching

`RouteProjectionMatcher` uses the fact that every CapMetro ping names its trip. Each point is
projected onto that trip's shape inside a **window**: no more than 30 m behind the last
on-route point, and no further ahead than 80 mph × elapsed time + 50 m. The window stops a bus
on a route that doubles back (a U-shaped route, or a frontage road next to a highway) from
snapping to the wrong leg. Points more than 50 m from the shape are flagged `off_route`.
They go to the HMM matcher on the OpenStreetMap graph (`pipeline/detours.py`).

On real data, 6–7% of points are off-route, mostly at terminals and layovers. The first
version flagged 54%. The cause was pandas storing timestamps in microseconds, so
`astype(int64) / 1e9` turned 14 s into 0.014 s and the window collapsed. `pipeline.geo.epoch_s`
now converts unit-safely, and a test covers it.

## Speeds

* Distance along the shape between consecutive fixes, divided by time.
* **Dwell**: both fixes within 30 m of a stop while moving slower than 2 m/s. About 22% of
  intervals in the sample, including layovers.
* Dropped: gaps over 5 min, backward jumps over 20 m, and anything over 80 mph.
* A block's speed is **space-mean speed** (total distance / total time). Averaging
  per-interval speeds over-weights short, fast hops.
* An interval where the bus barely moved, away from a stop, is real slowdown (a queue or a
  red light). Its time goes to the segment it's in, with zero distance.
* Red lights can't be separated from traffic at 15 s sampling. They stay in as part of
  "normal for that street and hour".
* Segments are currently cut per route shape (equal pieces of 200–400 m). Shapes that share a
  street get separate segments. Merging them onto OpenStreetMap edges in PostGIS is the next
  Stage 2 step, and it will give the graph model real cross-route neighbours.

## Crash duration: data-quality rules

Found by profiling the 498,540-report history (thanks to a parallel review session):

| Issue | Rows | Rule |
|---|---|---|
| Bulk archive job: 3,871 reports closed at 2018-05-18 01:00 UTC, plus a few smaller batches | 4,456 | Drop ARCHIVED rows whose exact end time is shared by ≥ 15 reports |
| Status missing (2018-03) | 1,693 | Drop: neither ended nor open |
| Negative duration | 31 | Drop |
| Listed for > 12 h | ~1% | Censored at 12 h (likely forgotten reports, not 12 h crashes) |
| Report open across the train/test boundary | - | `censor_at(cutoff)`: training sees it as still open at the cutoff |

The label is "minutes until the report left the feed". That can differ from when the road
actually cleared, and a rider alert cares about the latter. It's still the best label
available at scale. Bus speeds recovering near the crash would be a better label once months
of bus data exist.

## Training vs serving

Two loops, on purpose:

| | Training: `scripts/refresh_once.sh` (hourly) | Serving: `evaluation/live.py` (every 15 s) |
|---|---|---|
| Reads | the whole recording | the last 15 min of bus positions, 30 min of CapMetro predictions, 2 h of incidents |
| Does | rebuild lake, match, speeds, replay, tune + train, score, export | match new pings, live segment speeds, predict, correct with the trained model, add calibrated range |
| Takes | minutes | about 0.9 s (measured per tick in `live.json`) |
| Writes | the whole export folder, swapped in | `arrivals/` swapped in as one folder, plus `live.json` |

The serving loop reloads the model and lake-derived state (schedule, segments, dwell per stop,
usual speeds) whenever the hourly run replaces them. Both loops take the same mkdir lock
(`data/export/.swap.lock`) before moving folders, and every JSON file is written to a temp
name and renamed, so the website never reads a half-written file or a half-swapped set. The
hourly swap keeps the live `arrivals/` when the serving loop is running, since it is fresher.

## Operating the model

* **Registry (shadow hour).** Each hourly run registers a versioned model with a card
  (features, hyperparameters, training span, held-out scores, git commit) and it *waits*.
  Next hour, rows issued after its training ended are unseen by it and by the live model
  (trained earlier), so both are scored on exactly those rows; it goes live only if at least
  as accurate. The first version compared the live model against an older held-out stand-in
  for the new one and so never promoted anything (6 of 6 overnight); comparing the real
  models on rows neither saw fixes that. Decisions are logged; `rollback()` restores.
* **Calibration, hourly and separate from promotion.** Served ranges use a per-horizon
  quantile of normalized CQR scores over the last 6 h of outcomes the live model has not
  trained on, floored at 0 so a range is never narrower than the model's own 10-90% band.
  The first version served the end state of the online calibrator, which swings with the
  last hour (its night-time value shrank ranges to as little as 6% of the band): live
  coverage was 38%. Recalibrated, the next unseen hour covered 79% (target 80%).
* **Blend with CapMetro.** The trained model leaned late (+42 s mean error) and CapMetro
  early (-97 s), so their errors partly cancel. Each hour a weight per predicted-horizon
  bucket is fitted on the last 6 h of unseen outcomes (`models/blend.py`) and served as
  `w * model + (1 - w) * CapMetro`, with the model's band moved to the blended centre before
  calibration. Scored the way it is served (weights from earlier hours only, refitted hourly),
  it beat CapMetro on all six metrics (MAE, median, p90, bias, share within 1 and 2 min)
  overall, at every horizon, overnight, in the morning rush and with a crash on the path:
  MAE 102.7 s vs 124.4 s on 487k held-out predictions. Weights are chosen by predicted, not
  actual, horizon; choosing by actual horizon would leak the outcome.
* **Live ledger.** The 15 s loop saves what it served once a minute, before the buses
  arrive, and appends each file's SHA-256 to a hash-chained ledger. `score_live` verifies
  the chain and every file hash, then scores only untampered predictions: a live test.
* **Drift.** Hourly PSI of each model input (newest hour vs the rest; 0.1 watch, 0.25
  drifted) and Ripple's lead over CapMetro. The lead is compared at the reference period's
  horizon mix, because the newest hour is right-censored (only buses that already arrived
  can be scored) and so over-represents short horizons where CapMetro is strong. First
  night's finding: the lead fell from 18% to 10% at 11 pm to midnight with a +30 s bias:
  late-night service, which the model had barely seen. More nights of data should close it.
* **Contract.** `schemas/` holds JSON Schemas for every export file; the refresh validates
  the new export before swapping it in, so the website and API never see a breaking change.

## Prediction ranges

`models/conformal.py` implements split conformal (fixed width) and Adaptive Conformal
Inference (Gibbs & Candès 2021). The trained arrival model (`models/arrival_ml.py`) predicts
a 10th–90th percentile band; `evaluation/score_arrivals.add_ranges` turns it into an honest
80% range online:

* **normalized scores**: how far outside the band the truth fell, divided by the band's
  width, so one calibrator's knowledge transfers across horizons (locally adaptive CQR)
* one calibrator per *predicted* horizon bucket (0, 5, 10, 20, 30 min): the true horizon is
  only known after arrival, so bucketing by it would leak
* **warm start** from a calibration slice: the last quarter of the training period, scored
  by a model fit only on the earlier three quarters. A bucket with fewer than 200 rows there
  borrows the pooled scores of all buckets
* each range is issued with the q in force *at issue time*; an outcome feeds back only once
  the bus has actually arrived (a heap ordered by arrival time), exactly as it would live
* **alpha floor 0.05**: feedback is delayed up to 45 min, so a burst of misses arrives at
  once and plain ACI swings to "infinite range" for long stretches. In the first full run
  that left 78% of predictions with no range. The floor caps the range at the 95th
  percentile of recent scores instead
* with no calibration history at all, no range is shown rather than a made-up one

Effect on the first 3.7 h of recording (cached test rows, `gamma` and floor swept offline):
ranges issued for 22% of predictions at 71% coverage before the change; about 86% issued at
78% coverage (78–81% in each horizon bucket) after it. `tests/test_ranges.py` checks 76–84%
coverage overall and 72–88% in every bucket on synthetic data with a band that is too narrow
on purpose. `tests/test_models.py` shows why it's adaptive: when errors triple halfway
through a stream, a fixed range drops below 50% coverage, while ACI returns to 80%.

## Honesty rules (from the plan) and where they're enforced

| Rule | Where |
|---|---|
| Split by date, never randomly | `evaluation/splits.py`, `models/duration.py` (`censor_at`), `assert_time_split` |
| No future information | `evaluation/leakage.py`, `SpeedLookup.as_of`, `assert_no_future` in the replay |
| Save live predictions before the bus arrives | `evaluation/ledger.py`: append-only, SHA-256 hash-chained. Editing any old line breaks every hash after it |
| Normal and crash traffic reported separately | `scoreboard.by_condition` (filled once crashes near bus routes are in the data) |
| Every result has a simple version beside it | Category median vs survival forest, timetable vs measured speeds, last-value vs GNN, same-hour vs synthetic control |

## Why these tools

* **Parquet + DuckDB, not Postgres yet.** Months of history fit on a laptop and need no
  server. PostGIS arrives in Stage 2 for OSM segments and live serving.
* **No Kafka, Spark or Kubernetes.** One recorder process writes about 15 MB/hour. Add one
  only when a specific problem needs it (see the plan).
* **Random survival forest** for crash duration: it handles censoring, captures interactions
  (type × hour × place) without hand-built features, and gives a full distribution, so you
  get a median, an 80% range, and "it's been open 20 minutes, how much longer?" (conditional
  survival S(t)/S(e)).

## Experiments that did not help (kept for the record)

Each was scored on the same held-out rows as the shipped model (first 4 h of recording,
185k predictions after the time cut); none shipped.

| Change | Overall MAE | Within 5 min of arrival | Verdict |
|---|---|---|---|
| Shipped trained model | 141.4 s | 45.3 / 76.8 s | – |
| + age of CapMetro's latest estimate as a feature | 143.0 s | 46.5 / 82.5 s | worse |
| + per-horizon switch to CapMetro where it won on calibration rows | 144.4 s | 45.3 / 76.8 s | worse: chose CapMetro at 30 min on thin data |
| Physics model × the bus's recent pace (`trip_pace`) | +80 s | – | much worse (bunching, layovers) |
| + crash on the path ahead (active incident within 250 m of a stop the bus must pass) | 130.6 vs 130.3 s (6 h data) | – | not yet: ~5% of rows; kept as a reported condition |

Where a crash *is* on the path ahead, the trained model without that feature already beats
CapMetro by about 31% (197 vs 286 s on 11,316 held-out predictions): CapMetro's estimate
degrades around crashes and the model, leaning on live segment speeds and delay, degrades less.

Within 5 minutes of arrival CapMetro stays 1–3 s better (42.4 / 75.8 s), plausibly because its
system has fresher position data than the public 15 s feed; Ripple's gain is 10–30 minutes out.
