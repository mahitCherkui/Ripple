# Ripple speed forecaster on METR-LA

Ripple's graph neural network (GNN) speed forecaster, trained and tested on METR-LA, the standard
traffic benchmark, before Austin bus-GPS speeds exist in volume. It predicts each
road segment's speed 15, 30 and 60 minutes ahead, with an 80% range.

## Results

Test split (6,850 windows, never seen in training or calibration), trained 40 epochs on an M5 Pro GPU (about 45 min).
Full tables: [`results/metr_la.md`](results/metr_la.md); raw numbers: [`results/metr_la.json`](results/metr_la.json).

| Model | MAE 15 / 30 / 60 min (mph) |
|---|---|
| Same as now (last value) | 3.48 / 4.18 / 5.33 |
| Usual for this time of week | 4.19 / 4.19 / 4.19 |
| **Ripple GNN** (313k params) | **2.70 / 3.06 / 3.48** |
| Ripple, graph layers removed | 2.87 / 3.38 / 4.05 |
| DCRNN (Li et al., 2018), published | 2.77 / 3.15 / 3.60 |
| Graph WaveNet (Wu et al., 2019), published | 2.69 / 3.07 / 3.53 |

- **Plan target met:** at most 2.91 / 3.31 / 3.78. The model beats published DCRNN at every horizon and is level with published Graph WaveNet.
- **The graph matters:** removing it costs 0.17 / 0.32 / 0.57 mph, and the gap grows with the horizon, because congestion travels along roads.
- **80% range:** after conformal calibration on the validation split, test coverage is 80.5% / 80.7% / 81.0% (target 77–83%), with widths of 8.3 / 9.3 / 10.5 mph.
- **Sensors with no data:** with 20% of sensors hidden for the whole input hour, MAE on those sensors is 3.22 / 3.39 / 3.66, against 4.18–4.20 for the usual-speed baseline. This is the case that matters for Austin streets with no bus on them.

One honest note: the first training run had a timestamp-unit bug, so every window was dated January 1970 and the time features were noise. It still scored 2.74 / 3.15 / 3.66, but those numbers were thrown away. The fix and a regression test are in commit d82f708, and all numbers above come from the rerun. One seed only; published papers average several runs.


## Run it

```bash
cd research/metr_la
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m ripple_gnn.train                  # downloads METR-LA (~220 MB) on first run
.venv/bin/python -m ripple_gnn.train --name no_graph --no-graph   # ablation
.venv/bin/python -m ripple_gnn.evaluate               # writes results/metr_la.{json,md}
.venv/bin/python -m pytest
```

Training uses the Apple GPU (MPS) or CUDA when present, and the CPU otherwise.
The trained weights (`checkpoints/`) and the data (`data/`) are git-ignored and
rebuilt by the commands above.

## Data and the honesty rules

- **METR-LA**: 207 freeway loop detectors in Los Angeles, March to June 2012,
  speed every 5 minutes, using the windows DCRNN published (12 steps in, 12 out).
- **Split by date, never shuffled across time.** The earliest 70% of the period
  trains, the next 10% validates, and the last 20% tests: 23,974 / 3,425 / 6,850
  windows. A test checks that every training window comes before every test window.
- **Missing readings** (speed 0) are flagged as missing in the input and left out
  of every loss and metric, the same way the published results do it.
- **"Usual speed"** for each sensor and 5-minute slot of the week comes from the
  training period only.
- The test split is used once, by `evaluate`. Model choice (best epoch) uses
  validation, and so does the range calibration.

## How the model works

`ripple_gnn/model.py`, about 300k parameters:

1. **Input**, per sensor and per step of the last hour: speed (normalized),
   whether that reading is real, the usual speed for that time of week, time of
   day as sin/cos, and a weekend flag. This is the same 6-channel contract as
   Ripple's `models/forecast_gnn.py`.
2. **Time layers.** Gated dilated causal convolutions, `tanh(conv) · sigmoid(conv)`,
   with dilations 1, 2, 1, 2, … Eight layers see 13 steps, the whole input hour.
3. **Graph layers.** After each time layer, a diffusion convolution mixes every
   sensor with its neighbors up to two hops away, along three graphs: the road
   graph forward (upstream → downstream), the road graph backward, and an
   **adaptive graph** `softmax(relu(E1·E2ᵀ))` learned from node embeddings. The
   adaptive graph finds links the road map doesn't show.
4. **Output.** Skip connections from every layer feed a small head that
   predicts, for all 12 future steps at once, the **deviation from the usual
   speed** as three quantiles (0.1, 0.5, 0.9). low and high are built as
   `mid ∓ softplus(·)`, so the range can never be inverted.
5. **Training.** Pinball (quantile) loss over real targets only. Adam with
   cosine learning-rate decay, gradient clipping and dropout 0.3, keeping the epoch
   with the lowest validation error. During training, 10% of sensors are hidden
   for the whole input hour of each window, so the model learns to fill in
   segments with no data. That's the normal case for Austin, where most streets
   have no bus on them at any moment.
6. **Honest ranges.** The raw 0.1–0.9 quantiles are then calibrated on the
   validation split with conformalized quantile regression: each horizon's range
   is widened or narrowed so that about 80% of validation values fall inside.

## Questions an interviewer will ask

- **Why a graph network instead of something simpler?** Traffic moves along
  roads. A slowdown downstream reaches the sensors behind it minutes later, so a
  sensor's own history is not enough. The `no_graph` ablation has the same model
  with the graph layers removed, and the results table shows what the graph adds
  at each horizon.
- **What does it do on a segment with no data?** It reads the observed mask, so
  missing isn't mistaken for 0 mph, and it fills the segment in from its neighbors
  and the usual speed. The "sensors with no data" table measures exactly that on
  test, against both baselines.
- **How do you know there's no leakage?** The split is by date and checked in
  a test, the usual-speed table and normalizer use training data only, and the
  test split is scored once.
- **Why quantiles instead of one number?** A rider needs to know how sure the
  prediction is. The calibrated range is checked against the plan's 77–83% target.

## Files

```
ripple_gnn/
  data.py       download, convert to arrays, standard split
  harness.py    the shared contract: features, masked losses, LastValueNet
                (mirrors models/forecast_gnn.py; import from there after merging)
  metr_la.py    METR-LA windows, usual-speed table, metrics
  model.py      GraphWaveNetLite
  conformal.py  range calibration
  train.py      training CLI
  evaluate.py   test-set scoring → results/
tests/test_gnn.py
results/        metr_la.json, metr_la.md, per-epoch logs
```

## References

- Li, Yu, Shahabi, Liu. *Diffusion Convolutional Recurrent Neural Network: Data-Driven Traffic Forecasting.* ICLR 2018.
- Wu, Pan, Long, Jiang, Zhang. *Graph WaveNet for Deep Spatial-Temporal Graph Modeling.* IJCAI 2019.
- Romano, Patterson, Candès. *Conformalized Quantile Regression.* NeurIPS 2019.
