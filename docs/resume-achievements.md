# Resume achievements

Every number here comes from a saved result file. If you rerun the benchmarks, update the numbers. Say "simulated" and
"synthetic" where this page does, and be ready to explain any line in an interview.

## Bullets by role

### Software engineering
- Built a bus trip planner for Austin that simulates 400 futures per option. In a one-day replay of 2,129 journeys, 73.9% arrived on time, against 68.8% for the fastest live route with 3 minutes to spare at each change.
- Wrote a transit simulator that recomputes only the trips a disruption touches: 75x faster than a full rerun at the median (19x on mean time) over 180 scenarios, with identical results.
- Shipped a Next.js site with live maps, leave-by times and disruption playback, on services written in Go, Java and Python.

### Machine learning
- Corrected the transit agency's bus arrival predictions, cutting mean absolute error 20% (144 s to 115 s) on 1.78 million held-out predictions from four service days (Dec 17, 18, 19 and 22, 2026), and 18% on 4.7 million served live.
- Predicted whether two buses would connect, with 0.9% calibration error on 5,705 observed cases. Brier score 34% below the historical rate for the same planned gap, and 8% below a stronger baseline that also uses live delays.
- Built a champion and challenger registry: a retrained model goes live only if it is at least as accurate as the current one on fresh data.

### Backend
- Built a Go service for routing, planning and simulation. It served 1,500 synthetic users across nine endpoints with no failures on one laptop: trip plans took 9 ms at the median and 163 ms at the 99th percentile, simulations 0.8 s and 2.4 s.
- Found that a load test was measuring its cache and rebuilt it with distinct requests, which exposed a 2.6 s median reply. Fixing a repeated file read and giving simulations their own queue brought it to 13 ms.
- Streamed live bus positions to 1,000 open connections, reaching all of them in 11 ms (median of 100 frames) over loopback.
- Kept user locations out of URLs and logs, limited heavy requests, and exposed Prometheus metrics.

### Data engineering
- Built a pipeline that recorded 1.56 million real bus position events across four service days and turned them into 190,000 observed stop arrivals.
- Wrote a checksummed event log that ingests 521,000 events a second from recorded files and rebuilds any past moment in under 1 ms (99th percentile).
- Logged live predictions before each bus arrived in a hash-chained ledger, so accuracy claims can be checked.

### Distributed systems
Ripple runs on one machine, so do not call it a distributed system. These lines are accurate:
- Designed an append-only event log with crash recovery: after its file was cut mid-record, it recovered in about 1 ms and lost only that record.
- Made simulations repeatable by hashing seed, future and trip into each random draw, so parallel runs give identical answers.
- Used immutable snapshots so readers never wait for updates: one trip's update is 26x faster than rebuilding the timetable.

## Evidence

| Claim | Calculation | Data | Compared with | File | Reproduce |
|---|---|---|---|---|---|
| On time 73.9% vs 68.8% | 2,129 of 8,000 random journeys, where every bus in the plan was seen or cancelled. Difference +3.9 to +6.2 points (95%). Over 7,852 journeys with missing times filled in: 65.5% vs 58.5%. "On time" is within 10 minutes of the timetable's fastest journey | Observed, 2026-12-22 | Fastest route on live delays with 3 minutes to spare, the best of 3, 5 and 7 on 2026-12-18 | `engine_backtest.json`, `depart_at` | `make benchmark-predictions` |
| 75x faster simulation | Median full rerun / median affected-only. On mean time it is 19x | Simulated, 180 disruptions | Full rerun | `engine_bench.json`, `simulation` | `make benchmark-simulation` |
| Arrival error 20% lower | 1 - 115.4 / 144.5 | Observed, replay, time split | CapMetro's predictions | `arrivals.json`, `head_to_head` | `make score` |
| 18% lower live | 1 - 129.2 / 156.8 | Observed, logged before arrival | CapMetro's predictions | `live_served.json`, `overall` | `make results` |
| 0.9% calibration error, Brier 34% and 8% lower | Binned gap; 1 - 0.0764 / 0.1157 (30% to 39%) and 1 - 0.0764 / 0.0831 (6% to 10%). 22 independent half hours. A rate that also uses the time until the change is beaten by 7% (5% to 9%) | Observed, 2026-12-22 | Historical rate for the same planned gap; for the same gap after live delays | `engine_backtest.json`, `transfers` | `make benchmark-predictions` |
| 1,500 users, plans 9 ms median, 163 ms p99 | 20 s, 11,272 requests, client on the same machine, a recorded afternoon playing in real time | Synthetic | None | `engine_bench.json`, `load` | `make benchmark-load` |
| 2.6 s to 13 ms | Median over all requests, before and after. The test changed in between: it now also stores new bus data while it runs, so the two runs are not identical | Synthetic | The earlier build | `load_before_fixes.json`; `engine_bench.json`, `load` | `make benchmark-load` |
| 521,000 events a second | 1,564,453 events / 3.0 s, one writer | Real events, replayed from disk | None | `engine_bench.json`, `ingestion` | `make benchmark-ingestion` |
| 26x faster updates | Mean rebuild / mean single update | Real timetable | Full rebuild | `engine_bench.json`, `routing` | `make benchmark-routing` |

Hardware: Apple M5 Pro, 15 cores, 24 GB. Recorded data is not in git, so others need their own recording to reproduce the
observed results (`make record`).

## Do not claim

- "Reduced missed connections by 54%" on its own. That is against the fastest live route. Leaving 3 minutes to spare at each change does as well; Ripple's gain over that is in arriving on time.
- That the 93% cut from a spare bus is real. It is simulated.
- Riders, revenue or adoption. There are none to report.
- Useful bunching alerts. The forecast is 5.8% better than history (95% interval 0.6% to 10.4%), but it raised only 7 confident alerts and 2 were right. Or that holding buses helps: not tested.
- That the arrival model is independent of CapMetro. It corrects their estimate.
- That live arrival ranges were always reliable. They cover 81.8% since a calibration bug was fixed on 2026-12-18, but 74.7% over the whole log (`live_served.json`, `ranges_since_repair`).
- "First" or "only".
