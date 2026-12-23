"""The training entry point, end to end on the committed sample (about 30 s).

The pieces (blend, conformal, registry) have their own tests; this pins down how main wires them:
what it writes, that the shipped bundle is well formed, and that the blend never uses the future.
"""

import json
import pickle
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from evaluation import score_arrivals
from models import blend
from pipeline.build import build

SAMPLE = Path(__file__).resolve().parents[1] / "data" / "sample" / "raw"
pytestmark = pytest.mark.skipif(not SAMPLE.exists(), reason="no committed sample")


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    root = tmp_path_factory.mktemp("train")
    lake_root, model = root / "lake", root / "models" / "arrival_gbm.pkl"
    build(SAMPLE, lake_root)
    out = root / "arrivals.json"
    score_arrivals.main(["--raw", str(SAMPLE), "--lake", str(lake_root), "--out", str(out),
                         "--model", str(model)])
    return {"results": json.loads(out.read_text()), "model": model, "lake": lake_root}


def test_head_to_head_scores_every_source_on_the_same_rows(run):
    overall = run["results"]["head_to_head"]["overall"]
    assert set(overall) >= {"ripple", "model_only", "physics", "capmetro"}
    assert len({v["n"] for v in overall.values()}) == 1 and overall["ripple"]["n"] > 0
    cov = run["results"]["head_to_head"]["coverage_80"]
    assert 0.5 < cov <= 1.0


def test_shipped_bundle_is_well_formed(run):
    bundle = pickle.loads(run["model"].read_bytes())
    assert set(bundle) >= {"model", "q_norm", "blend_w"}
    assert all(0.0 <= w <= 1.0 for w in bundle["blend_w"].values())
    assert all(q >= 0.0 for q in bundle["q_norm"].values())  # a negative q shrinks ranges below the model's own


def test_first_run_becomes_champion_and_is_served(run):
    reg = run["results"]["model_registry"]
    assert reg["decision"]["promoted"] and reg["champion"] == reg["registered"]
    champ = run["model"].parent / "registry" / reg["champion"] / "model.pkl"
    assert champ.read_bytes() == run["model"].read_bytes()


def test_blend_never_uses_the_future(run):
    t = pd.read_parquet(run["lake"] / "arrival_test_rows.parquet")
    start = t["issued_at"].min()
    early = t[t["issued_at"] < start + blend.WARMUP]
    # nothing is known before the warm-up ends, so those rows are the model alone
    assert len(early) and (early["ml_predicted"] == early["ml_model_predicted"]).all()
    # and any shift that happens moves the model toward CapMetro, never past it
    shift = (t["ml_predicted"] - t["ml_model_predicted"]).dt.total_seconds()
    gap = (t["capmetro"] - t["ml_model_predicted"]).dt.total_seconds()
    ok = gap.notna()
    assert (np.abs(shift[ok]) <= np.abs(gap[ok]) + 1e-6).all()
    assert (np.sign(shift[ok & (shift != 0)]) == np.sign(gap[ok & (shift != 0)])).all()
