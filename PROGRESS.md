# Progress

State of the transit-intelligence build. Update this file whenever a phase finishes.

## Rules
- The owner decides when to commit and push.
- Never state a number that is not in `docs/results/`. Say which are observed, predicted or simulated.
- Tune on 2026-12-18 or earlier. 2026-12-22 is the test day (bugs were found on the 18th, then re-scored on the 22nd).

## Done
- **Engine** (`engine/`, Go, standard library only)
  - `netw` loads one service day from the GTFS zip. `route` has RAPTOR, Connection Scan and time-expanded Dijkstra, which must agree.
  - `events`: GTFS-realtime decoder, checksummed append-only log, crash recovery, replay of any past moment.
  - `delay`: samples futures from `models/delay_growth.py` tables, conditioned on what has not happened yet.
  - `rely`: candidate journeys, 400 simulated futures each, eight objectives, reverse planning, explanations.
  - `sim`: digital twin. Trips form a DAG (same bus, bus ahead), so only affected trips are recomputed.
  - `server`: HTTP API on 127.0.0.1:8090, server-sent events, Prometheus metrics.
- **Validation**: `make benchmark-predictions` -> `docs/results/engine_backtest.json`
- **Speed**: `make benchmark` -> `docs/results/engine_bench.json`

## Run it
    .venv/bin/python -m models.delay_growth --out data/engine/delay_model.json --arrivals data/engine/arrivals.csv
    cd engine && go build -o build/ripple ./cmd/ripple && cd ..
    engine/build/ripple serve          # beside `make record`

## Found along the way
- The same bus runs its block's next trip 99.96% of the time, so lateness passes from trip to trip.
- The gap ahead has no measurable effect on running time in this data (95% range includes zero), so the twin leaves it out.
- Bunching forecasts barely beat the historical rate (5.8%, interval 0.6 to 10.4%) and are no use as an alarm. The twin cannot test holding buses.
- Block chains must be built per day. Built per service they missed 17% of the links between trips.
- A load test that repeats 60 scenarios measures the cache. With distinct requests the server first fell from a 12 ms
  to a 2,556 ms median. Fixing the causes brought it to 13 ms, with simulations at 2.4 s (p99).
- Ignoring cancelled trips hid a real failure: 332 trips on the test day never ran.
- Three minutes to spare at each change avoids missed transfers as well as the probabilities do. The probabilities win on arriving on time.
- The load test refused its own replay requests (too little history loaded) and timed the refusals. It now lists every failure and times only answers.
- Live arrival ranges looked weak (74.7%) only because the total included nine hours served by a calibration bug.
  Since the fix they cover 81.8%. Look at a total by hour before trusting it.
- Connection Scan is faster than RAPTOR for a single earliest-arrival query here. RAPTOR stays because it
  returns every trade-off by number of buses and accepts single-trip updates.

## Left
- [x] Website: `/commute`, `/network`, `/simulate`
- [x] Charts and tables from the result files (`make benchmark-report`)
- [x] `docs/research.md`, `docs/engine.md`, `docs/resume-achievements.md`, README, CI for the engine
- [x] First review round: ten reviewers, one viewpoint each (seven on Sonnet, one on Opus, two on Haiku)
- [x] Fixes from it, each with a test where it changed behaviour, then all benchmarks again
- [x] Second review round: five reviewers (one on Opus, three on Sonnet, one on Haiku), then fixes and all benchmarks again
- [ ] Known and left: transfers from a bus's first stop are not in the test; one test day without a morning peak
- [ ] Known and left: the arrival model's early stopping uses a random split;
      live predictions reach 60 min and accept older CapMetro estimates than the replay does
