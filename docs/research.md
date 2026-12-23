# Research: what exists, what is missing, what Ripple builds

Done on 2026-12-22 with web searches and the linked pages. "Not found" means not found in those searches. It does not
prove that nobody has done it, and Ripple makes no claim to be first.

## Where the repository stood

| Area | State before this phase | Decision |
|---|---|---|
| Recorder, matching, lake (Python) | Working, tested, running for days | Kept as is |
| Arrival model, intervals, registry (Python) | Beats CapMetro in replay and live | Kept as is |
| JSON API (Java), website (Next.js) | Working, contract-tested | Kept; the site gained three pages |
| Journey planning, transfers, simulation, replay | Missing | Built as a new Go engine |
| Benchmarks | Accuracy only | Added speed, load, recovery and simulation |

The engine is a separate program because routing and simulation are limited by CPU, and Python would be too slow for
hundreds of futures per request. It reads the same recorded snapshots, so nothing upstream changed.

## Products and projects

| # | Product or project | What it does | Limit that matters here |
|---|---|---|---|
| 1 | [Google Maps](https://blog.google/products/maps/grab-seat-and-be-time-new-transit-updates-google-maps/) | Live bus delays, also [predicted from traffic](https://research.google/blog/predicting-bus-delays-with-machine-learning/) where no feed exists | No documented chance of missing a transfer |
| 2 | Apple Maps | Transit directions | No technical documentation found |
| 3 | Transit | Live arrivals and rider reports | No published transfer probability found |
| 4 | Citymapper | Multi-mode trips | Same |
| 5 | [Moovit](https://apps.apple.com/app/id498477945) | Paid tier advertises "Tight Transfer Alerts" | Closest feature found. A warning, with no published accuracy |
| 6 | [OneBusAway](https://github.com/OneBusAway/onebusaway-application-modules) | Open-source live arrivals | Shows arrivals, does not plan by risk |
| 7 | [OpenTripPlanner](https://docs.google.com/presentation/d/1S9PcOCFtg5jfymFkkFK4zJrC9bsoS5ockq5JrRSBuGQ/htmlpresent) | Open-source planner on RAPTOR with live updates | Plans on one timetable, not on a spread of outcomes |
| 8 | [Conveyal R5](https://cran.r-universe.dev/r5r/doc/time_window.html) | Fast access analysis with percentiles | Its percentiles come from departure time, not from buses running late |
| 9 | [Transitland](https://github.com/transitland/transitland-atlas) | Directory of transit feeds | A data source, not a predictor |
| 10 | [MobilityData](https://github.com/MobilityData/awesome-transit) | GTFS standards and tools | Standards, not a predictor |
| 11 | [Uber DeepETA](https://www.uber.com/us/en/blog/deepeta-how-uber-predicts-arrival-times/) | Learned correction on top of a routing engine | Cars. Ripple's arrival model uses the same correct-the-physics idea |
| 12 | [Swiss delay-robust routing](https://drops.dagstuhl.de/entities/document/10.4230/OASIcs.ATMOS.2019.4) | On time 5 to 11 points more often in Zurich | Research prototype |
| 13 | [Transit digital twins](https://www.mdpi.com/2076-3417/15/6/2942) | Review of the field | Few publish a check against real delays |
| 14 | [Riga route 22 twin](https://arxiv.org/pdf/2609.11122) | Twin of one bus route | One route |
| 15 | [City-scale bus delay prediction](https://arxiv.org/html/2601.18521) | Compares models across a city | Predicts delays, not what riders lose |
| 16 | GNN traffic forecasting | Strong on dense road sensors | Austin has no such feed. See `docs/results/metr_la.json` for this repo's own trial |

## Papers used

| Topic | Paper | Used for |
|---|---|---|
| Fast transit routing | [RAPTOR](https://www.microsoft.com/en-us/research/?p=162045) | Main router |
| Fast transit routing | [Connection Scan](https://arxiv.org/pdf/1703.05997) | Second algorithm that must agree |
| Delay-robust journeys | [Minimum expected arrival time](https://drops.dagstuhl.de/entities/document/10.4230/OASIcs.ATMOS.2014.1) | Judging a trip by its spread, with backups |
| On-time probability | [Stochastic on-time arrival](https://ar5iv.labs.arxiv.org/html/1808.04360) | The arrive-by question |
| Travel-time spread | [Bus travel-time distributions](https://arxiv.org/pdf/2102.02292) | Drawing from observed spreads, not a bell curve |
| Transfer risk | [Liu and Miller](https://luyuliu.github.io/files/pdfs/Transfer_Risk.pdf) | Scoring real transfers from recorded feeds |
| Delay cascades | [Park et al., Columbus](https://u.osu.edu/miller.81/category/spatio-temporal-analysis/page/2) | Following delay through a network |
| Causes of delay | [Stockholm causal graph](https://ideas.repec.org/a/eee/jotrge/v123y2025ics0966692324003077.html) | Which links to test |
| Bunching | [Bartholdi and Eisenstein](https://gwern.net/doc/reinforcement-learning/multi-agent/2012-bartholdi.pdf) | The holding rule in the simulator |
| Schedule recovery | [Recovery of late buses](https://experts.arizona.edu/en/publications/modeling-schedule-recovery-processes-in-transit-operations-for-bu/) | How late buses catch up |

## Problems the products leave open

1. A plan shows one arrival time. We found no published figure for how likely it is.
2. A transfer looks equally safe with 2 or 12 minutes to spare.
3. A late bus is shown as one late bus, though the same vehicle is due to run the next trip.
4. Reach maps use the timetable, so they overstate what a rider can count on.
5. Published accuracy is rare, so riders cannot tell which app to trust.

## Five concepts beyond the brief

Scores are judgments from 1 (low) to 5 (high). Complexity counts against a concept. Rank is the total of the other four
minus complexity.

| Rank | Concept | Complexity | Originality | Usefulness | Feasible | Measurable | Status |
|---|---|---:|---:|---:|---:|---:|---|
| 1 | **Reach you can count on**: the area reachable 90% of the time, beside the timetable's | 2 | 4 | 4 | 5 | 4 | Built |
| 2 | **The bus behind the bus**: follow the vehicle through its day, so a delay on one route warns riders on a later trip | 3 | 4 | 5 | 5 | 4 | Built |
| 3 | **Leave-by curve**: the chance of being on time for each departure, instead of one departure time | 2 | 3 | 5 | 5 | 3 | Built |
| 4 | **Forecast that grades itself**: replay any past moment and show how that moment's forecast turned out | 3 | 4 | 3 | 5 | 5 | Built |
| 5 | **Where a spare bus helps most**: rank standby positions by missed connections avoided | 4 | 4 | 4 | 3 | 3 | Partly: one spare bus can be tested per scenario |

## Data used

CapMetro GTFS and GTFS-realtime (positions, trip updates, alerts), City of Austin incidents, airport weather and
OpenStreetMap. Passenger counts are not public per trip, so Ripple counts connections between buses, never riders.
