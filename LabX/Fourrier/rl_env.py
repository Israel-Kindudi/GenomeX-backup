"""
rl_env.py
Custom Gym environment for SyntX indices.

State (per bar):
  - OHLC last N bars (normalized)
  - Volume (tick_count)
  - Labels: is_drop_bar, regime, regime_change, bars_since_last_drop, bars_in_regime
  - Indicators: rsi_14, macd, atr_14, rstd_20, rvol_20
  - Position state: current position (-2 to +2), bars_held, unrealized_pnl
  - Account state: equity_normalized

Action (discrete, 5 choices):
  0 = go flat
  1 = go long (target +1)
  2 = go short (target -1)
  3 = hold current position
  4 = reduce position

Reward (per step):
  Δ(equity) - spread_cost - slippage_cost
  Optional: -λ × |position_change| to discourage churn
"""

import numpy as np
import pandas as pd
import gymnasium as gym
from gymnasium import spaces


WINDOW = 20     # bars of OHLC history in state
MAX_POS = 1     # position sizes: -1, 0, +1 for simplicity


class SyntXEnv(gym.Env):
    """Gym environment for a single SyntX instrument."""

    metadata = {"render_modes": []}

    def __init__(self, parquet_path, spread=1.0, slippage=0.5,
                 episode_length=5000, seed=42, churn_penalty=0.0):
        super().__init__()

        # Load data
        self.df = pd.read_parquet(parquet_path).reset_index(drop=True)
        self.n = len(self.df)

        # Precompute features
        self._precompute_features()

        # Config
        self.spread = spread
        self.slippage = slippage
        self.episode_length = min(episode_length, self.n - WINDOW - 10)
        self.rng = np.random.default_rng(seed)
        self.churn_penalty = churn_penalty

        # Action space: 5 discrete actions
        # 0 = flat, 1 = long, 2 = short, 3 = hold, 4 = reduce
        self.action_space = spaces.Discrete(5)

        # Observation space: continuous
        # Size = WINDOW × 5 (OHLCV) + 20 (labels/indicators) + 3 (position state)
        obs_dim = WINDOW * 5 + 20 + 3
        self.observation_space = spaces.Box(
            low=-10.0, high=10.0, shape=(obs_dim,), dtype=np.float32
        )

        self.current_step = 0
        self.episode_start = 0
        self.episode_end = 0
        self.position = 0
        self.position_size = 0.0
        self.entry_price = 0.0
        self.equity = 0.0
        self.peak_equity = 0.0
        self.bars_held = 0

    def _precompute_features(self):
        """Normalize features and prepare label columns."""
        df = self.df

        # OHLCV
        self.opens = df["open"].values.astype(np.float32)
        self.highs = df["high"].values.astype(np.float32)
        self.lows = df["low"].values.astype(np.float32)
        self.closes = df["close"].values.astype(np.float32)
        if "tick_count" in df.columns:
            self.volumes = df["tick_count"].values.astype(np.float32)
        else:
            self.volumes = np.ones(len(df), dtype=np.float32)

        # Normalize prices (log returns for stability)
        log_ret = np.zeros(len(df), dtype=np.float32)
        log_ret[1:] = np.log(self.closes[1:] / (self.closes[:-1] + 1e-10))
        self.log_ret = np.clip(log_ret, -0.1, 0.1)

        # Normalize OHLC as % from close
        self.opens_n = (self.opens - self.closes) / (self.closes + 1e-10)
        self.highs_n = (self.highs - self.closes) / (self.closes + 1e-10)
        self.lows_n = (self.lows - self.closes) / (self.closes + 1e-10)

        # Volume normalized
        vol_mean = np.mean(self.volumes) + 1e-10
        self.volumes_n = self.volumes / vol_mean

        # Labels (0/1)
        self.is_drop = df.get("is_drop_bar", pd.Series(0, index=df.index)).values.astype(np.float32)
        self.is_change = df.get("regime_change", pd.Series(0, index=df.index)).values.astype(np.float32)
        self.regime = df.get("regime", pd.Series(0, index=df.index)).values.astype(np.float32)
        self.bars_since_drop = df.get("bars_since_last_drop", pd.Series(0, index=df.index)).values.astype(np.float32)
        self.bars_in_regime = df.get("bars_in_regime", pd.Series(0, index=df.index)).values.astype(np.float32)

        # Normalize counters
        self.bars_since_drop = np.clip(self.bars_since_drop / 30.0, 0, 3)
        self.bars_in_regime = np.clip(self.bars_in_regime / 60.0, 0, 3)

        # Indicator features
        def get_col(name, default=0.0):
            if name in df.columns:
                return df[name].values.astype(np.float32)
            return np.full(len(df), default, dtype=np.float32)

        self.rsi_14 = get_col("rsi_14", 50.0) / 100.0    # normalize to 0-1
        self.macd = get_col("macd", 0.0)
        self.atr_14 = get_col("atr_14", 1.0)
        self.rstd_20 = get_col("rstd_20", 1.0)
        self.rvol_20 = get_col("rvol_20", 0.01)

        # Normalize indicators
        def safe_norm(x):
            std = np.std(x) + 1e-10
            return np.clip((x - np.mean(x)) / std, -5, 5).astype(np.float32)

        self.macd_n = safe_norm(self.macd)
        self.atr_n = safe_norm(self.atr_14)
        self.rstd_n = safe_norm(self.rstd_20)
        self.rvol_n = safe_norm(self.rvol_20)

    def _get_observation(self):
        """Build current state vector."""
        i = self.current_step

        # OHLCV window
        start = max(0, i - WINDOW + 1)
        end = i + 1

        window = np.zeros((WINDOW, 5), dtype=np.float32)
        length = end - start

        window[-length:, 0] = self.opens_n[start:end]
        window[-length:, 1] = self.highs_n[start:end]
        window[-length:, 2] = self.lows_n[start:end]
        window[-length:, 3] = self.log_ret[start:end]
        window[-length:, 4] = self.volumes_n[start:end]

        # Labels and indicators
        meta = np.array([
            self.is_drop[i],
            self.is_change[i],
            self.regime[i],
            self.bars_since_drop[i],
            self.bars_in_regime[i],
            self.rsi_14[i],
            self.macd_n[i],
            self.atr_n[i],
            self.rstd_n[i],
            self.rvol_n[i],
            # Padding
            0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
        ], dtype=np.float32)

        # Position state
        pos_state = np.array([
            self.position / max(MAX_POS, 1),
            min(self.bars_held / 50.0, 2.0),
            self.equity / 100.0,     # normalized P&L so far
        ], dtype=np.float32)

        obs = np.concatenate([window.flatten(), meta, pos_state])
        return obs.astype(np.float32)

    def reset(self, seed=None, options=None):
        super().reset(seed=seed)

        # Random start
        max_start = self.n - self.episode_length - WINDOW - 1
        self.episode_start = int(self.rng.integers(WINDOW, max(WINDOW + 1, max_start)))
        self.episode_end = min(self.episode_start + self.episode_length, self.n - 2)
        self.current_step = self.episode_start

        self.position = 0
        self.position_size = 0.0
        self.entry_price = 0.0
        self.equity = 0.0
        self.peak_equity = 0.0
        self.bars_held = 0

        return self._get_observation(), {}

    def step(self, action):
        i = self.current_step
        if i >= self.episode_end:
            return self._get_observation(), 0.0, True, False, {}

        # Decode action → target position
        prev_pos = self.position

        if action == 0:      # flat
            target_pos = 0
        elif action == 1:    # long
            target_pos = 1
        elif action == 2:    # short
            target_pos = -1
        elif action == 3:    # hold
            target_pos = prev_pos
        elif action == 4:    # reduce
            target_pos = 0 if prev_pos == 0 else int(np.sign(prev_pos) * max(0, abs(prev_pos) - 1))
        else:
            target_pos = prev_pos

        # Execute trades at next bar's open
        next_open = self.opens[i + 1] if i + 1 < self.n else self.closes[i]

        # Close existing position if changing
        reward = 0.0
        if prev_pos != 0 and target_pos != prev_pos:
            # Close at next open
            exit_price = next_open
            pnl = (exit_price - self.entry_price) * prev_pos * abs(prev_pos)
            cost = (self.spread / 2 + self.slippage) * abs(prev_pos)
            reward += pnl - cost

        # Open new position if changing to non-zero
        if target_pos != 0 and target_pos != prev_pos:
            self.entry_price = next_open
            self.bars_held = 0
        elif target_pos == prev_pos and target_pos != 0:
            self.bars_held += 1

        # Mark-to-market reward (bar-to-bar change)
        if target_pos != 0:
            bar_ret = (self.closes[min(i + 1, self.n - 1)] - self.closes[i]) * target_pos * abs(target_pos)
            # Only count mark-to-market on the new position
            pass

        # Simpler approach: reward = ΔPnL on equity
        self.position = target_pos

        # Advance
        self.current_step += 1
        next_close = self.closes[min(self.current_step, self.n - 1)]

        # Compute current mark-to-market P&L
        if self.position != 0:
            unrealized = (next_close - self.entry_price) * self.position * abs(self.position)
        else:
            unrealized = 0.0

        # Churn penalty
        if self.churn_penalty > 0:
            reward -= self.churn_penalty * abs(target_pos - prev_pos)

        self.equity = reward
        self.peak_equity = max(self.peak_equity, self.equity)

        done = self.current_step >= self.episode_end
        truncated = False

        return self._get_observation(), reward, done, truncated, {
            "position": self.position,
            "equity": self.equity,
        }


if __name__ == "__main__":
    # Quick smoke test
    from pathlib import Path
    dataset_dir = Path(r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets")
    parquet = dataset_dir / "Ticks_BreakX_600_2026.01.01_to_2026.03.02.parquet"

    if parquet.exists():
        env = SyntXEnv(parquet, spread=1.0, slippage=0.5, episode_length=500)
        obs, _ = env.reset()
        print(f"Initial obs shape: {obs.shape}")
        total_reward = 0.0
        for _ in range(100):
            action = env.action_space.sample()
            obs, reward, done, truncated, info = env.step(action)
            total_reward += reward
            if done:
                break
        print(f"Random agent reward over episode: {total_reward:.2f}")
    else:
        print(f"Parquet not found: {parquet}")