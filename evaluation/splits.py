"""Split by date: train on earlier weeks, test on later ones, never a random mix."""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd


def date_split(df: pd.DataFrame, time_col: str, test_start, gap: str = "0min"):
    """Train strictly before test_start - gap; test from test_start onward.

    A gap (e.g. "1h") keeps the last training windows from overlapping the first test
    targets when features look back in time.
    """
    test_start = pd.Timestamp(test_start)
    if test_start.tz is None:
        test_start = test_start.tz_localize("UTC")
    train = df[df[time_col] < test_start - pd.Timedelta(gap)]
    test = df[df[time_col] >= test_start]
    return train, test


def walk_forward(
    df: pd.DataFrame, time_col: str, first_test: str, step: str = "7D", gap: str = "0min"
) -> Iterator[tuple[pd.DataFrame, pd.DataFrame]]:
    """Expanding-window folds: train on everything before each week, test on that week."""
    start = pd.Timestamp(first_test)
    if start.tz is None:
        start = start.tz_localize("UTC")
    end = df[time_col].max()
    while start <= end:
        stop = start + pd.Timedelta(step)
        train = df[df[time_col] < start - pd.Timedelta(gap)]
        test = df[(df[time_col] >= start) & (df[time_col] < stop)]
        if len(train) and len(test):
            yield train, test
        start = stop
