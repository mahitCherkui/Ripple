"""How much delay did a crash cause, beyond what 5 PM traffic would have caused anyway?

* Simple version, SameHourBaseline (working): compare the crash street after the crash
  with the same street, same weekday type and same time slot on crash-free days.
* Advanced version, SyntheticControl: build the "no crash" version of the crash street
  from a weighted mix of similar streets far away that were not hit.

Both return an ImpactEstimate, and both are checked with the placebo test in
evaluation/placebo.py: run the method at made-up crash times, where the true effect is
zero. A method that "finds" big effects there is fitting noise.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from models.baselines import time_keys


@dataclass
class ImpactEstimate:
    incident_id: str
    segment_id: str
    method: str
    minutes_lost: float  # extra travel time across the segment, summed over the window
    low: float
    high: float
    gap_mph: pd.Series  # observed minus counterfactual speed, per 5-minute block


def travel_minutes(length_m: float, mph: pd.Series) -> pd.Series:
    mps = (mph / 2.236936).clip(lower=0.5)
    return length_m / mps / 60


class SameHourBaseline:
    """Counterfactual = median of the same segment and slot on days without a crash."""

    def __init__(self, speeds: pd.DataFrame, crash_blocks: set[tuple[str, pd.Timestamp]]):
        s = speeds.dropna(subset=["speed_mph"]).copy()
        s = pd.concat([s, time_keys(s["block"])], axis=1)
        keep = [(a, b) not in crash_blocks for a, b in zip(s["segment_id"], s["block"], strict=True)]
        self.normal = s[keep]

    def estimate(self, incident_id: str, segment_id: str, length_m: float,
                 start: pd.Timestamp, end: pd.Timestamp, observed: pd.Series) -> ImpactEstimate:
        """observed: speed_mph indexed by block for this segment during [start, end]."""
        hist = self.normal[self.normal["segment_id"] == segment_id]
        keys = time_keys(pd.Series(observed.index, index=observed.index))
        rows = []
        for blk, k in keys.iterrows():
            same = hist[(hist["weekend"] == k["weekend"]) & (hist["slot"] == k["slot"])]["speed_mph"]
            rows.append((blk, same.median() if len(same) else np.nan, same.to_numpy()))
        cf = pd.Series({b: m for b, m, _ in rows})
        gap = observed - cf
        lost = (travel_minutes(length_m, observed) - travel_minutes(length_m, cf)).sum()
        # range: resample which normal day is "the" counterfactual (day-to-day variation)
        rng = np.random.default_rng(0)
        draws = []
        for _ in range(200):
            alt = pd.Series({b: rng.choice(v) if len(v) else np.nan for b, _, v in rows})
            draws.append((travel_minutes(length_m, observed) - travel_minutes(length_m, alt)).sum())
        lo, hi = np.nanquantile(draws, [0.1, 0.9]) if draws else (np.nan, np.nan)
        return ImpactEstimate(incident_id, segment_id, "same_hour", float(lost), float(lo),
                              float(hi), gap)


class SyntheticControl:
    """Abadie, Diamond & Hainmueller (2010), applied to street speeds.

    1. Donor pool: segments at least `min_distance_m` (1 mile) from the crash, so the crash's
       own slowdown cannot spread into them, that have data through the pre-window and post
       window, and that normally move with the crash segment (pre-window correlation of at
       least `min_corr`). Keep the `max_donors` most correlated.
    2. Weights w >= 0, sum(w) = 1, fit on the pre-crash window. Speeds on different streets
       sit at different levels (a 45 mph arterial vs a 20 mph downtown street), so we use the
       de-meaned variant (Doudchenko & Imbens 2016; Ferman & Pinto 2021): match the
       *movements*, then add back the crash segment's own pre-crash level. A small ridge
       penalty spreads weight over several donors instead of overfitting to one.
    3. Counterfactual after the crash = own pre-level + (donors - their pre-levels) @ w.
       Effect = observed - counterfactual.
    4. Range by placebo-in-space: re-run the whole procedure pretending each donor was the
       crashed street. Those "effects" are what noise alone produces, so the 80% range is
       the estimate minus their 10th to 90th percentiles (conformal order statistics,
       valid in finite samples; infinite when there are too few donors to promise 80%).
    """

    def __init__(self, speeds: pd.DataFrame, segments: pd.DataFrame, min_distance_m: float = 1609,
                 pre_window: str = "2h", min_corr: float = 0.3, max_donors: int = 20,
                 ridge: float = 0.05, max_missing: float = 0.3):
        self.speeds = speeds
        self.segments = segments
        self.min_distance_m = min_distance_m
        self.pre_window = pd.Timedelta(pre_window)
        self.min_corr = min_corr
        self.max_donors = max_donors
        self.ridge = ridge
        self.max_missing = max_missing
        self._wide = speeds.pivot_table(index="block", columns="segment_id", values="speed_mph")
        mids = {}
        for sid, coords in zip(segments["segment_id"], segments["coords"], strict=True):
            c = list(coords)
            lon, lat = c[len(c) // 2]
            mids[sid] = (lat, lon)
        self._mid = mids

    def _window(self, start: pd.Timestamp, end: pd.Timestamp) -> tuple[pd.DataFrame, pd.DataFrame]:
        w = self._wide
        pre = w[(w.index >= start - self.pre_window) & (w.index < start)]
        post = w[(w.index >= start) & (w.index <= end)]
        return pre, post

    def _usable(self, pre: pd.DataFrame, post: pd.DataFrame) -> pd.Index:
        ok_pre = pre.isna().mean() <= self.max_missing
        ok_post = post.isna().mean() <= self.max_missing
        return pre.columns[ok_pre & ok_post]

    def donors(self, segment_id: str, start: pd.Timestamp, end: pd.Timestamp | None = None,
               exclude: set | None = None) -> list[str]:
        from pipeline.geo import haversine_m

        end = end if end is not None else start + pd.Timedelta("30min")
        pre, post = self._window(start, end)
        if segment_id not in pre.columns:
            return []
        lat0, lon0 = self._mid[segment_id]
        y = pre[segment_id]
        scores = {}
        for sid in self._usable(pre, post):
            if sid == segment_id or (exclude and sid in exclude) or sid not in self._mid:
                continue
            lat, lon = self._mid[sid]
            if haversine_m(lat0, lon0, lat, lon) < self.min_distance_m:
                continue
            both = pd.concat([y, pre[sid]], axis=1).dropna()
            if len(both) < 6:
                continue
            r = both.iloc[:, 0].corr(both.iloc[:, 1])
            if np.isfinite(r) and r >= self.min_corr:
                scores[sid] = r
        return sorted(scores, key=scores.get, reverse=True)[: self.max_donors]

    def fit_weights(self, y_pre: np.ndarray, Y_pre: np.ndarray) -> np.ndarray:
        """argmin ||y - Y w||^2 + ridge * scale * ||w||^2  subject to  w >= 0, sum(w) = 1.

        Inputs are already de-meaned. Solved with SLSQP; k is at most a few dozen donors.
        """
        from scipy.optimize import minimize

        k = Y_pre.shape[1]
        if k == 1:
            return np.ones(1)
        scale = float(np.mean(y_pre**2)) + 1e-6
        lam = self.ridge * scale

        def f(w):
            r = y_pre - Y_pre @ w
            return float(r @ r + lam * w @ w)

        def grad(w):
            return -2 * Y_pre.T @ (y_pre - Y_pre @ w) + 2 * lam * w

        res = minimize(f, np.full(k, 1 / k), jac=grad, method="SLSQP", bounds=[(0, 1)] * k,
                       constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1, "jac": lambda w: np.ones(k)}],
                       options={"maxiter": 200, "ftol": 1e-10})
        w = np.clip(res.x, 0, None)
        return w / w.sum()

    def _effect(self, target: str, donors: list[str], pre: pd.DataFrame, post: pd.DataFrame):
        cols = [target, *donors]
        P = pre[cols].interpolate(limit_direction="both")
        Q = post[cols].interpolate(limit_direction="both")
        y_pre, Y_pre = P[target].to_numpy(), P[donors].to_numpy()
        mu_y, mu_Y = y_pre.mean(), Y_pre.mean(axis=0)
        w = self.fit_weights(y_pre - mu_y, Y_pre - mu_Y)
        cf = mu_y + (Q[donors].to_numpy() - mu_Y) @ w
        pre_fit = mu_y + (Y_pre - mu_Y) @ w
        rmse_pre = float(np.sqrt(np.mean((y_pre - pre_fit) ** 2)))
        return pd.Series(cf, index=Q.index), w, rmse_pre

    def estimate(self, incident_id: str, segment_id: str, length_m: float,
                 start: pd.Timestamp, end: pd.Timestamp, observed: pd.Series,
                 exclude: set | None = None) -> ImpactEstimate:
        nan = ImpactEstimate(incident_id, segment_id, "synthetic_control", np.nan, np.nan, np.nan,
                             pd.Series(dtype=float))
        pre, post = self._window(start, end)
        donors = self.donors(segment_id, start, end, exclude)
        if len(donors) < 2 or segment_id not in pre.columns:
            return nan
        cf, w, rmse_pre = self._effect(segment_id, donors, pre, post)
        obs = observed.reindex(cf.index)
        gap = obs - cf
        lost = float((travel_minutes(length_m, obs) - travel_minutes(length_m, cf)).sum())

        # placebo-in-space: each donor as a pretend crash street, using the other donors
        placebo = []
        for j in donors:
            others = [d for d in donors if d != j]
            if len(others) < 2:
                continue
            cf_j, _, _ = self._effect(j, others, pre, post)
            obs_j = post[j].reindex(cf_j.index).interpolate(limit_direction="both")
            placebo.append(float((travel_minutes(length_m, obs_j) - travel_minutes(length_m, cf_j)).sum()))
        if len(placebo) >= 3:
            # finite-sample conformal order statistics (one-sided 10% each way), so the
            # range is honest even with only a dozen donors
            from models.conformal import conformal_quantile

            p = np.asarray(placebo)
            hi_noise = conformal_quantile(p, 0.1)
            lo_noise = -conformal_quantile(-p, 0.1)
            lo, hi = lost - hi_noise, lost - lo_noise
        else:
            lo = hi = np.nan
        est = ImpactEstimate(incident_id, segment_id, "synthetic_control", lost, float(lo), float(hi), gap)
        est.weights = dict(zip(donors, np.round(w, 4), strict=True))  # type: ignore[attr-defined]
        est.pre_rmse_mph = rmse_pre  # type: ignore[attr-defined]
        return est
