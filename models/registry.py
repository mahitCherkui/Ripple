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
    def _decided(self) -> set[str]:
        f = self.root / "decisions.jsonl"
        if not f.exists():
            return set()
        return {json.loads(line)["challenger"] for line in f.read_text().splitlines() if line.strip()}

    def decide(self, rows: pd.DataFrame, predict, exclude: str | None = None) -> Decision | None:
        """Shadow-hour champion/challenger: judge a waiting challenger on rows neither saw.

        A model registered last hour was trained through its `trained_through`; the champion
        through an earlier time. Rows issued after the challenger's cut-off (with observed
        arrivals) are therefore unseen by both, and the comparison is like for like: the
        challenger itself, not an older stand-in for it. The newest waiting challenger with
        enough such rows is judged; older waiting ones are superseded. `exclude` (the model
        registered this run, trained on everything) waits for next hour.

        rows: issued_at, actual and model inputs. predict(bundle, rows) -> predicted times.
        Returns None when nothing is ready to judge.
        """
        champ = self.champion()
        waiting = [v for v in self.versions() if v not in self._decided() and v != champ and v != exclude]
        if champ is None or not (self.root / champ).exists():
            if not waiting and exclude is None:
                return None
            first = waiting[-1] if waiting else exclude
            d = Decision(True, "no champion yet", first, None, 0, None, None)
            self._set_champion(first)
            self._log(d)
            return d
        decision = None
        for v in reversed(waiting):  # newest first
            through = pd.Timestamp(self.card(v)["trained_through"])
            fresh = rows[(rows["issued_at"] > through) & rows["actual"].notna()]
            if decision is not None:
                self._log(Decision(False, f"superseded by {decision.challenger}", v, champ, 0, None, None))
                continue
            if len(fresh) < MIN_FRESH_ROWS:
                continue  # not enough unseen outcomes yet: keep waiting
            y = fresh["actual"]
            ch = float((predict(self.load(v), fresh) - y).dt.total_seconds().abs().mean())
            cp = float((predict(self.load(champ), fresh) - y).dt.total_seconds().abs().mean())
            ok = np.isfinite(ch) and (not np.isfinite(cp) or ch <= cp)
            decision = Decision(bool(ok), "challenger at least as accurate" if ok else "champion more accurate",
                                v, champ, len(fresh), round(ch, 2), round(cp, 2))
            if ok:
                self._set_champion(v)
            self._log(decision)
        self.prune()
        return decision

    def recalibrate(self, q_norm: dict, note: str, blend_w: dict | None = None) -> None:
        """Replace the live model's range calibration without changing the model.

        Calibration drifts faster than the model: it is refreshed every hour for whichever
        model is live, from recent outcomes that model has not trained on.
        """
        champ = self.champion()
        if champ is None or not q_norm:
            return
        bundle = self.load(champ)
        bundle["q_norm"] = {int(k): float(v) for k, v in q_norm.items()}
        if blend_w is not None:  # per-horizon weight on the model vs CapMetro (models/blend.py)
            bundle["blend_w"] = {int(k): float(v) for k, v in blend_w.items()}
        d = self.root / champ
        tmp = d / "model.pkl.tmp"
        with open(tmp, "wb") as fh:
            pickle.dump(bundle, fh)
        tmp.replace(d / "model.pkl")
        card = self.card(champ)
        card.setdefault("calibrations", []).append(
            {"at": datetime.now(UTC).isoformat(), "q_norm": bundle["q_norm"], "blend_w": bundle.get("blend_w"),
             "note": note})
        card["calibrations"] = card["calibrations"][-48:]
        (d / "card.json").write_text(json.dumps(card, indent=2, default=str))
        self._set_champion(champ)  # copy to the live path atomically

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
