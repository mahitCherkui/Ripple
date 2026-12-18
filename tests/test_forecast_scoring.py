import numpy as np
import pandas as pd

from evaluation.score_forecast import build_rows, last_known
from models.arrival import BLOCK_KNOWN_AFTER


def _speeds(hours=4, n=3, seed=0):
    rng = np.random.default_rng(seed)
    blocks = pd.date_range("2026-12-01 18:00", periods=hours * 12, freq="5min", tz="UTC")
    rows = []
    for s in range(n):
        level = 20 + 5 * s + np.cumsum(rng.normal(0, 0.5, len(blocks)))  # slowly drifting: persistence wins
        rows += [(f"s{s}", b, v, 1) for b, v in zip(blocks, level, strict=True)]
    return pd.DataFrame(rows, columns=["segment_id", "block", "speed_mph", "n_buses"])


def test_last_known_respects_knowledge_time():
    sp = _speeds(1, 1)
    t = sp["block"].iloc[6]
    lk = last_known(sp, pd.DatetimeIndex([t]))
    newest_allowed = t - BLOCK_KNOWN_AFTER
    expected = sp[sp["block"] <= newest_allowed].iloc[-1]
    assert lk.iloc[0]["last_mph"] == expected["speed_mph"]
    assert lk.iloc[0]["age_min"] >= 7.5


def test_rows_only_score_observed_targets():
    sp = _speeds(3, 2)
    sp = sp.drop(sp.index[1::3])  # missing blocks are never scored
    rows = build_rows(sp)
    assert set(rows["horizon_min"]) == {15, 30, 60}
    observed = set(zip(sp["segment_id"], sp["block"], strict=True))
    assert all((s, b) in observed for s, b in zip(rows["segment_id"], rows["target_block"], strict=True))
