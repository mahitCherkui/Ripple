"""Live loop on the committed sample: one tick, as of the sample's end, without a model."""

import json
from pathlib import Path

import pandas as pd
import pytest

from evaluation.contract import check
from evaluation.live import LiveState, SwapLock, tick
from pipeline import lake
from pipeline.build import build

SAMPLE = Path(__file__).resolve().parents[1] / "data" / "sample" / "raw"


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("lake")
    build(SAMPLE, root)
    return root


@pytest.mark.skipif(not SAMPLE.exists(), reason="no committed sample")
def test_tick_writes_fresh_complete_arrivals(built, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # the swap lock lives under ./data/export
    end = lake.read("pings", built)["fetched_at"].max()
    state = LiveState(SAMPLE, built, tmp_path / "no_model.pkl")
    out = tmp_path / "export"

    # a stale file from an earlier tick must disappear: the folder is swapped whole
    (out / "arrivals").mkdir(parents=True)
    (out / "arrivals" / "stale_stop.json").write_text("{}")

    info = tick(state, out, now=end + pd.Timedelta(seconds=5))
    assert info["status"] == "ok"
    assert info["data_age_s"] <= 60
    assert info["stops_with_arrivals"] > 50
    files = list((out / "arrivals").glob("*.json"))
    assert len(files) == info["stops_with_arrivals"]
    assert not (out / "arrivals" / "stale_stop.json").exists()
    one = json.loads(files[0].read_text())
    assert one["arrivals"] and all(a["ripple"]["predicted"] >= one["generated_at"] for a in one["arrivals"])
    assert not any(p.name.endswith(".tmp") for p in out.rglob("*"))  # atomic writes left no debris
    report = check(out)  # what the website reads matches the published schemas
    assert report["ok"], report["errors"]


def test_swap_lock_is_exclusive(tmp_path):
    p = str(tmp_path / "lock")
    with SwapLock(p), pytest.raises(TimeoutError), SwapLock(p, wait_s=0.3):
        pass
    with SwapLock(p):  # released after use
        pass
