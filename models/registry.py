"""Versioned model registry with champion/challenger promotion.

Every hourly training run registers a *challenger*: the model file plus a model card
(features, hyperparameters, training span and rows, held-out metrics, git commit). The
live loop serves the *champion* (data/models/arrival_gbm.pkl). A challenger replaces it
only if it is at least as accurate on fresh rows neither model has trained on:

    rows issued after the champion's training data ended

Both are scored on exactly those rows. If the champion wins, it stays live and the
decision is logged; a bad hour of data can no longer make served predictions worse.
`rollback()` re-promotes the previous champion by hand.

Layout:
    data/models/registry/<version>/model.pkl
    data/models/registry/<version>/card.json
    data/models/registry/decisions.jsonl     one line per promotion decision
    data/models/arrival_gbm.pkl              the live champion (a copy)
"""

from __future__ import annotations

import json
import pickle
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

KEEP = 24  # versions kept on disk (one day of hourly runs)
MIN_FRESH_ROWS = 500  # below this, a comparison is noise: keep the champion unless none exists


def git_commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              timeout=5).stdout.strip() or None
    except Exception:
        return None


@dataclass
class Decision:
    promoted: bool
    reason: str
    challenger: str
    champion: str | None
    fresh_rows: int
    challenger_mae_s: float | None
    champion_mae_s: float | None


class Registry:
    def __init__(self, root: Path = Path("data/models/registry"), live: Path = Path("data/models/arrival_gbm.pkl")):
        self.root, self.live = Path(root), Path(live)
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ storage
    def register(self, bundle: dict, card: dict) -> str:
        version = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")  # sortable, unique per run
        d = self.root / version
        d.mkdir(parents=True, exist_ok=False)
        with open(d / "model.pkl", "wb") as fh:
            pickle.dump(bundle, fh)
        card = {"version": version, "registered_at": datetime.now(UTC).isoformat(), "git_commit": git_commit(),
                **card}
        (d / "card.json").write_text(json.dumps(card, indent=2, default=str))
        return version

    def card(self, version: str) -> dict:
        return json.loads((self.root / version / "card.json").read_text())

    def load(self, version: str) -> dict:
        with open(self.root / version / "model.pkl", "rb") as fh:
            return pickle.load(fh)

    def versions(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir() if (p / "card.json").exists())

    def champion(self) -> str | None:
        f = self.root / "CHAMPION"
        return f.read_text().strip() if f.exists() else None

    def _set_champion(self, version: str) -> None:
        tmp = self.live.with_suffix(".pkl.tmp")
        shutil.copyfile(self.root / version / "model.pkl", tmp)
        tmp.replace(self.live)  # the live loop sees the old file or the new one, never half
        (self.root / "CHAMPION").write_text(version)

    def _log(self, d: Decision) -> None:
        with open(self.root / "decisions.jsonl", "a") as fh:
            fh.write(json.dumps({"at": datetime.now(UTC).isoformat(), **d.__dict__}) + "\n")

    def prune(self) -> None:
        keep = set(self.versions()[-KEEP:]) | {self.champion()}
        for v in self.versions():
            if v not in keep:
                shutil.rmtree(self.root / v, ignore_errors=True)

    # ------------------------------------------------------------------ promotion
    def decide(self, challenger: str, scored: pd.DataFrame, predict_champion) -> Decision:
        """Promote `challenger` if it is at least as good as the champion on fresh rows.

        scored: held-out rows with columns issued_at, actual and challenger_pred (the
        challenger's held-out prediction). predict_champion(bundle, rows) -> predicted times.
        """
        champ = self.champion()
        if champ is None or not (self.root / champ).exists():
            d = Decision(True, "no champion yet", challenger, None, 0, None, None)
        else:
            trained_through = pd.Timestamp(self.card(champ)["trained_through"])
            fresh = scored[scored["issued_at"] > trained_through]
            if len(fresh) < MIN_FRESH_ROWS:
                d = Decision(False, f"only {len(fresh)} fresh rows; keeping champion", challenger, champ,
                             len(fresh), None, None)
            else:
                y = fresh["actual"]
                ch = float((fresh["challenger_pred"] - y).dt.total_seconds().abs().mean())
                cp = float((predict_champion(self.load(champ), fresh) - y).dt.total_seconds().abs().mean())
                ok = np.isfinite(ch) and (not np.isfinite(cp) or ch <= cp)
                d = Decision(bool(ok), "challenger at least as accurate" if ok else "champion more accurate",
                             challenger, champ, len(fresh), round(ch, 2), round(cp, 2))
        if d.promoted:
            self._set_champion(challenger)
        self._log(d)
        self.prune()
        return d

    def rollback(self) -> str:
        """Re-promote the champion before the current one (manual use)."""
        promoted = [json.loads(line) for line in (self.root / "decisions.jsonl").read_text().splitlines()
                    if line.strip() and json.loads(line)["promoted"]]
        if len(promoted) < 2:
            raise RuntimeError("no earlier champion to roll back to")
        prev = promoted[-2]["challenger"]
        self._set_champion(prev)
        self._log(Decision(True, "manual rollback", prev, promoted[-1]["challenger"], 0, None, None))
        return prev
