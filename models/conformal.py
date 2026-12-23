"""Honest prediction ranges.

An 80% range should contain the truth about 80% of the time, even when traffic changes.

* SplitConformal (simple version): one fixed widening learned from past errors.
* AdaptiveConformal (advanced version): Adaptive Conformal Inference (Gibbs & Candes, 2021).
  After every outcome it nudges its working miss-rate alpha_t:
      alpha_{t+1} = alpha_t + gamma * (alpha_target - miss_t)
  A miss lowers alpha_t (wider ranges); a long run of hits raises it (narrower ranges).
  Over any long stretch the miss rate provably tracks the target, with no assumption that
  the data are exchangeable, which is exactly what fails when a crash hits.

Both work on top of any point forecast, or on a model's own low/high band (CQR style):
scores are how far the truth fell outside the band, so a good band needs little widening.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np
import pandas as pd


def conformity_scores(y, lo, hi) -> np.ndarray:
    """Positive when y is outside [lo, hi]: the widening needed to cover it (CQR score)."""
    y, lo, hi = map(np.asarray, (y, lo, hi))
    return np.maximum(lo - y, y - hi)


def conformal_quantile(scores: np.ndarray, alpha: float) -> float:
    """The finite-sample-valid (1 - alpha) quantile of the calibration scores."""
    scores = np.sort(np.asarray(scores, dtype=float))
    n = len(scores)
    if n == 0:
        return np.inf
    k = int(np.ceil((n + 1) * (1 - alpha)))
    if k > n:
        return np.inf  # not enough data to promise this coverage: say so with an infinite range
    if k < 1:
        return -np.inf
    return float(scores[k - 1])


def serving_q_norm(y, lo, hi, buckets, alpha: float = 0.2, min_rows: int = 200,
                   floor: float = 0.0) -> dict[int, float]:
    """Per-horizon widening for served ranges, from a window of recent outcomes.

    Normalized CQR: score = (how far outside [lo, hi] the truth fell) / band width; q is
    the finite-sample (1 - alpha) quantile of those scores, per predicted-horizon bucket
    (buckets with < min_rows borrow the pooled q). Served range: [lo - q*w, hi + q*w].

    Unlike the end state of an online ACI run, which swings with the last hour's traffic,
    this is a quantile over many hours, and `floor` (0 by default) stops it from ever
    narrowing ranges below the model's own 10-90% band.
    """
    from evaluation.metrics import epoch_s

    y, lo, hi = (epoch_s(v) for v in (y, lo, hi))
    scores = conformity_scores(y, lo, hi) / np.maximum(hi - lo, 30.0)
    buckets = np.asarray(buckets)
    pooled = conformal_quantile(scores, alpha)
    out = {}
    for b in np.unique(buckets[~pd.isna(buckets)]):
        m = buckets == b
        q = conformal_quantile(scores[m], alpha) if m.sum() >= min_rows else pooled
        if np.isfinite(q):
            out[int(b)] = round(max(float(q), floor), 4)
    return out


@dataclass
class SplitConformal:
    alpha: float = 0.2
    q: float = np.nan

    def fit(self, y, lo, hi) -> SplitConformal:
        self.q = conformal_quantile(conformity_scores(y, lo, hi), self.alpha)
        return self

    def interval(self, lo, hi):
        return np.asarray(lo) - self.q, np.asarray(hi) + self.q


@dataclass
class AdaptiveConformal:
    """ACI over a rolling window of recent scores.

    Use one instance per stream that shares an error scale (e.g. per horizon, or per
    horizon x regime). `update` must be called with outcomes in time order, and only
    once the truth is known, so it never peeks.
    """

    alpha: float = 0.2
    gamma: float = 0.005
    window: int = 2000
    alpha_t: float = field(init=False)
    scores: deque = field(init=False)
    history: list = field(init=False, default_factory=list)

    def __post_init__(self):
        self.alpha_t = self.alpha
        self.scores = deque(maxlen=self.window)

    def warm_start(self, y, lo, hi) -> AdaptiveConformal:
        self.scores.extend(conformity_scores(y, lo, hi).tolist())
        return self

    @property
    def q(self) -> float:
        a = float(np.clip(self.alpha_t, 1e-4, 1.0))
        return conformal_quantile(np.fromiter(self.scores, float), a)

    def interval(self, lo, hi):
        q = self.q
        return np.asarray(lo) - q, np.asarray(hi) + q

    def update(self, y: float, lo: float, hi: float) -> bool:
        """Record one outcome; returns True if it was covered by the range we gave."""
        a, b = self.interval(lo, hi)
        covered = bool(a <= y <= b)
        self.alpha_t += self.gamma * (self.alpha - (0.0 if covered else 1.0))
        self.scores.append(float(conformity_scores(y, lo, hi)))
        self.history.append((covered, self.alpha_t, float(b - a)))
        return covered

    def observe(self, y: float, lo: float, hi: float, q_issued: float) -> bool:
        """Record an outcome against the range that was actually issued earlier.

        Live, the truth for a prediction arrives minutes after it was made, and other
        predictions are issued in between. Coverage must be judged with the q in force at
        issue time, not today's q; this is the method to use in that setting.
        """
        covered = bool(lo - q_issued <= y <= hi + q_issued)
        self.alpha_t += self.gamma * (self.alpha - (0.0 if covered else 1.0))
        self.scores.append(float(conformity_scores(y, lo, hi)))
        self.history.append((covered, self.alpha_t, float(hi - lo + 2 * q_issued)))
        return covered

    def run(self, y, lo, hi) -> dict:
        """Online pass over a whole sequence: interval issued *before* each outcome."""
        lows, highs, cov = [], [], []
        for yi, li, hi_ in zip(y, lo, hi, strict=True):
            a, b = self.interval(li, hi_)
            lows.append(float(a))
            highs.append(float(b))
            cov.append(self.update(yi, li, hi_))
        return {"low": np.array(lows), "high": np.array(highs), "covered": np.array(cov)}
