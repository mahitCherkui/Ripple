"""No future information in training or prediction.

Every table carries the time we *knew* each row (fetched_at, made_at, or a derived
knowledge time). These helpers filter to what was known at an issue time, and assert it
in tests, so a leak fails CI instead of quietly inflating results.
"""

from __future__ import annotations

import pandas as pd


class LeakageError(AssertionError):
    pass


def known_at(df: pd.DataFrame, issued_at: pd.Timestamp, time_col: str) -> pd.DataFrame:
    return df[df[time_col] <= issued_at]


def assert_no_future(features: pd.DataFrame, known_col: str, issued_col: str) -> None:
    """Fail if any feature row was known after the prediction it fed."""
    late = features[features[known_col] > features[issued_col]]
    if len(late):
        worst = (late[known_col] - late[issued_col]).max()
        raise LeakageError(
            f"{len(late)} feature rows were known after their prediction time (worst: {worst})"
        )


def assert_time_split(train_times: pd.Series, test_times: pd.Series) -> None:
    """Training data must end before test data begins: split by date, never randomly."""
    if len(train_times) and len(test_times) and train_times.max() >= test_times.min():
        raise LeakageError(
            f"train ends {train_times.max()} but test starts {test_times.min()}"
        )
