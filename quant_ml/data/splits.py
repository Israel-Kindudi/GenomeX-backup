"""
splits.py — Purged walk-forward cross-validation.

Prevents look-ahead leakage by:
  - Purging training samples whose label horizon crosses into test
  - Adding embargo gap between train and test
"""
import numpy as np
import pandas as pd
from typing import Iterator, Tuple


class PurgedWalkForwardSplitter:
    def __init__(
        self,
        n_splits: int = 5,
        embargo_bars: int = 40,
        horizon_bars: int = 20,
        test_size_pct: float = 0.15,
    ):
        self.n_splits = n_splits
        self.embargo_bars = embargo_bars
        self.horizon_bars = horizon_bars
        self.test_size_pct = test_size_pct

    def split(self, dataset: pd.DataFrame) -> Iterator[Tuple[np.ndarray, np.ndarray]]:
        n = len(dataset)
        test_size = int(n * self.test_size_pct)
        initial_train = n - self.n_splits * test_size

        if initial_train < test_size:
            raise ValueError(
                f"Dataset too small: {n} rows, need at least {self.n_splits * test_size + test_size}"
            )

        for k in range(self.n_splits):
            train_end = initial_train + k * test_size
            test_start = train_end + self.embargo_bars
            test_end = min(test_start + test_size, n)

            if test_end <= test_start:
                break

            purge_cutoff = test_start - self.horizon_bars
            train_positions = np.arange(0, train_end)
            train_positions = train_positions[train_positions < purge_cutoff]

            test_positions = np.arange(test_start, test_end)

            if len(train_positions) < 100:
                continue

            yield train_positions, test_positions

    def get_sample_weights(
        self, dataset: pd.DataFrame, train_positions: np.ndarray
    ) -> np.ndarray:
        weights = np.ones(len(dataset))
        for pos in train_positions:
            t_start = pos
            t_end = pos + self.horizon_bars
            overlap = 0
            for other in train_positions:
                if other == pos:
                    continue
                if other + self.horizon_bars >= t_start and other <= t_end:
                    overlap += 1
            weights[pos] = 1.0 / (1 + overlap)
        return weights[train_positions]