# quant_ml/data/splits.py
import pandas as pd
import numpy as np
from typing import Iterator, Tuple


class PurgedWalkForwardSplitter:
    """
    Walk-forward CV with purge + embargo.
    - Purge: remove training samples whose label horizon reaches test set
    - Embargo: gap between train and test to prevent serial-correlation leakage
    """
    def __init__(
        self,
        n_splits: int = 5,
        embargo_bars: int = 50,
        horizon_bars: int = 20,
        test_size_pct: float = 0.15,
    ):
        self.n_splits = n_splits
        self.embargo_bars = embargo_bars
        self.horizon_bars = horizon_bars
        self.test_size_pct = test_size_pct
    
    def split(self, dataset: pd.DataFrame) -> Iterator[Tuple[np.ndarray, np.ndarray]]:
        """
        Yields (train_idx, test_idx) as integer positions into dataset.
        Assumes dataset is sorted by timestamp.
        """
        n = len(dataset)
        test_size = int(n * self.test_size_pct)
        initial_train = n - self.n_splits * test_size
        
        if initial_train < test_size:
            raise ValueError("Dataset too small for this many splits.")
        
        for k in range(self.n_splits):
            train_end = initial_train + k * test_size
            test_start = train_end + self.embargo_bars
            test_end = min(test_start + test_size, n)
            
            if test_end <= test_start:
                break
            
            # Purge: remove training samples whose label horizon crosses
            # into the test set (their labels "peek" into test period)
            train_positions = np.arange(0, train_end)
            
            # A sample at position i has label horizon ending at i + horizon_bars
            # We purge any i such that i + horizon_bars >= test_start
            purge_cutoff = test_start - self.horizon_bars
            train_positions = train_positions[train_positions < purge_cutoff]
            
            test_positions = np.arange(test_start, test_end)
            
            if len(train_positions) < 100:
                continue  # too small
            
            yield train_positions, test_positions
    
    def get_sample_weights(
        self, dataset: pd.DataFrame, train_positions: np.ndarray
    ) -> np.ndarray:
        """
        Weight by uniqueness: overlapping trades share label information,
        so weight each sample by 1 / (number of concurrent trades).
        """
        timestamps = dataset['timestamp'].values
        horizon_bars = self.horizon_bars
        
        weights = np.ones(len(dataset))
        for pos in train_positions:
            # Count how many other training samples overlap this sample's horizon
            t_start = pos
            t_end = pos + horizon_bars
            overlap = 0
            for other in train_positions:
                if other == pos:
                    continue
                if other + horizon_bars >= t_start and other <= t_end:
                    overlap += 1
            weights[pos] = 1.0 / (1 + overlap)
        
        return weights[train_positions]