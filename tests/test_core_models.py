"""Tests for the three core methods: Viterbi decoding, the graph model, synthetic control.

They are deliberately strict: they check behaviour you will be asked about in interviews.
The graph-model test skips until GraphWaveNetLite is wired to the research/metr_la model.
"""

import numpy as np
import pandas as pd
import pytest
import torch

from models.forecast_gnn import (
    HORIZON_STEPS,
    GraphWaveNetLite,
    LastValueNet,
    Normalizer,
    SpeedTensorDataset,
    masked_mae,
)
from models.impact import SameHourBaseline, SyntheticControl
from pipeline.matching import viterbi


def _skip_if_todo(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except NotImplementedError as e:
        pytest.skip(f"not implemented yet: {e}")


# ------------------------------------------------------------------- 1. map matching


def test_viterbi_prefers_the_consistent_path():
    """Point 2 sits closer to the frontage road (state 1), but the only plausible
    transitions keep the bus on the highway (state 0)."""
    log_emit = [np.log([0.9, 0.1]), np.log([0.4, 0.6]), np.log([0.9, 0.1])]
    stay = np.log([[0.95, 0.05], [0.05, 0.95]])
    path = _skip_if_todo(viterbi, log_emit, [stay, stay])
    assert path == [0, 0, 0]


def test_viterbi_handles_changing_candidate_counts():
    log_emit = [np.log([1.0]), np.log([0.2, 0.3, 0.5]), np.log([0.5, 0.5])]
    t1 = np.log([[0.1, 0.1, 0.8]])
    t2 = np.log([[0.5, 0.5], [0.5, 0.5], [0.1, 0.9]])
    assert _skip_if_todo(viterbi, log_emit, [t1, t2]) == [0, 2, 1]


# ------------------------------------------------------------------- 2. graph model


def _wave(T=600, N=8, seed=0):
    """Congestion that travels downstream one segment per step: a graph model should
    learn it, a last-value model cannot."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-01-05", periods=T, freq="5min", tz="UTC")
    base = 30 + rng.normal(0, 0.5, (T, N))
    for start in range(0, T, 40):
        for n in range(N):
            base[start + n : start + n + 6, n] -= 15
    df = pd.DataFrame(base, index=idx, columns=[f"s{i}" for i in range(N)])
    df[df.sample(frac=0.2, random_state=seed).notna()] = np.nan  # 20% missing
    A = np.eye(N, dtype=np.float32) + np.eye(N, k=1, dtype=np.float32)
    return df, A


def test_dataset_and_reference_model_run():
    df, _ = _wave()
    norm = Normalizer.fit(df.to_numpy())
    usual = np.full(df.shape, norm.mean, dtype=np.float32)
    ds = SpeedTensorDataset(df, usual, norm)
    x, y = ds[0]
    assert x.shape == (12, 8, 6) and y.shape == (12, 8)
    out = LastValueNet(norm, 12)(x.unsqueeze(0))
    assert out.shape == (1, 12, 8, 3)
    assert torch.isfinite(masked_mae(out[..., 1], y.unsqueeze(0)))


def test_masked_mae_ignores_missing():
    y = torch.tensor([1.0, float("nan"), 3.0])
    assert masked_mae(torch.tensor([1.0, 100.0, 3.0]), y) == 0


def test_graph_model_beats_last_value_on_a_travelling_wave():
    from torch.utils.data import DataLoader

    from models.forecast_gnn import evaluate, train

    df, A = _wave()
    norm = Normalizer.fit(df.to_numpy())
    usual = np.full(df.shape, norm.mean, dtype=np.float32)
    tr = DataLoader(SpeedTensorDataset(df.iloc[:450], usual[:450], norm), batch_size=32, shuffle=True)
    te = DataLoader(SpeedTensorDataset(df.iloc[450:], usual[450:], norm), batch_size=32)
    supports = [torch.from_numpy(A / A.sum(1, keepdims=True))]
    model = _skip_if_todo(GraphWaveNetLite, supports, num_nodes=8, horizon=12, mean=norm.mean, std=norm.std)
    out = model(next(iter(te))[0])
    assert out.shape[1:] == (12, 8, 3)
    assert (out[..., 0] <= out[..., 1]).all() and (out[..., 1] <= out[..., 2]).all()
    train(model, tr, te, epochs=30)
    ref = evaluate(LastValueNet(norm, 12), te)
    got = evaluate(model, te)
    assert got[f"mae_{min(HORIZON_STEPS)}min"] < ref[f"mae_{min(HORIZON_STEPS)}min"]


# ------------------------------------------------------------------- 3. crash impact


def _panel(effect=-10.0, seed=0):
    """12 segments sharing a daily rush-hour pattern; segment 0 gets a crash at 17:30."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-12-01 21:00", periods=48, freq="5min", tz="UTC")
    rush = 8 * np.sin(np.linspace(0, np.pi, 48))
    rows = []
    for s in range(12):
        level = 25 + rng.normal(0, 3)
        y = level - rush * rng.uniform(0.8, 1.2) + rng.normal(0, 0.7, 48)
        if s == 0:
            y[30:40] += effect
        rows += [(f"seg{s}", t, v, 300.0) for t, v in zip(idx, y, strict=True)]
    speeds = pd.DataFrame(rows, columns=["segment_id", "block", "speed_mph", "length_m"])
    return speeds, idx


def test_synthetic_control_recovers_a_known_effect_and_finds_none_in_placebo():
    speeds, idx = _panel(effect=-10.0)
    segs = pd.DataFrame({"segment_id": [f"seg{i}" for i in range(12)], "length_m": 300.0,
                         "coords": [[(-97.74 + 0.03 * i, 30.27)] * 2 for i in range(12)]})
    sc = _skip_if_todo(SyntheticControl, speeds, segs)
    obs = speeds[speeds["segment_id"] == "seg0"].set_index("block")["speed_mph"].iloc[30:40]
    est = _skip_if_todo(sc.estimate, "crash", "seg0", 300.0, idx[30], idx[39], obs)
    gap = est.gap_mph.mean()
    assert gap == pytest.approx(-10.0, abs=2.0)
    assert est.low <= est.minutes_lost <= est.high

    placebo_speeds, _ = _panel(effect=0.0, seed=1)
    sc0 = SyntheticControl(placebo_speeds, segs)
    obs0 = placebo_speeds[placebo_speeds["segment_id"] == "seg0"].set_index("block")["speed_mph"].iloc[30:40]
    est0 = sc0.estimate("placebo", "seg0", 300.0, idx[30], idx[39], obs0)
    assert abs(est0.gap_mph.mean()) < 1.5


def test_same_hour_baseline_runs():
    speeds, idx = _panel(effect=0.0)
    days = pd.concat([speeds.assign(block=speeds["block"] + pd.Timedelta(days=7 * k)) for k in range(4)])
    base = SameHourBaseline(days, crash_blocks=set())
    obs = speeds[speeds["segment_id"] == "seg0"].set_index("block")["speed_mph"].iloc[30:40]
    obs.index = obs.index + pd.Timedelta(days=28)
    est = base.estimate("x", "seg0", 300.0, obs.index[0], obs.index[-1], obs)
    assert abs(est.gap_mph.mean()) < 2.0
