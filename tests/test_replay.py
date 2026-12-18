"""Replay: the same recorded hour must give the same tables every time.

This is what makes "test a new model on last week's crashes exactly as they happened"
trustworthy. Uses the committed one-hour sample of real CapMetro data.
"""

from pathlib import Path

import pandas as pd
import pytest

from pipeline import lake
from pipeline.build import build

SAMPLE = Path(__file__).resolve().parents[1] / "data" / "sample" / "raw"


@pytest.mark.skipif(not SAMPLE.exists(), reason="no committed sample")
def test_same_hour_same_tables(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    stats_a = build(SAMPLE, a)
    stats_b = build(SAMPLE, b)
    for k in ("matched_pings", "segment_speeds", "actual_arrivals", "official_predictions"):
        assert stats_a[k] == stats_b[k] > 0
    for table in ("matched_pings", "segment_speeds", "actual_arrivals"):
        x = lake.read(table, a)
        y = lake.read(table, b)
        pd.testing.assert_frame_equal(x, y)


@pytest.mark.skipif(not SAMPLE.exists(), reason="no committed sample")
def test_sample_matches_most_points(tmp_path):
    stats = build(SAMPLE, tmp_path / "lake")
    assert stats["off_route_pct"] < 15, "map matching got much worse on real data"
    assert stats["actual_arrivals"] > 500
