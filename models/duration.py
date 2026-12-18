"""How long will this crash last?

Label: minutes from when the report was published to when it left the feed (ARCHIVED).
That is "how long the city listed it", which may differ from when the road cleared;
docs/design.md discusses why it is still the right target for a rider alert.

* Simple version, CategoryMedian: the typical duration for that report type.
* Advanced version, SurvivalDurationModel: a random survival forest. Survival models use
  reports that have not ended yet (right-censored) instead of throwing them away, and
  give a whole distribution, so we get a median *and* an honest range, and can answer the
  live question "it has been open 20 minutes; how much longer?" with conditional survival.

    python -m models.duration          # trains, scores on later years, writes results
"""

from __future__ import annotations

import argparse
import json
import logging
import pickle
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("ripple.duration")
TZ = "America/Chicago"
CAP_MIN = 720.0  # reports open > 12 h are treated as censored at 12 h (stale listings)
MIN_MIN = 1.0
BULK_ARCHIVE_MIN = 15  # reports sharing one exact end time = a cleanup job

CATEGORY = {
    "Crash Urgent": "crash_urgent",
    "COLLISION WITH INJURY": "crash_injury",
    "AUTO/ PED": "crash_injury",
    "COLLISION": "crash",
    "Crash Service": "crash_minor",
    "COLLISION/PRIVATE PROPERTY": "crash_minor",
    "COLLISN/ LVNG SCN": "crash_hit_and_run",
    "Traffic Hazard": "hazard",
    "TRFC HAZD/ DEBRIS": "hazard",
    "Traffic Impediment": "hazard",
    "BLOCKED DRIV/ HWY": "blocked",
    "Stalled Vehicle": "stalled",
    "zSTALLED VEHICLE": "stalled",
    "LOOSE LIVESTOCK": "livestock",
    "VEHICLE FIRE": "fire",
}
CATEGORIES = sorted(set(CATEGORY.values()) | {"other"})
TOP_ISSUES = sorted(CATEGORY)  # raw labels also carry which dispatch system filed them


def prepare(df: pd.DataFrame, now: pd.Timestamp | None = None) -> pd.DataFrame:
    """Rows -> features, duration and event flag. Works on history or live snapshots."""
    d = pd.DataFrame(index=df.index)
    pub = pd.to_datetime(df["published_date"], utc=True)
    end = pd.to_datetime(df["traffic_report_status_date_time"], utc=True)
    status = df["traffic_report_status"].fillna("")
    local = pub.dt.tz_convert(TZ)
    d["published"] = pub
    d["category"] = df["issue_reported"].map(CATEGORY).fillna("other")
    d["issue"] = df["issue_reported"].where(df["issue_reported"].isin(TOP_ISSUES), "other")
    d["hour"] = local.dt.hour
    d["dow"] = local.dt.day_of_week
    d["month"] = local.dt.month
    d["lat"] = df["latitude"]
    d["lon"] = df["longitude"]
    d["agency"] = df.get("agency", pd.Series("", index=df.index)).fillna("").str.strip()
    d["address"] = df.get("address", pd.Series("", index=df.index)).fillna("").str.upper()

    now = now or pub.max()
    d["status_time"] = end
    archived = status.eq("ARCHIVED") & end.notna()
    duration = np.where(
        archived, (end - pub).dt.total_seconds() / 60, (now - pub).dt.total_seconds() / 60
    )
    d["duration_min"] = duration
    d["event"] = archived.to_numpy()

    # Data-quality rules (found by profiling the history, see docs/design.md):
    # 1. Unknown status (1,693 rows from 2018-03): neither ended nor open; drop.
    known = status.isin(["ARCHIVED", "ACTIVE"])
    # 2. Bulk archive jobs: thousands of reports closed at the same instant by a cleanup
    #    (e.g. 3,871 at 2018-05-18 01:00 UTC). Their end time is the job, not the road.
    shared = end.map(end.value_counts()).fillna(0)
    bulk = archived & (shared >= BULK_ARCHIVE_MIN)
    # 3. Negative durations are clock or edit errors.
    d = d[known & ~bulk & (d["duration_min"] >= 0)]
    # administrative censoring: very long listings are mostly forgotten reports
    long = d["duration_min"] > CAP_MIN
    d.loc[long, "duration_min"] = CAP_MIN
    d.loc[long, "event"] = False
    d = d[(d["duration_min"] >= MIN_MIN) & d["lat"].notna()]
    d = d[d["lat"].between(29.9, 30.8) & d["lon"].between(-98.2, -97.3)]
    return d


def censor_at(d: pd.DataFrame, cutoff) -> pd.DataFrame:
    """What was knowable at `cutoff`: reports still open then are censored there.

    Without this, a report published just before the train/test boundary would hand the
    training set its end time, which lies in the test period.
    """
    cutoff = pd.Timestamp(cutoff, tz="UTC") if pd.Timestamp(cutoff).tz is None else pd.Timestamp(cutoff)
    d = d[d["published"] < cutoff].copy()
    open_then = d["event"] & (d["status_time"] > cutoff)
    d.loc[open_then, "duration_min"] = (cutoff - d.loc[open_then, "published"]).dt.total_seconds() / 60
    d.loc[open_then, "event"] = False
    return d[d["duration_min"] >= MIN_MIN]


def design_matrix(d: pd.DataFrame) -> pd.DataFrame:
    X = pd.DataFrame(index=d.index)
    for c in CATEGORIES:
        X[f"cat_{c}"] = (d["category"] == c).astype(np.float32)
    for c in TOP_ISSUES:
        X[f"issue_{c}"] = (d["issue"] == c).astype(np.float32)
    X["hour_sin"] = np.sin(2 * np.pi * d["hour"] / 24)
    X["hour_cos"] = np.cos(2 * np.pi * d["hour"] / 24)
    X["weekend"] = (d["dow"] >= 5).astype(np.float32)
    X["night"] = ((d["hour"] >= 22) | (d["hour"] < 6)).astype(np.float32)
    X["lat"] = d["lat"]
    X["lon"] = d["lon"]
    X["apd"] = d["agency"].str.contains("AUSTIN PD").astype(np.float32)
    X["sheriff"] = d["agency"].str.contains("TRAVIS").astype(np.float32)
    # where on the road network: highways clear differently from city streets
    a = d["address"]
    X["interstate"] = a.str.contains(r"\bIH ?35\b|\bI-?35\b", regex=True).astype(np.float32)
    X["highway"] = a.str.contains(r"HWY|MOPAC|LOOP|EXPY|TOLL|\b183\b|\b290\b|\b71\b", regex=True).astype(np.float32)
    X["frontage"] = a.str.contains("SVRD|SVC RD|FRONTAGE", regex=False).astype(np.float32)
    X["intersection"] = a.str.contains("/", regex=False).astype(np.float32)
    X["ramp"] = a.str.contains("RAMP|EXIT", regex=True).astype(np.float32)
    X["km_from_downtown"] = (
        np.hypot((d["lat"] - 30.2672) * 111.0, (d["lon"] + 97.7431) * 96.0)
    ).astype(np.float32)
    X["rush"] = (d["dow"] < 5) & (d["hour"].between(7, 9) | d["hour"].between(16, 18))
    X["rush"] = X["rush"].astype(np.float32)
    return X.astype(np.float32)


def to_surv(d: pd.DataFrame):
    from sksurv.util import Surv

    return Surv.from_arrays(event=d["event"].to_numpy(), time=d["duration_min"].to_numpy())


@dataclass
class CategoryMedian:
    """Kaplan-Meier median per category, so even the baseline is not biased by censoring."""

    medians: dict = field(default_factory=dict)
    quantiles: dict = field(default_factory=dict)

    def fit(self, d: pd.DataFrame) -> CategoryMedian:
        for cat, g in d.groupby("category"):
            t, s = km(g["duration_min"].to_numpy(), g["event"].to_numpy())
            self.medians[cat] = km_quantile(t, s, 0.5)
            self.quantiles[cat] = (km_quantile(t, s, 0.1), km_quantile(t, s, 0.9))
        t, s = km(d["duration_min"].to_numpy(), d["event"].to_numpy())
        self.medians["_all"] = km_quantile(t, s, 0.5)
        self.quantiles["_all"] = (km_quantile(t, s, 0.1), km_quantile(t, s, 0.9))
        return self

    def predict(self, d: pd.DataFrame) -> pd.DataFrame:
        med = d["category"].map(self.medians).fillna(self.medians["_all"])
        q = d["category"].map(self.quantiles).apply(
            lambda v: v if isinstance(v, tuple) else self.quantiles["_all"]
        )
        return pd.DataFrame(
            {"median": med, "low": q.str[0], "high": q.str[1]}, index=d.index
        )


def km(time: np.ndarray, event: np.ndarray):
    """Kaplan-Meier survival curve."""
    order = np.argsort(time)
    time, event = time[order], event[order].astype(bool)
    uniq, idx = np.unique(time, return_index=True)
    at_risk = len(time) - idx
    deaths = np.add.reduceat(event.astype(int), idx)
    surv = np.cumprod(1 - deaths / at_risk)
    return uniq, surv


def km_quantile(t: np.ndarray, s: np.ndarray, p: float) -> float:
    """Time at which survival first drops to 1 - p."""
    hit = np.nonzero(s <= 1 - p)[0]
    return float(t[hit[0]]) if len(hit) else float(t[-1])


def time_grid(m: pd.Series) -> pd.Series:
    m = m.astype(float)
    return m.where(m <= 30, (m / 2).round() * 2).where(m <= 60, (m / 5).round() * 5).where(m > 30, m.round())


class SurvivalDurationModel:
    def __init__(self, n_estimators=200, min_samples_leaf=40, max_features="sqrt",
                 max_samples=40_000, random_state=0):
        from sksurv.ensemble import RandomSurvivalForest

        self.rsf = RandomSurvivalForest(
            n_estimators=n_estimators,
            min_samples_leaf=min_samples_leaf,
            max_features=max_features,
            max_samples=max_samples,
            n_jobs=-1,
            random_state=random_state,
        )

    def fit(self, d: pd.DataFrame) -> SurvivalDurationModel:
        # a bounded set of event times keeps the stored per-leaf curves small: 1-min steps
        # to 30 min, 2-min to 60, then 5-min (the site shows clock times, not seconds)
        d = d.assign(duration_min=time_grid(d["duration_min"]))
        self.rsf.fit(design_matrix(d), to_surv(d))
        self.times = self.rsf.unique_times_
        return self

    def survival(self, d: pd.DataFrame, chunk: int = 20_000) -> np.ndarray:
        """Survival curves, one row per report, over self.times."""
        X = design_matrix(d)
        out = [
            self.rsf.predict_survival_function(X.iloc[i : i + chunk], return_array=True)
            for i in range(0, len(X), chunk)
        ]
        return np.vstack(out) if out else np.empty((0, len(self.times)))

    def _quantile(self, S: np.ndarray, p: float) -> np.ndarray:
        below = 1 - p >= S
        first = np.where(below.any(axis=1), below.argmax(axis=1), len(self.times) - 1)
        return self.times[first]

    def predict(self, d: pd.DataFrame, elapsed_min: np.ndarray | None = None) -> pd.DataFrame:
        """Median and 80% range of *total* duration.

        With elapsed_min (live use), condition on having lasted that long:
        S(t | T > e) = S(t) / S(e).
        """
        S = self.survival(d)
        if elapsed_min is not None:
            e_idx = np.searchsorted(self.times, np.asarray(elapsed_min), side="right") - 1
            s_e = np.where(e_idx >= 0, S[np.arange(len(S)), np.clip(e_idx, 0, None)], 1.0)
            S = np.where(self.times[None, :] >= np.asarray(elapsed_min)[:, None],
                         S / np.maximum(s_e[:, None], 1e-9), 1.0)
        risk = -np.trapezoid(S, self.times, axis=1)  # higher = shorter expected duration
        return pd.DataFrame(
            {
                "median": self._quantile(S, 0.5),
                "low": self._quantile(S, 0.1),
                "high": self._quantile(S, 0.9),
                "risk": risk,
            },
            index=d.index,
        )


GRID = [
    {"min_samples_leaf": leaf, "max_features": mf, "max_samples": ms}
    for leaf in (15, 40, 100)
    for mf in ("sqrt", 0.5)
    for ms in (40_000, 120_000)
]


def tune(train: pd.DataFrame, val_months: int = 6) -> tuple[dict, list]:
    """Grid search scored on the *last* months of the training period, never the test set.

    Split by date inside the training data: fit on everything before the last `val_months`
    months (censored at that cutoff), score on those months. Selection metric: concordance,
    with MAE as the tie-breaker.
    """
    cut = train["published"].max() - pd.DateOffset(months=val_months)
    fit_part = censor_at(train, cut)
    val_part = train[train["published"] >= cut]
    rows = []
    for p in GRID:
        m = SurvivalDurationModel(n_estimators=120, **p).fit(fit_part)
        pred = m.predict(val_part)
        sc = score(val_part, pred, risk=pred["risk"].to_numpy())
        rows.append({**p, **{k: sc[k] for k in ("concordance", "mae_min", "coverage_80")}})
        log.info("tune %s -> C %.4f MAE %.2f", p, sc["concordance"], sc["mae_min"])
    # smallest model within 0.002 concordance of the best: model size grows with leaves
    # per tree (max_samples / min_samples_leaf), and a multi-GB pickle is a liability live
    top = max(r["concordance"] for r in rows)
    near = [r for r in rows if r["concordance"] >= top - 0.002]
    best = min(near, key=lambda r: (r["max_samples"] / r["min_samples_leaf"], -r["concordance"]))
    return {k: best[k] for k in GRID[0]}, rows


def score(d: pd.DataFrame, pred: pd.DataFrame, risk=None) -> dict:
    from sksurv.metrics import concordance_index_censored

    ev = d["event"].to_numpy()
    y = d["duration_min"].to_numpy()
    if risk is None:
        risk = -pred["median"].to_numpy()  # shorter predicted duration = higher "risk"
    # add a tiny jitter so tied baseline predictions are not scored as perfect ties
    c = concordance_index_censored(ev, y, risk + np.random.default_rng(0).normal(0, 1e-6, len(y)))[0]
    m = ev.astype(bool)
    err = pred["median"].to_numpy()[m] - y[m]
    inside = (y[m] >= pred["low"].to_numpy()[m]) & (y[m] <= pred["high"].to_numpy()[m])
    return {
        "n": int(len(d)),
        "n_events": int(m.sum()),
        "concordance": round(float(c), 4),
        "mae_min": round(float(np.mean(np.abs(err))), 2),
        "median_ae_min": round(float(np.median(np.abs(err))), 2),
        "coverage_80": round(float(inside.mean()), 4),
        "mean_width_min": round(float((pred["high"] - pred["low"]).to_numpy()[m].mean()), 1),
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", type=Path, default=Path("data/external/crash_history.parquet"))
    ap.add_argument("--out", type=Path, default=Path("docs/results/crash_duration.json"))
    ap.add_argument("--model", type=Path, default=Path("data/models/crash_duration.pkl"))
    ap.add_argument("--train-start", default="2021-01-01")
    ap.add_argument("--test-start", default="2025-07-01")
    ap.add_argument("--params", type=json.loads, default=None,
                    help='fixed hyperparameters as JSON, e.g. \'{"min_samples_leaf": 40}\'')
    ap.add_argument("--tune", action="store_true",
                    help="pick hyperparameters on a later validation period before the final fit")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    raw = pd.read_parquet(args.history)
    d = prepare(raw)
    # Split by date, never randomly. Train on the past, test on the later period.
    train = censor_at(d[d["published"] >= args.train_start], args.test_start)
    test = d[d["published"] >= args.test_start]
    log.info("train %d (%s..%s), test %d", len(train), args.train_start, args.test_start, len(test))

    base = CategoryMedian().fit(train)
    base_scores = score(test, base.predict(test))
    log.info("baseline %s", base_scores)

    params, tuning = dict(args.params or {}), None
    if args.tune:
        params, tuning = tune(train)
        log.info("tuned %s", params)
    model = SurvivalDurationModel(n_estimators=120, **params).fit(train)
    pred = model.predict(test)
    rsf_scores = score(test, pred, risk=pred["risk"].to_numpy())
    log.info("survival %s", rsf_scores)

    by_cat = {}
    for cat, g in test.groupby("category"):
        if len(g) < 200:
            continue
        by_cat[cat] = {
            "n": int(len(g)),
            "baseline_mae": score(g, base.predict(g))["mae_min"],
            "survival_mae": score(g, pred.loc[g.index], risk=pred.loc[g.index, "risk"].to_numpy())["mae_min"],
            "typical_min": round(base.medians.get(cat, np.nan), 1),
        }

    results = {
        "label": "minutes from publication to leaving the city feed",
        "split": {"train": [args.train_start, args.test_start], "test_from": args.test_start},
        "censoring": {"cap_min": CAP_MIN, "censored_share_train": round(1 - float(train["event"].mean()), 4)},
        "baseline_category_median": base_scores,
        "random_survival_forest": rsf_scores,
        "hyperparameters": params or "defaults",
        "tuning": tuning,
        "features": list(design_matrix(test.head(1)).columns),
        "by_category": by_cat,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2))
    args.model.parent.mkdir(parents=True, exist_ok=True)
    # Under `python -m`, this module is __main__; pickle under its real name so other
    # modules (the exporter, the API) can load it.
    import models.duration as importable

    model.__class__ = importable.SurvivalDurationModel
    base.__class__ = importable.CategoryMedian
    with open(args.model, "wb") as fh:
        pickle.dump({"model": model, "baseline": base}, fh)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
