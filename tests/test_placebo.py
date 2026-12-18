"""The made-up crash test, on a day when the whole city slows down (rain), with no crash.

A sound crash-impact method should find ~0 delay. "Same street, same hour on normal days"
blames the rain on the fake crash; synthetic control, which compares with other streets
on the *same* day, does not. This is the answer to "how do you know the crash caused it?"
"""

import numpy as np
import pandas as pd

from evaluation.placebo import run_placebo
from models.impact import SameHourBaseline, SyntheticControl


def rainy_week(seed=3, days=4, n=24):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-12-01 12:00", periods=96, freq="5min", tz="UTC")
    rush = 8 * np.sin(np.linspace(0, np.pi, len(idx)))
    rows = []
    for d in range(days):
        t = idx + pd.Timedelta(days=d)
        shock = -6.0 if d == days - 1 else 0.0  # the last day: rain everywhere
        for s in range(n):
            y = 25 + 3 * np.sin(s) - rush * (0.8 + 0.04 * ((s * 7) % 10)) + shock + rng.normal(0, 1, len(idx))
            rows += [(f"s{s}", tt, v) for tt, v in zip(t, y, strict=True)]
    speeds = pd.DataFrame(rows, columns=["segment_id", "block", "speed_mph"])
    segs = pd.DataFrame({
        "segment_id": [f"s{i}" for i in range(n)],
        "length_m": 300.0,
        "coords": [[(-97.9 + 0.02 * (i % 8), 30.2 + 0.02 * (i // 8))] * 2 for i in range(n)],
    })
    rain = speeds[speeds["block"] >= idx[0] + pd.Timedelta(days=days - 1)]
    starts = rain["block"].drop_duplicates().iloc[30:80].to_numpy()
    placebos = pd.DataFrame({"segment_id": rng.choice(segs["segment_id"], 25), "start": rng.choice(starts, 25)})
    return speeds, segs, placebos


def test_synthetic_control_is_not_fooled_by_rain_but_the_baseline_is():
    speeds, segs, placebos = rainy_week()
    sc = run_placebo(SyntheticControl(speeds, segs), placebos, speeds, segs)
    base = run_placebo(SameHourBaseline(speeds, set()), placebos, speeds, segs)
    assert sc.n >= 20
    assert abs(sc.median_minutes_lost) < 0.3
    assert sc.zero_in_range >= 0.6
    assert base.median_minutes_lost > 1.0  # blames the rain on the fake crash
    assert base.zero_in_range < 0.2
