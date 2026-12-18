"""The trained arrival model: learn the real remaining travel time from what is known live.

The physics model (models/arrival.py) adds up segment travel times. CapMetro publishes its
own estimate. Both are informative and both are biased in different ways (in the first
recording CapMetro ran ~80 s early on average, the physics model ~35 s). A gradient-boosted
model trained on recorded outcomes learns how to combine and correct them.

Features (all known at issue time, see FEATURES): the physics estimate, CapMetro's
estimate, the timetable's remaining time, how late the bus is now, how old its GPS fix is,
how many stops are left, how much of the path ahead has measured speeds, the bus's recent
pace against its timetable, route, hour and weekend.

Targets: seconds from issue time to the real arrival. Three models: the median (absolute
error loss) and the 10th/90th percentiles (quantile loss). The 10-90 band then goes through
adaptive conformal calibration, so the "80%" range is honest even when the quantile
models are not.

Training is split by time: fit only on predictions whose outcome was known before the
test period started.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

FEATURES = [
    "physics_tt_s",
    "capmetro_tt_s",
    "sched_tt_s",
    "delay_now_s",
    "position_age_s",
    "stops_ahead",
    "recent_share",
    "pace_ratio",
    "hour",
    "weekend",
    "route_code",
]
# Computed for every prediction but not yet a model input: on the first 6 h of recording it
# made test MAE slightly worse (130.6 vs 130.3 s; only ~5% of rows have a crash on the path).
# Re-test once a few days of crashes are recorded. It is reported as a condition instead.
CANDIDATE_FEATURES = ["crash_on_path"]
TZ = "America/Chicago"


def features(r: pd.DataFrame, route_codes: dict) -> pd.DataFrame:
    issued = r["issued_at"]
    local = issued.dt.tz_convert(TZ)
    now_s = local.dt.hour * 3600 + local.dt.minute * 60 + local.dt.second
    # GTFS times run past 24:00 for trips that started the previous service day: wrap to
    # the nearest day either way, so 24:30 seen at 00:20 is 10 min ahead, not 24 h
    sched_tt = (r["scheduled_s"] - now_s + 43200) % 86400 - 43200
    return pd.DataFrame(
        {
            "physics_tt_s": (r["predicted"] - issued).dt.total_seconds(),
            "capmetro_tt_s": (r["capmetro"] - issued).dt.total_seconds(),
            "sched_tt_s": sched_tt.astype(float),
            "delay_now_s": r["delay_now_s"].astype(float),
            "position_age_s": (issued - r["fix_ts"]).dt.total_seconds(),
            "stops_ahead": r["stops_ahead"].astype(float),
            "recent_share": r["recent_share"].astype(float),
            "pace_ratio": r["pace_ratio"].astype(float),
            "crash_on_path": (r["crash_on_path"].astype(float) if "crash_on_path" in r
                              else pd.Series(0.0, index=r.index)),
            "hour": local.dt.hour.astype(float),
            "weekend": (local.dt.day_of_week >= 5).astype(float),
            "route_code": r["route_id"].map(route_codes).fillna(-1).astype(float),
        },
        index=r.index,
    )


@dataclass
class ArrivalGBM:
    # defaults = winner of the full 24-setting walk-forward search on the first 5 h of
    # recording (test MAE 137.6 s vs 139.6 s for the old defaults; docs/results)
    max_iter: int = 800
    learning_rate: float = 0.03
    max_leaf_nodes: int = 15
    min_samples_leaf: int = 40
    l2_regularization: float = 0.0
    models: dict = field(default_factory=dict)
    route_codes: dict = field(default_factory=dict)
    max_trained_s: float = float("inf")  # beyond this, the model never saw an outcome

    def _make(self, loss: str, q: float | None = None):
        from sklearn.ensemble import HistGradientBoostingRegressor

        kw = dict(
            loss=loss,
            max_iter=self.max_iter,
            learning_rate=self.learning_rate,
            max_leaf_nodes=self.max_leaf_nodes,
            min_samples_leaf=self.min_samples_leaf,
            l2_regularization=self.l2_regularization,
            categorical_features=[FEATURES.index("route_code")],
            early_stopping=True,
            validation_fraction=0.15,
            random_state=0,
        )
        if q is not None:
            kw["quantile"] = q
        return HistGradientBoostingRegressor(**kw)

    def fit(self, r: pd.DataFrame) -> ArrivalGBM:
        routes = sorted(r["route_id"].dropna().unique())
        self.route_codes = {rt: i for i, rt in enumerate(routes)}
        X = features(r, self.route_codes)[FEATURES]
        y = (r["actual"] - r["issued_at"]).dt.total_seconds().to_numpy()
        self.max_trained_s = float(np.quantile(y, 0.95))
        self.models = {
            "mid": self._make("absolute_error").fit(X, y),
            "low": self._make("quantile", 0.1).fit(X, y),
            "high": self._make("quantile", 0.9).fit(X, y),
        }
        return self

    def predict(self, r: pd.DataFrame) -> pd.DataFrame:
        X = features(r, self.route_codes)[FEATURES]
        out = {k: m.predict(X) for k, m in self.models.items()}
        # trees cannot extrapolate: past the horizons seen in training, trust CapMetro's
        # estimate for the middle and keep the (widened) band around it
        far = X["capmetro_tt_s"].to_numpy() > self.max_trained_s
        out["mid"] = np.where(far, X["capmetro_tt_s"].to_numpy(), out["mid"])
        lo = np.minimum(out["low"], out["mid"])
        hi = np.maximum(out["high"], out["mid"])
        issued = r["issued_at"]
        return pd.DataFrame(
            {
                "ml_predicted": issued + pd.to_timedelta(out["mid"], unit="s"),
                "ml_low": issued + pd.to_timedelta(lo, unit="s"),
                "ml_high": issued + pd.to_timedelta(hi, unit="s"),
            },
            index=r.index,
        )

    def importance(self, r: pd.DataFrame, n_repeats: int = 3, max_rows: int = 20_000) -> dict:
        """Permutation importance of each feature for the median model (on held-out rows).

        A random sample of max_rows is plenty for a stable ranking and keeps this fast.
        """
        from sklearn.inspection import permutation_importance

        if len(r) > max_rows:
            r = r.sample(max_rows, random_state=0)
        X = features(r, self.route_codes)[FEATURES]
        y = (r["actual"] - r["issued_at"]).dt.total_seconds().to_numpy()
        res = permutation_importance(self.models["mid"], X, y, n_repeats=n_repeats, random_state=0,
                                     scoring="neg_mean_absolute_error")
        return {f: round(float(m), 2) for f, m in sorted(zip(FEATURES, res.importances_mean, strict=True),
                                                         key=lambda kv: -kv[1])}


CRASH_PATH_M = 250


def active_incidents(inc: pd.DataFrame, t: pd.Timestamp) -> pd.DataFrame:
    """Incidents listed ACTIVE in the newest feed snapshot at time t.

    A version whose [first_seen, last_seen] spans t was in every snapshot in between, so it
    was in the newest one available at t: no knowledge from after t is used.
    """
    if inc is None or inc.empty:
        return pd.DataFrame(columns=["lat", "lon"])
    m = (inc["first_seen"] <= t) & (inc["last_seen"] >= t) & (inc["status"].str.upper() == "ACTIVE")
    return inc.loc[m, ["lat", "lon"]]


def crash_on_path(stop_lat: np.ndarray, stop_lon: np.ndarray, active: pd.DataFrame,
                  radius_m: float = CRASH_PATH_M) -> np.ndarray:
    """For upcoming stops in travel order: 1 if an active crash lies within radius_m of this
    stop or any stop before it on the way there (the bus has to pass it), else 0."""
    if active.empty or len(stop_lat) == 0:
        return np.zeros(len(stop_lat))
    from pipeline.geo import haversine_m

    d = haversine_m(np.asarray(stop_lat)[:, None], np.asarray(stop_lon)[:, None],
                    active["lat"].to_numpy()[None, :], active["lon"].to_numpy()[None, :])
    near = (d < radius_m).any(axis=1)
    return np.maximum.accumulate(near).astype(float)


def time_split(r: pd.DataFrame, train_frac: float = 0.6) -> tuple[pd.DataFrame, pd.DataFrame, pd.Timestamp]:
    """Train on predictions whose outcome was known before the cut; test on issues after it."""
    times = r["issued_at"].sort_values()
    cut = times.iloc[int(len(times) * train_frac)]
    train = r[(r["issued_at"] < cut) & (r["actual"] < cut)]
    test = r[r["issued_at"] >= cut]
    return train, test, cut


# the hourly loop re-checks the neighbourhood of the defaults (4 fits x 3 folds, a few min);
# FULL_GRID is the original 24-setting search (about 30 min)
PARAM_GRID = [
    {"learning_rate": lr, "max_leaf_nodes": leaves, "min_samples_leaf": 40, "l2_regularization": 0.0,
     "max_iter": 800}
    for lr in (0.02, 0.03)
    for leaves in (7, 15)
]
FULL_GRID = [
    {"learning_rate": lr, "max_leaf_nodes": leaves, "min_samples_leaf": leaf, "l2_regularization": l2,
     "max_iter": 800}
    for lr in (0.03, 0.08)
    for leaves in (15, 31, 63)
    for leaf in (40, 200)
    for l2 in (0.0, 1.0)
]


def rolling_folds(train: pd.DataFrame, n_folds: int = 3, eval_min: int = 30):
    """Walk-forward folds inside the training period: fit on outcomes known before t_k,
    score predictions issued in [t_k, t_k + eval_min). Never touches the test period."""
    t0, t1 = train["issued_at"].min(), train["issued_at"].max()
    span = t1 - t0
    for k in range(n_folds):
        tk = t0 + span * (0.5 + 0.5 * k / n_folds)
        fit = train[train["actual"] < tk]
        ev = train[(train["issued_at"] >= tk) & (train["issued_at"] < tk + pd.Timedelta(minutes=eval_min))]
        if len(fit) >= 1000 and len(ev) >= 200:
            yield fit, ev


def tune(train: pd.DataFrame, grid: list[dict] | None = None) -> tuple[dict, list[dict]]:
    """Pick median-model settings by walk-forward MAE; returns (best params, all rows)."""
    grid = grid or PARAM_GRID
    folds = list(rolling_folds(train))
    if not folds:
        return {}, []
    rows = []
    for p in grid:
        maes = []
        for fit, ev in folds:
            m = ArrivalGBM(**p)
            m.route_codes = {rt: i for i, rt in enumerate(sorted(fit["route_id"].dropna().unique()))}
            X = features(fit, m.route_codes)[FEATURES]
            y = (fit["actual"] - fit["issued_at"]).dt.total_seconds().to_numpy()
            mid = m._make("absolute_error").fit(X, y)
            pred = mid.predict(features(ev, m.route_codes)[FEATURES])
            truth = (ev["actual"] - ev["issued_at"]).dt.total_seconds().to_numpy()
            maes.append(float(np.mean(np.abs(pred - truth))))
        rows.append({**p, "walk_forward_mae_s": round(float(np.mean(maes)), 2),
                     "fold_mae_s": [round(x, 1) for x in maes]})
    best = min(rows, key=lambda r: r["walk_forward_mae_s"])
    return {k: best[k] for k in grid[0]}, rows
