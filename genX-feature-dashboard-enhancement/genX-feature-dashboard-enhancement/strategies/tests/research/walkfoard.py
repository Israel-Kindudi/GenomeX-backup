"""
Walk-forward splitter with embargo.

Design:
- Anchored or rolling train window.
- Disjoint validation window immediately after train.
- Disjoint test window immediately after validation.
- Embargo bars dropped between train/val and val/test to kill serial correlation bleed.

Usage:
    wf = WalkForward(n_splits=5, train=1000, val=250, test=250, embargo=20, mode="rolling")
    for split in wf.split(df):
        train_df = df.iloc[split.train_start:split.train_end]
        val_df   = df.iloc[split.val_start:split.val_end]
        test_df  = df.iloc[split.test_start:split.test_end]
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Optional

import pandas as pd


@dataclass(frozen=True)
class Split:
    index: int
    train_start: int
    train_end: int      # exclusive
    val_start: int
    val_end: int        # exclusive
    test_start: int
    test_end: int       # exclusive

    def __repr__(self) -> str:
        return (
            f"Split(#{self.index} "
            f"train=[{self.train_start}:{self.train_end}] "
            f"val=[{self.val_start}:{self.val_end}] "
            f"test=[{self.test_start}:{self.test_end}])"
        )


class WalkForward:
    def __init__(
        self,
        n_splits: int = 5,
        train: int = 1000,
        val: int = 250,
        test: int = 250,
        embargo: int = 20,
        mode: str = "rolling",   # "rolling" or "anchored"
        min_train: Optional[int] = None,
    ):
        if mode not in ("rolling", "anchored"):
            raise ValueError("mode must be 'rolling' or 'anchored'")
        if train <= 0 or val <= 0 or test <= 0:
            raise ValueError("train/val/test must be > 0")
        if embargo < 0:
            raise ValueError("embargo must be >= 0")
        if n_splits < 1:
            raise ValueError("n_splits must be >= 1")

        self.n_splits = n_splits
        self.train = train
        self.val = val
        self.test = test
        self.embargo = embargo
        self.mode = mode
        self.min_train = min_train if min_train is not None else train

    # ---- core ----

    def _window_starts(self, n: int) -> list[tuple[int, int]]:
        """
        Returns list of (train_start, train_end) for each split.
        Rolling: fixed-length train, shifts forward by step.
        Anchored: train always starts at 0, grows.
        """
        block = self.train + self.embargo + self.val + self.embargo + self.test
        if n < block:
            raise ValueError(
                f"Not enough rows: need >= {block}, got {n}"
            )

        starts: list[tuple[int, int]] = []
        last_start = n - block

        if self.n_splits == 1:
            offsets = [0]
        else:
            step = max(1, last_start // (self.n_splits - 1))
            offsets = [min(i * step, last_start) for i in range(self.n_splits)]

        for off in offsets:
            train_start = 0 if self.mode == "anchored" else off
            train_end = off + self.train
            starts.append((train_start, train_end))
        return starts

    def split(self, df: pd.DataFrame) -> Iterator[Split]:
        n = len(df)
        starts = self._window_starts(n)
        for i, (tr_s, tr_e) in enumerate(starts):
            val_s = tr_e + self.embargo
            val_e = val_s + self.val
            test_s = val_e + self.embargo
            test_e = test_s + self.test
            if test_e > n:
                continue
            yield Split(
                index=i,
                train_start=tr_s, train_end=tr_e,
                val_start=val_s, val_end=val_e,
                test_start=test_s, test_end=test_e,
            )

    def split_arrays(self, df: pd.DataFrame):
        for s in self.split(df):
            yield (
                df.iloc[s.train_start:s.train_end],
                df.iloc[s.val_start:s.val_end],
                df.iloc[s.test_start:s.test_end],
                s,
            )

    # ---- helpers ----

    def summary(self, n: int) -> pd.DataFrame:
        rows = []
        for s in self.split(pd.DataFrame(index=range(n))):
            rows.append({
                "split": s.index,
                "train": s.train_end - s.train_start,
                "val": s.val_end - s.val_start,
                "test": s.test_end - s.test_start,
                "train_start": s.train_start,
                "test_end": s.test_end,
            })
        return pd.DataFrame(rows)