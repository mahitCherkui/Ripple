# METR-LA results

Generated 2026-12-18T02:26:27+00:00 on arm64 Darwin, torch 2.16.0, device mps.

## Test error (mph)

| Model | MAE 15 / 30 / 60 min | RMSE 15 / 30 / 60 | MAPE 15 / 30 / 60 |
|---|---|---|---|
| Same as now (last value) | 3.48 / 4.18 / 5.33 | 6.38 / 7.99 / 10.26 | 8.57% / 10.78% / 14.41% |
| Usual for this time of week | 4.19 / 4.19 / 4.19 | 7.85 / 7.85 / 7.85 | 13.03% / 13.03% / 13.03% |
| **Ripple gwnet** (313,392 params) | 2.70 / 3.06 / 3.48 | 5.13 / 6.08 / 7.11 | 6.94% / 8.40% / 10.17% |
| **Ripple no_graph** (260,100 params) | 2.87 / 3.38 / 4.05 | 5.65 / 6.89 / 8.27 | 7.80% / 9.95% / 12.74% |
| DCRNN (Li et al., 2018), published | 2.77 / 3.15 / 3.60 | 5.38 / 6.45 / 7.60 | 7.30% / 8.80% / 10.50% |
| Graph WaveNet (Wu et al., 2019), published | 2.69 / 3.07 / 3.53 | 5.15 / 6.22 / 7.37 | 6.90% / 8.37% / 10.01% |

Plan target: MAE at most 2.91 / 3.31 / 3.78 (within 5% of DCRNN).

## 80% range

| Model | Coverage raw 15 / 30 / 60 | Coverage calibrated | Width calibrated (mph) |
|---|---|---|---|
| gwnet | 79.1% / 79.4% / 79.1% | 80.5% / 80.7% / 81.0% | 8.3 / 9.3 / 10.5 |
| no_graph | 82.0% / 82.0% / 82.4% | 80.0% / 80.2% / 80.1% | 8.8 / 10.3 / 12.2 |

Target: 77–83%. Calibrated on the validation split with conformalized quantile regression.

## Sensors with no data

20% of sensors hidden from the whole input hour, seed 2026. MAE on those sensors only:

| Model | MAE 15 / 30 / 60 min |
|---|---|
| Same as now (last value) | 4.28 / 4.53 / 5.19 |
| Usual for this time of week | 4.18 / 4.20 / 4.20 |
| Ripple gwnet | 3.22 / 3.39 / 3.66 |
| Ripple no_graph | 4.06 / 4.19 / 4.54 |
