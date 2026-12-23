"""Match each prediction to the arrival it was about.

CapMetro reuses trip ids every service day, so (trip, stop) alone can pair Friday's prediction
with Tuesday's bus. The arrival must also be close in time.
"""

from __future__ import annotations

import pandas as pd

KEYS = ["trip_id", "stop_sequence"]  # stop_sequence: loop routes serve the same stop twice
# Far longer than any forecast plus any delay, far shorter than the day between two service days.
MAX_GAP = pd.Timedelta(hours=4)


def match_actual(pred: pd.DataFrame, actual: pd.DataFrame, at_col: str = "issued_at") -> pd.Series:
    """The observed arrival nearest in time to pred[at_col], or NaT. Aligned to pred's rows."""
    q = pred[[*KEYS, at_col]].reset_index(drop=True)
    q["_row"] = range(len(q))
    a = actual[[*KEYS, "actual"]].copy()
    # merge_asof needs one time unit and matching key types
    q["_at"] = q.pop(at_col).astype("datetime64[us, UTC]")
    a["_at"] = a["actual"] = a["actual"].astype("datetime64[us, UTC]")
    q["stop_sequence"] = q["stop_sequence"].astype("int64")
    a["stop_sequence"] = a["stop_sequence"].astype("int64")
    m = pd.merge_asof(q.sort_values("_at"), a.sort_values("_at"), on="_at", by=KEYS,
                      direction="nearest", tolerance=MAX_GAP)
    return m.sort_values("_row")["actual"].set_axis(pred.index)
