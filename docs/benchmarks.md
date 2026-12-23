# Benchmarks

Written by `make benchmark-report` from `docs/results/engine_bench.json` and `docs/results/engine_backtest.json`.
Do not edit by hand. Run `make benchmark` to measure again.

Machine: Apple M5 Pro, 15 cores, darwin/arm64, go1.27.5. Measured beside the running recorder, live predictor and website.
Data: CapMetro service day 20261222: 4,496 trips, 2,356 stops, 71 routes.

## Against the targets

| Goal | Target | Measured | Met |
|---|---:|---:|---:|
| Events processed | 1,000,000+ | 1,564,453 real | yes |
| Events per second | 10,000+ | 521,049, replaying recorded files | yes |
| Route query p99 | under 100 ms | 0.162 ms | yes |
| Simultaneous users | 1,000+ | 1,500 synthetic, 0 failed, 0 turned away; plans p99 163 ms, simulations 2.4 s | yes |
| Fewer missed connections | 25%+ | 53.8% (45.1% over every journey) against live-fastest routing, in a replay of one day; no clear difference from simply leaving 3 minutes at each change | in replay only |
| Routing speedup | 3x | 4.69x over Dijkstra at the median, 11.22x on mean time; Connection Scan is faster than RAPTOR | against Dijkstra only |
| Disruption scenarios | 100+ | 180 | yes |
| Graph nodes | 100,000+ | 149,739 | yes |
| Arrival error reduction | 20%+ | 20.1% in replay (115.4 s against CapMetro's 144.5 s), 17.6% as served live | in replay only |

## Accuracy (observed data)

Tested on 20261222, 11:39 to 23:02 (no morning peak), trained on 20261217, 20261218. One city and one test day. That day was looked at
several times while bugs were being found on earlier days, so treat it as a strong check, not a blind trial.

![Transfer calibration](img/transfer_calibration.png)

Transfers: 5,705 cases in 22 independent groups. Brier score 0.0764, calibration error 0.9%.

| Compared with | Its Brier score | Ripple is lower by | 95% interval |
|---|---:|---:|---:|
| timetable (certain) | 0.1518 | 49.6% | 46.0% to 53.1% |
| current delay carried forward (certain) | 0.1216 | 37.2% | 35.0% to 39.7% |
| historical rate for the same planned gap | 0.1157 | 33.9% | 29.9% to 38.7% |
| historical rate for the same gap after current delays | 0.0831 | 8.1% | 6.3% to 9.8% |
| the same, and the same time until the change | 0.0822 | 7.1% | 5.2% to 9.2% |

### Leaving now

2,129 of 8,000 random journeys, journeys whose buses were all recorded. Goal: arrive within 10 minutes of the timetable's fastest journey.

![On time](img/on_time.png)

| Planner | On time | Missed a transfer | Transfers | Mean trip, min |
|---|---:|---:|---:|---:|
| Timetable's fastest | 62.0% | 29.4% | 0.78 | 64.0 |
| Live fastest | 68.3% | 17.2% | 0.78 | 60.8 |
| Live, 3 min to spare | 68.8% | 8.8% | 0.72 | 60.1 |
| Ripple | 73.9% | 7.9% | 0.72 | 58.5 |

Against live-fastest: on time +4.6 to +6.6 points, missed transfers -10.1 to -8.3 points (95% intervals that resample whole half hours).

The recorder saw 68.1% of stop visits, so that sample leans to short, simple trips. Scoring 7,852 of 8,000 journeys
instead (a time the recorder missed is filled in from the same trip's nearest recorded stop, or from what was expected):

| Planner | On time | Missed a transfer | Transfers | Mean trip, min |
|---|---:|---:|---:|---:|
| Timetable's fastest | 51.5% | 44.9% | 1.21 | 80.2 |
| Live fastest | 58.6% | 28.3% | 1.21 | 76.3 |
| Live, 3 min to spare | 58.5% | 15.4% | 1.12 | 74.9 |
| Ripple | 65.5% | 15.6% | 1.11 | 72.9 |

Against live-fastest: on time +6.1 to +7.7 points. Against live-fastest with 3 minutes to spare at every change (the best of 3, 5 and 7 on an earlier day): on time
+3.9 to +6.2 points on recorded journeys and +6.3 to +7.6 on all of them; missed transfers
-1.8 to +0.3 and -0.7 to +1.0, no clear difference. So spare time alone explains the fewer missed
transfers, and the probabilities explain the better on-time rate.

CapMetro cancelled 332 trips that day. A cancelled bus never comes in this test, and planners other than the timetable's know of a
cancellation once it was announced.

Promised and delivered on-time rates differ by 2.6% on recorded journeys and 2.3% on all of them.

### Arriving by a deadline

1,221 of 8,000 journeys could be scored. No interval was computed for this table.

| Asked for | Delivered | Head start, min | Fixed buffer, same head start |
|---|---:|---:|---:|
| 80.0% | 85.7% | 61.6 | 79.8% |
| 90.0% | 93.1% | 66.4 | 83.0% |
| 95.0% | 96.2% | 70.7 | 86.7% |

With missing times filled in, 5,011 journeys:

| Asked for | Delivered | Head start, min | Fixed buffer, same head start |
|---|---:|---:|---:|
| 80.0% | 83.1% | 66.6 | 72.3% |
| 90.0% | 90.6% | 72.0 | 77.9% |
| 95.0% | 94.0% | 76.5 | 82.1% |

The leave-by time on the site is the departure tested here.

### Knock-on delay

How late is a late bus's next trip? 157 cases. Mean error 271 s, against 625 s assuming it starts on time and 393 s assuming the same delay. The strongest simple rule, delay minus the layover, misses by 340 s; Ripple is 55 to 83 s better (95% interval).

### Bunching: a small gain at best

2,293 cases. Against the historical rate for the same live gap, the Brier score is 5.8% lower, 95% interval 0.6% to 10.4%.
It raised 7 confident alerts, so it is not useful as an alarm.

## Routing

![Routing latency](img/routing_latency.png)

| What | Runs | Median ms | p95 ms | p99 ms |
|---|---:|---:|---:|---:|
| RAPTOR | 3000 | 0.102 | 0.143 | 0.162 |
| Connection Scan | 3000 | 0.03 | 0.065 | 0.09 |
| Dijkstra, time-expanded | 3000 | 0.478 | 2.499 | 13.135 |
| One stop to all | 3000 | 0.119 | 0.143 | 0.164 |
| Update one trip | 2000 | 0.01 | 0.067 | 0.122 |
| Rebuild timetable | 50 | 0.481 | 0.865 | 0.975 |

All three algorithms agreed on 3,000 of 3,000 queries, 45 of which have no route. RAPTOR also returns the full Pareto set by number of transfers; the two baselines return arrival time only.
On all cores: 111,284 queries a second. Updating one trip is 26.16x faster than rebuilding.

## Planning

| What | Runs | Median ms | p95 ms | p99 ms |
|---|---:|---:|---:|---:|
| Refresh every forecast | 50 | 1.184 | 1.389 | 1.402 |
| Plan with 400 futures per option | 1000 | 2.376 | 6.198 | 8.478 |
| Arrive by | 150 | 13.773 | 34.433 | 43.073 |

## Ingestion

9,675 recorded snapshots, 1,564,453 new events (6,965 repeats dropped) in 3 s with one writer.
After cutting the log mid-record, recovery took 1.01 ms and lost 1 event, the one being written.
Rebuilding a past moment: median 0.403 ms, p99 0.717 ms.

## Simulation (simulated, not observed)

| What | Runs | Median ms | p95 ms | p99 ms |
|---|---:|---:|---:|---:|
| Whole day again | 180 | 5.243 | 6.892 | 7.535 |
| Affected trips only | 180 | 0.07 | 0.939 | 1.077 |
| Report over 32 futures | 180 | 2.784 | 6.776 | 8.683 |

180 disruptions, 0 disagreements between the two methods. Affected-only is 74.9x faster at the median and 19.4x on mean time.

| Response to a breakdown (120 cases) | Extra missed connections | Reduction | 95% interval |
|---|---:|---:|---:|
| nothing | 354.45 | 0% | 0% to 0% |
| spare bus 20 min | 23.1 | 93% | 93% to 94% |
| hold to 60pct gap | 355.12 | 0% | 0% to 0% |
| spare bus and hold | 23.88 | 93% | 92% to 94% |

The spare bus helps because the test assumes one is free 20 minutes away. Whether holding buses helps cannot be judged here: the
twin has no measured link between gaps and slowing, so holding only costs time in it. "Connections" are planned meetings of two buses, not counted riders. The spare bus takes over the rest of the broken bus's day.

How the twin compares with real delays on the test day, in seconds:

| Share of stops below | Real | Simulated |
|---|---:|---:|
| p10 | -114 | -118 |
| p25 | -30 | -33 |
| p50 | 65 | 108 |
| p75 | 213 | 334 |
| p90 | 413 | 599 |
| p95 | 597 | 781 |

The twin was tuned on a busier day, where it matches closely. On this quieter day it overstates long delays.

## Load (synthetic users)

1,500 users for 20 s, 11,272 requests, 0 failed, 0 turned away. Synthetic users pausing 1-4 s between requests, on the same machine as the server, over loopback tcp; a recorded afternoon plays in real time, so new positions are stored and streamed during the test.

| What | Runs | Median ms | p95 ms | p99 ms |
|---|---:|---:|---:|---:|
| All requests | 11272 | 13.113 | 1506.235 | 2080.189 |
| arrive-by | 745 | 29.216 | 116.911 | 214.169 |
| cascade | 647 | 9.367 | 1730.614 | 2127.865 |
| network | 674 | 11.529 | 1613.131 | 2382.629 |
| plan | 2783 | 8.565 | 91.711 | 163.271 |
| reach | 795 | 4.928 | 87.564 | 165.338 |
| reach-confident | 720 | 89.958 | 261.688 | 323.529 |
| replay | 733 | 7.369 | 93.459 | 147.306 |
| scenario | 1389 | 835.216 | 2127.868 | 2352.042 |
| vehicles | 2786 | 3.636 | 81.939 | 134.33 |

Requests ran on every endpoint, almost none repeated (0.0% cache hits on simulations). Simulations queue behind each other,
three at a time, so that plans stay fast.

Live stream: 1,000 maps stayed open throughout. Right after the load, a new frame reached every one in 10.855 ms (median). Server and clients together held 240.8 MB.
