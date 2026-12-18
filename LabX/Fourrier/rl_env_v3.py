"""
rl_env_v3.py
Single-instrument Gym environment with DNA context.

State = [OHLC window (100)] + [labels/indicators (20)] +
        [position state (3)] + [DNA context (34)] = 157 total
"""

import numpy as np
import pandas as pd
import gymnasium as gym
from gymnasium import spaces
from pathlib import Path

from dna_context import load_dna_context, CONTEXT_DIM


WINDOW = 20
MAX_POS = 1


class SyntXEnv(gym.Env):
    metadata = {"render_modes": []}

    def __init__(self, parquet_path, instrument_key=None,
                 spread=1.0, slippage=0.5, episode_length=5000,
                 seed=42, churn_penalty=0.0):
        super().__init__()

        self.df = pd.read_parquet(parquet_path).reset_index(drop=True)
        self.n = len(self.df)

        if instrument_key is None:
            instrument_key = self._infer_instrument_key(parquet_path)

        self.instrument_key = instrument_key
        self.dna_context = load_dna_context(instrument_key)

        self._precompute_features()

        self.spread = spread
        self.slippage = slippage
        self.episode_length = min(episode_length, self.n - WINDOW - 10)
        self.rng = np.random.default_rng(seed)
        self.churn_penalty = churn_penalty

        self.action_space = spaces.Discrete(5)
        obs_dim = WINDOW * 5 + 20 + 3 + CONTEXT_DIM
        self.observation_space = spaces.Box(
            low=-10.0, high=10.0, shape=(obs_dim,), dtype=np.float32
        )

        self.current_step = 0
        self.episode_start = 0
        self.episode_end = 0
        self.position = 0
        self.entry_price = 0.0
        self.bars_held = 0
        self.equity = 0.0

    def _infer_instrument_key(self, parquet_path):
        stem = Path(parquet_path).stem if not isinstance(parquet_path, Path) else parquet_path.stem
        body = stem.replace("Ticks_", "")
        idx = body.rfind("_to_")
        if idx >= 0:
            body = body[:idx]
        parts = body.split("_")
        if len(parts) >= 2 and parts[1].isdigit():
            return f"{parts[0]}_{parts[1]}"
        return parts[0]

    def _precompute_features(self):
        df = self.df
        close = df["close"].values.astype(np.float32)
        open_ = df["open"].values.astype(np.float32)
        high = df["high"].values.astype(np.float32)
        low = df["low"].values.astype(np.float32)
        vol = (df["tick_count"].values.astype(np.float32)
               if "tick_count" in df.columns
               else np.ones(len(df), dtype=np.float32))

        self.close = close
        self.open = open_
        self.high = high
        self.low = low

        log_ret = np.zeros(len(df), dtype=np.float32)
        log_ret[1:] = np.log(close[1:] / (close[:-1] + 1e-10))
        self.log_ret = np.clip(log_ret, -0.1, 0.1)

        self.opens_n = (open_ - close) / (close + 1e-10)
        self.highs_n = (high - close) / (close + 1e-10)
        self.lows_n = (low - close) / (close + 1e-10)

        vol_mean = np.mean(vol) + 1e-10
        self.volumes_n = vol / vol_mean

        def col(name, default=0.0):
            return df[name].values.astype(np.float32) if name in df.columns \
                   else np.full(len(df), default, dtype=np.float32)

        self.is_drop = col("is_drop_bar")
        self.is_change = col("regime_change")
        self.regime = col("regime")
        self.bars_since_drop = np.clip(col("bars_since_last_drop") / 30.0, 0, 3)
        self.bars_in_regime = np.clip(col("bars_in_regime") / 60.0, 0, 3)
        self.rsi_14 = col("rsi_14", 50.0) / 100.0

        def norm(x):
            return np.clip((x - np.mean(x)) / (np.std(x) + 1e-10), -5, 5).astype(np.float32)

        self.macd_n = norm(col("macd"))
        self.atr_n = norm(col("atr_14", 1.0))
        self.rstd_n = norm(col("rstd_20", 1.0))
        self.rvol_n = norm(col("rvol_20", 0.01))

    def _get_observation(self):
        i = self.current_step
        start = max(0, i - WINDOW + 1)
        end = i + 1
        length = end - start

        window = np.zeros((WINDOW, 5), dtype=np.float32)
        window[-length:, 0] = self.opens_n[start:end]
        window[-length:, 1] = self.highs_n[start:end]
        window[-length:, 2] = self.lows_n[start:end]
        window[-length:, 3] = self.log_ret[start:end]
        window[-length:, 4] = self.volumes_n[start:end]

        meta = np.array([
            self.is_drop[i], self.is_change[i], self.regime[i],
            self.bars_since_drop[i], self.bars_in_regime[i],
            self.rsi_14[i], self.macd_n[i], self.atr_n[i],
            self.rstd_n[i], self.rvol_n[i],
            0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
        ], dtype=np.float32)

        pos_state = np.array([
            self.position / max(MAX_POS, 1),
            min(self.bars_held / 50.0, 2.0),
            self.equity / 100.0,
        ], dtype=np.float32)

        obs = np.concatenate([window.flatten(), meta, pos_state, self.dna_context])
        return obs.astype(np.float32)

    def reset(self, seed=None, options=None):
        super().reset(seed=seed)
        max_start = self.n - self.episode_length - WINDOW - 1
        if max_start < WINDOW:
            self.episode_start = WINDOW
            self.episode_end = self.n - 2
        else:
            self.episode_start = int(self.rng.integers(WINDOW, max_start))
            self.episode_end = min(self.episode_start + self.episode_length, self.n - 2)

        self.current_step = self.episode_start
        self.position = 0
        self.entry_price = 0.0
        self.bars_held = 0
        self.equity = 0.0
        return self._get_observation(), {}

    def step(self, action):
        i = self.current_step
        if i >= self.episode_end:
            return self._get_observation(), 0.0, True, False, {}

        prev_pos = self.position
        if action == 0:   target_pos = 0
        elif action == 1: target_pos = 1
        elif action == 2: target_pos = -1
        elif action == 3: target_pos = prev_pos
        elif action == 4:
            target_pos = 0 if prev_pos == 0 else int(np.sign(prev_pos) * max(0, abs(prev_pos) - 1))
        else: target_pos = prev_pos

        next_open = self.open[i + 1] if i + 1 < self.n else self.close[i]
        reward = 0.0

        if prev_pos != 0 and target_pos != prev_pos:
            exit_price = next_open
            pnl = (exit_price - self.entry_price) * prev_pos * abs(prev_pos)
            cost = (self.spread / 2 + self.slippage) * abs(prev_pos)
            reward += pnl - cost

        if target_pos != 0 and target_pos != prev_pos:
            self.entry_price = next_open
            self.bars_held = 0
        elif target_pos == prev_pos and target_pos != 0:
            self.bars_held += 1

        self.position = target_pos
        self.current_step += 1

        if self.churn_penalty > 0:
            reward -= self.churn_penalty * abs(target_pos - prev_pos)

        self.equity += reward

        done = self.current_step >= self.episode_end
        return self._get_observation(), reward, done, False, {
            "position": self.position, "equity": self.equity,
        }