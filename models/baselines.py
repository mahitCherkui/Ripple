"""The two simple speed forecasts every fancier model has to beat.

* Persistence, "same as now": the last observed speed on the segment.
* HistoricalAverage, "usual for this hour": the median speed for this segment, day type
  and 15-minute slot, learned only from training dates. Falls back to segment-hour, then
  segment, then the network-wide slot, so it always has an answer and says which level
  answered (`level`), which is useful when explaining errors.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

TZ = "America/Chicago"


def time_keys(block: pd.Series) -> pd.DataFrame:
    local = pd.to_datetime(block, utc=True).dt.tz_convert(TZ)
    return pd.DataFrame(
        {
            "weekend": local.dt.day_of_week >= 5,
            "hour": local.dt.hour,
            "slot": local.dt.hour * 4 + local.dt.minute // 15,
        },
        index=block.index,
    )


class Persistence:
    """Forecast = most recent observed speed at or before the issue time."""

    def predict(self, history: pd.DataFrame, segment_ids, issued_at: pd.Timestamp) -> pd.Series:
        h = history[(history["block"] <= issued_at) & history["speed_mph"].notna()]
        last = h.sort_values("block").groupby("segment_id")["speed_mph"].last()
        return last.reindex(list(segment_ids))


@dataclass
class HistoricalAverage:
    min_obs: int = 3
    tables: dict = field(default_factory=dict)

    def fit(self, speeds: pd.DataFrame) -> HistoricalAverage:
        s = speeds.dropna(subset=["speed_mph"]).copy()
        s = pd.concat([s, time_keys(s["block"])], axis=1)
        levels = {
            "segment_slot": ["segment_id", "weekend", "slot"],
            "segment_hour": ["segment_id", "weekend", "hour"],
            "segment": ["segment_id"],
            "network_slot": ["weekend", "slot"],
        }
        for name, keys in levels.items():
            agg = s.groupby(keys)["speed_mph"].agg(["median", "size"])
            self.tables[name] = (keys, agg[agg["size"] >= self.min_obs]["median"])
        self.global_median = float(s["speed_mph"].median()) if len(s) else np.nan
        return self

    def predict_frame(self, segment_ids, target_times) -> pd.DataFrame:
        """One row per (segment, target time) with the forecast and the level that gave it."""
        q = pd.DataFrame({"segment_id": list(segment_ids), "block": list(target_times)})
        q = pd.concat([q, time_keys(q["block"])], axis=1)
        q["pred"] = np.nan
        q["level"] = None
        for name, (keys, table) in self.tables.items():
            todo = q["pred"].isna()
            if not todo.any():
                break
            idx = pd.MultiIndex.from_frame(q.loc[todo, keys]) if len(keys) > 1 else q.loc[todo, keys[0]]
            vals = table.reindex(idx).to_numpy()
            q.loc[todo, "pred"] = vals
            q.loc[todo & q["pred"].notna(), "level"] = name
        q["level"] = q["level"].fillna("global")
        q["pred"] = q["pred"].fillna(self.global_median)
        return q[["segment_id", "block", "pred", "level"]]

    def predict(self, segment_ids, target_time: pd.Timestamp) -> pd.Series:
        ids = list(segment_ids)
        f = self.predict_frame(ids, [target_time] * len(ids))
        return f.set_index("segment_id")["pred"]
