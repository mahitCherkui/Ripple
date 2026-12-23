"""Tests for the graph forecaster.

The first three are the contract tests from Ripple's tests/test_yours.py, kept
word for word except for one change: GraphWaveNetLite gets the normalizer
(mean=, std=), because the contract asks for raw-mph output and the model can't
know the speed scale otherwise.
"""

import math

import numpy as np
import pandas as pd
import pytest
import torch
from torch.utils.data import DataLoader

from ripple_gnn import conformal, data
from ripple_gnn.harness import (
    LastValueNet,
    Normalizer,
    SpeedTensorDataset,
    evaluate,
    masked_mae,
    masked_pinball,
    train,
)
from ripple_gnn.metr_la import UsualSpeed, week_slot
from ripple_gnn.model import GraphWaveNetLite, transition_supports


def _wave(T=600, N=8, seed=0):
    """A slowdown that travels from segment 0 to 7 every 40 steps, plus noise and 20% missing."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-01-05", periods=T, freq="5min", tz="UTC")
    base = 30 + rng.normal(0, 0.5, (T, N))
    for start in range(0, T, 40):
        for n in range(N):
            base[start + n : start + n + 6, n] -= 15
    df = pd.DataFrame(base, idx, [f"s{i}" for i in range(N)])
    df[df.sample(frac=0.2, random_state=seed).notna()] = np.nan
    A = (np.eye(N) + np.eye(N, k=1)).astype(np.float32)
    return df, A


def test_dataset_and_reference_model_run():
    df, _ = _wave()
    norm = Normalizer.fit(df.to_numpy())
    usual = np.full(df.shape, norm.mean)
    ds = SpeedTensorDataset(df, usual, norm)
    x, y = ds[0]
    assert x.shape == (12, 8, 6) and y.shape == (12, 8)
    out = LastValueNet(norm, 12)(x.unsqueeze(0))
    assert out.shape == (1, 12, 8, 3)
    assert torch.isfinite(masked_mae(out[..., 1], y.unsqueeze(0)))


def test_masked_mae_ignores_missing():
    assert masked_mae(torch.tensor([1.0, 100.0, 3.0]), torch.tensor([1.0, math.nan, 3.0])) == 0


def test_graph_model_beats_last_value_on_a_travelling_wave():
    torch.manual_seed(0)
    df, A = _wave()
    norm = Normalizer.fit(df.to_numpy())
    usual = np.full(df.shape, norm.mean)
    tr = DataLoader(SpeedTensorDataset(df.iloc[:450], usual[:450], norm), 32, shuffle=True)
    te = DataLoader(SpeedTensorDataset(df.iloc[450:], usual[450:], norm), 32)
    supports = [torch.from_numpy(A / A.sum(1, keepdims=True))]
    model = GraphWaveNetLite(supports, num_nodes=8, horizon=12, mean=norm.mean, std=norm.std)
    out = model(next(iter(te))[0])
    assert out.shape[1:] == (12, 8, 3)
    assert (out[..., 0] <= out[..., 1]).all() and (out[..., 1] <= out[..., 2]).all()
    train(model, tr, te, epochs=30)
    ref = evaluate(LastValueNet(norm, 12), te)
    assert evaluate(model, te)["mae_15min"] < ref["mae_15min"]


# ---------------------------------------------------------------- our own checks


def test_untrained_model_predicts_the_usual_speed():
    """The head starts at zero deviation, so a fresh model returns the usual speed."""
    norm = Normalizer(50.0, 10.0)
    x = torch.zeros(2, 12, 5, 6)
    x[..., 2] = 0.5  # usual = 55 mph
    model = GraphWaveNetLite([torch.eye(5)], num_nodes=5, mean=norm.mean, std=norm.std).eval()
    assert torch.allclose(model(x)[..., 1], torch.full((2, 12, 5), 55.0), atol=1e-4)


def test_adaptive_adjacency_rows_sum_to_one():
    model = GraphWaveNetLite([], num_nodes=7)
    a = model.adaptive_adjacency()
    assert a.shape == (7, 7)
    assert torch.allclose(a.sum(1), torch.ones(7), atol=1e-5)


def test_transition_supports_are_row_normalized_both_ways():
    adj = np.array([[0, 1, 0], [0, 0, 2], [0, 0, 0]], dtype=np.float32)
    fwd, bwd = transition_supports(adj)
    assert torch.allclose(fwd.sum(1), torch.ones(3))
    assert torch.allclose(bwd.sum(1), torch.ones(3))
    assert fwd[0, 1] > 0 and bwd[1, 0] > 0  # 0 → 1 forward, 1 → 0 backward


def test_graph_layer_moves_information_along_edges():
    """With only a 0 → 1 edge, changing node 0's input changes node 1's output, not node 2's."""
    torch.manual_seed(0)
    adj = np.array([[0, 1, 0], [0, 0, 0], [0, 0, 0]], dtype=np.float32)
    model = GraphWaveNetLite(transition_supports(adj)[:1], num_nodes=3, adaptive=False, blocks=1).eval()
    for p in model.parameters():
        torch.nn.init.normal_(p, std=0.3)
    x = torch.zeros(1, 12, 3, 6)
    y0 = model(x)[..., 1]
    x[0, :, 0, 0] = 3.0
    d = (model(x)[..., 1] - y0).abs().sum(1)[0]
    assert d[1] > 1e-4
    assert d[2] < 1e-6


def test_pinball_sums_to_one_and_a_half_mae_when_the_range_collapses():
    """With low = mid = high, the three pinball terms add up to (0.1+0.5+0.9)·|e| = 1.5·MAE."""
    y = torch.tensor([[1.0, 2.0, math.nan, 7.0]])
    p = torch.tensor([[2.0, 2.0, 9.0, 4.0]])
    pred = p.unsqueeze(-1).expand(-1, -1, 3)
    assert masked_pinball(pred, y).item() == pytest.approx(1.5 * masked_mae(p, y).item())


def test_last_value_uses_the_latest_real_reading_or_the_usual_speed():
    norm = Normalizer(50.0, 10.0)
    x = torch.zeros(1, 12, 2, 6)
    x[0, :, 0, 0] = torch.linspace(-1, 1, 12)  # node 0: readings, last = 1.0 → 60 mph
    x[0, :8, 0, 1] = 1  # ...but only the first 8 are real → reading 7
    x[0, :, 1, 2] = -0.5  # node 1: nothing real, usual 45 mph
    out = LastValueNet(norm, 3)(x)
    assert out.shape == (1, 3, 2, 3)
    assert out[0, 0, 0, 1].item() == pytest.approx(50 + 10 * float(torch.linspace(-1, 1, 12)[7]))
    assert out[0, 0, 1, 1].item() == pytest.approx(45.0)


def test_conformal_correction_reaches_the_target_coverage():
    g = torch.Generator().manual_seed(0)
    y = torch.randn(4000, 2, 3, generator=g)
    pred = torch.zeros(4000, 2, 3, 3)
    pred[..., 0], pred[..., 2] = -0.2, 0.2  # far too narrow
    c = conformal.fit(pred[:2000], y[:2000])
    cal = conformal.apply(pred[2000:], c)
    inside = ((y[2000:] >= cal[..., 0]) & (y[2000:] <= cal[..., 2])).float().mean()
    assert 0.77 <= inside <= 0.83


def test_week_slot_matches_pandas():
    ts = pd.Timestamp("2012-03-05 07:35")  # a Monday
    unix = int(ts.value // 10**9)
    assert week_slot(np.array([unix]))[0] == 0 * 288 + (7 * 60 + 35) // 5
    assert week_slot(np.array([unix + 6 * 86400]))[0] == 6 * 288 + (7 * 60 + 35) // 5


@pytest.mark.skipif(not (data.PROCESSED / "train.npz").exists(), reason="METR-LA not downloaded")
def test_metr_la_split_is_the_standard_one():
    sizes = {s: len(data.load(s)) for s in data.SPLITS}
    assert sizes == {"train": 23974, "val": 3425, "test": 6850}
    tr, te = data.load("train"), data.load("test")
    assert tr.t0.max() < te.t0.min()  # no future data in training
    u = UsualSpeed.fit(tr)
    assert u.table.shape == (7 * 288, 207) and np.isfinite(u.table).all()


@pytest.mark.skipif(not (data.PROCESSED / "train.npz").exists(), reason="METR-LA not downloaded")
def test_metr_la_timestamps_are_real_five_minute_steps():
    """Guards against a unit bug: window times must be in 2012 and 5 minutes apart."""
    tr = data.load("train")
    first = np.datetime64(int(tr.t0[0]), "s")
    assert np.datetime64("2012-03-01") <= first < np.datetime64("2012-03-02")
    steps = np.diff(tr.t0)
    assert (steps % 300 == 0).all() and np.median(steps) == 300
    # Matches the time-of-day feature the dataset itself ships with.
    tod = (tr.t0 % 86400) / 86400
    assert np.allclose(tod, tr.x[:, -1, 0, 1], atol=1e-6)
