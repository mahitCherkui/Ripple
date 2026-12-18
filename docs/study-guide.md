# Study guide: the three core methods

The plan says interviewers will ask about map matching, the graph model, and the crash-impact
method in detail. Agents built them, so you need to know them well enough to rebuild them on
a whiteboard. This guide covers each one: where it lives, how it works, how it's tested, and
the questions to expect.

```bash
pytest tests/test_hmm.py tests/test_core_models.py tests/test_placebo.py -v
```

## 1. HMM map matching (`pipeline/matching.py`, `pipeline/detours.py`)

**Where it's used:** route projection handles about 93% of GPS points, since every ping names
its trip. The rest (detours, deadheads, bad fixes) go to `HMMMatcher` on the OpenStreetMap
street graph (`scripts/download_streets.py`).

**How it works:**
- **Candidates:** every street edge within 50 m of the point, found with a 100 m grid index
  (`StreetGraph.near`), nearest 8 kept.
- **Emission:** a Gaussian on the distance to the edge. σ is estimated from real on-route
  residuals as 1.4826 × MAD, which robustly ignores the few huge offsets.
- **Transition:** `exp(-|straight-line − driving distance| / β)`. Driving distance is the
  shortest path on the directed graph from one snapped position to the next.
- **Decoding:** Viterbi in log space. When nothing is reachable, the chain breaks and
  restarts instead of forcing a path.
- **Cost control:** at most K = 8 candidates per point, and each Dijkstra is cut off at
  80 mph × Δt + 100 m. Shortest paths are cached per source node within a step.

**Tests:**
- `test_frontage_road_does_not_steal_highway_points`: three fixes sit closer to a parallel
  frontage road, the nearest-edge answer is wrong for all three, and the HMM keeps them on the
  highway.
- Also covered: following a turn at an intersection, breaking the chain, robust σ, and route
  distance.

**Questions to expect:**
- *Why does the transition term fix frontage roads?* Reaching the frontage road and coming
  back means driving to the next ramp, so the driving distance far exceeds the straight-line
  distance.
- *What changes at 15 s sampling vs 1 s?* Between fixes a bus can cross several
  intersections, so many paths have similar lengths. β and the cutoff matter more, and the
  emission does more of the work.
- *Complexity?* O(T · K²) transition scores, with at most K Dijkstras per step, each bounded
  by the cutoff.
- *How would you validate it?* Hand-check 20 trips on a map. `pipeline.detours.agreement`
  also compares the HMM with route projection on on-route points: they should agree within a
  few metres.

## 2. Graph neural network (`models/forecast_gnn.py`; the model is built on eedf's branch in `research/metr_la/`)

**The harness (here):** `SpeedTensorDataset` (12 steps in, 12 out; features: speed, observed
mask, usual speed, time of day, weekend), masked MAE and pinball losses that never score
filled-in values, a training loop with early stopping, and a `LastValueNet` reference.

**The model (eedf's branch):** Graph WaveNet-style. Gated dilated temporal convolutions,
diffusion graph convolutions over forward and backward adjacency, plus an adaptive adjacency
learned from node embeddings, with residual and skip connections. It outputs low/mid/high per
step. It's benchmarked on METR-LA against DCRNN (2.77 / 3.15 / 3.60 mph MAE at 15 / 30 /
60 min; target ≤ 2.91 / 3.31 / 3.78).

**Questions to expect:**
- *What does it do on a street with no buses?* It gets the mask, the usual speed, and
  neighbours through the graph convolution. Show it with the hidden-segments test.
- *Why a GNN instead of something simpler?* Only if the ablation says so. Weights are shared
  across segments and congestion propagates through the graph, and
  `test_graph_model_beats_last_value_on_a_travelling_wave` is the toy version of that claim.

## 3. Synthetic control (`models/impact.py`, `evaluation/placebo.py`)

**How it works:**
1. **Donors:** segments at least 1 mile away (so the crash can't spread into them), with data
   before and after, whose pre-crash correlation with the crash street is at least 0.3. The
   top 20 are kept.
2. **Weights:** w ≥ 0, Σw = 1, fit on the 2 hours before the crash with a small ridge penalty
   (SLSQP). The **de-meaned** variant (Doudchenko & Imbens; Ferman & Pinto) matches movements,
   then adds back the crash street's own level. A 45 mph arterial can't be a convex mix of
   20 mph streets, but its ups and downs can.
3. **Counterfactual** = own pre-level + (donors − their pre-levels) · w. Effect = observed −
   counterfactual, turned into minutes lost across the segment.
4. **Range:** placebo-in-space. Re-run the whole procedure pretending each donor was the
   crashed street, and use conformal order statistics on those noise effects, so the range is
   valid with few donors.

**Evidence (`tests/test_placebo.py`):** on a rainy day with no crash, made-up crash times give:

| Method | Median "delay" found | 80% range contains 0 |
|---|---|---|
| Same street, same hour, other days | +1.8 min (blames the rain) | 0% |
| Synthetic control | ≈ 0.0 min | ~73% |

**Questions to expect:**
- *How do you know the crash caused the delay?* The counterfactual comes from other streets
  on the same day, so citywide shocks (rain, a game, a holiday) cancel. Placebo times give
  about zero, and placebo streets give the range.
- *What if the slowdown spreads into the donors?* That's why there's a 1-mile minimum. You
  could also exclude donors near other active incidents (the `exclude` argument).
- *Why de-meaned?* Different streets run at different levels. Pure synthetic control can only
  interpolate within the donors' range of levels.

## Other questions to be ready for (from the plan)

- **How did you stop future information from leaking?** Every row has a knowledge time. Speed
  blocks count as known only 7.5 minutes after they start (`SpeedLookup.as_of`). `censor_at`
  handles crash durations. Splits are by date, and `assert_no_future` runs inside the replay.
  Details are in `docs/design.md`.
- **Does Ripple beat CapMetro?** Not yet, on an hour of data. See `docs/results.md`, including
  the ablation that removed the "trip pace" idea.
