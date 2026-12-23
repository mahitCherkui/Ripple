# The transit engine

A single Go program (`engine/`, standard library only) that plans, simulates and replays. Why each part is there:

```
recorder ─▶ raw snapshots ─┬─▶ Python pipeline ─▶ delay tables ─┐
                           └─▶ event log ─▶ live state ─▶ view ─┴─▶ planner ─┐
                                    │                        └────▶ twin ───┼─▶ HTTP API, live stream ─▶ website
                                    └─▶ replay of any past moment ──────────┘
```

| Part | Choice | Reason | Rejected |
|---|---|---|---|
| Event store | One append-only file, checksum on every record | One writer, about 300 buses, replay is the main need | Kafka: a cluster to run, for a stream of some twenty events a second |
| Live state | In memory, rebuilt from the log at start | Rebuilds in about a second | Redis: nothing else shares it |
| Geography | Grid index in memory | 2,356 stops | PostGIS: no spatial joins at query time |
| Router | RAPTOR, checked against two other algorithms | Returns every trade-off by number of buses; one trip updates in place | Connection Scan alone: faster for one answer, but gives no trade-offs |
| Delay model | Tables of observed quantiles | Small, quick to sample, 0.9% calibration error on the test day | A neural network: nothing here shows a need for one |
| Live stream | Server-sent events | One-way data, reconnects by itself | WebSockets: two-way, not needed |

## Ideas that matter

**Delay follows the vehicle.** GTFS `block_id` links the trips one bus runs. In the recordings the same bus ran the next
trip in over 99% of the links checked. The chain is built per day over every service running, because buses move between
services mid-block. A layover absorbs a small delay and passes on a large one.

**Same luck on both sides.** Each random draw is a hash of (seed, future, trip, kind). The disrupted and undisturbed days
share their luck, so the difference between them is the disruption, and a seed always gives the same answer.

**Recompute only what changed.** Trips form a graph with no loops: each depends on the same bus's previous trip and the
bus ahead. A disruption is followed through that graph in time order. Tests require the result to equal a full rerun.

**Only what has not happened yet.** A bus that had not reached a stop at its last report had not passed it by then. An
old report says nothing about the time since, so a lost signal does not read as a stuck bus.

**Cancelled buses are left out.** CapMetro announces cancellations in the same feed as its predictions (332 trips on the test
day). The planner and the simulator drop them, unless the bus is seen running anyway.

**The time shown is the time tested.** The "leave by" for a deadline is the departure whose chance was computed, to the half
minute, not a later one that would only just catch the bus.

**Heavy work waits its own turn.** Each simulation uses most cores, so they run three at a time in their own queue. Plans
do not queue behind them, though they share the processor. Before this and the fixes beside it, 1,500 users with distinct
requests waited 2.6 s for a typical reply (`docs/results/load_before_fixes.json`).

**New data without a restart.** Once a minute the engine looks for a newer timetable or delay model and swaps both in
if today's service loads from them. If not, it keeps the old ones and says so in `/v1/health`.

## If it had to grow

Not built, because nothing measured here needs it. For many cities: one process per city, since cities share no trips.
For many readers: replicas fed by the one writer. A reader today sees the log as it was when opened; following it live
is not built.

## Known limits

- One city and about four partial days of recordings, all in one December week before a holiday.
- The delay model does not use weather, crashes or time of day. The arrival model in `models/` does use more.
- The twin matches the day it was tuned on and overstates long delays on a quieter one (see [benchmarks](benchmarks.md)).
- Transfers are treated as independent apart from sharing a bus: traffic that slows a whole street is not modelled.
- CapMetro marks every trip wheelchair accessible and every stop "unknown", so an accessibility filter would tell riders nothing.
- The accuracy page's live check uses a delay model trained on earlier days, but replayed days may be ones it learned from.
- Replays of a past moment do not know which trips were cancelled then. The benchmarks do.
- Walking uses straight lines times 1.3, so it can cross a river where there is no bridge.
- "90% sure" reach assumes the rider always picks the best bus, so it is an upper limit.
- Extra stop time when demand rises is an assumption. No passenger data is public per trip.
- The API listens on this machine only and has no accounts. Put a proxy with TLS and rate limits in front before
  exposing it.
