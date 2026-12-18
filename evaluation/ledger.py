"""Append-only, hash-chained prediction ledger.

The plan's second honesty rule: save every live prediction *before* the bus arrives, so
nobody can say it was adjusted afterward. Each line holds the prediction plus the SHA-256
of the previous line, so editing or deleting any past line breaks every hash after it.
Publishing the latest hash daily (e.g. in a git commit) makes the whole history auditable.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

GENESIS = "0" * 64


def _digest(prev: str, body: dict) -> str:
    payload = prev + json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.head = GENESIS
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if line.strip():
                    self.head = json.loads(line)["hash"]

    def append(self, prediction: dict) -> str:
        body = {"recorded_at": datetime.now(UTC).isoformat(), **prediction}
        h = _digest(self.head, body)
        with open(self.path, "a") as fh:
            fh.write(json.dumps({"prev": self.head, "hash": h, "body": body}, default=str) + "\n")
            fh.flush()
        self.head = h
        return h

    @staticmethod
    def verify(path: Path) -> tuple[bool, int]:
        """Returns (intact, number of valid lines before the first break)."""
        prev = GENESIS
        n = 0
        for line in Path(path).read_text().splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec["prev"] != prev or _digest(prev, rec["body"]) != rec["hash"]:
                return False, n
            prev = rec["hash"]
            n += 1
        return True, n
