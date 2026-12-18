"""
train_rl_agent_v2.py
PPO training WITH DNA context.

Same as v1 but uses rl_env_v2 + DNA features.
"""

import os, time
from pathlib import Path
import numpy as np
from stable_baselines3 import PPO
from stable_baselines3.common.callbacks import (
    EvalCallback, CheckpointCallback, BaseCallback,
)
from stable_baselines3.common.monitor import Monitor

from rl_env_v2 import SyntXEnv


DATASET_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets"
MODEL_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\rl_models_v2"
LOG_DIR     = r"C:\Users\PC\GenomeX\LabX\Fourrier\rl_logs_v2"
os.makedirs(MODEL_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

INSTRUMENT    = "BreakX_600"
TRAIN_PARQUET = "Ticks_BreakX_600_2026.01.01_to_2026.03.02.parquet"
VALID_PARQUET = "Ticks_BreakX_600_2026.01.11_to_2026.02.02.parquet"

SPREAD      = 1.30
SLIPPAGE    = 0.5
EPISODE_LEN = 5000
TOTAL_TIMESTEPS = 1_000_000
CHURN_PENALTY = 0.05


class RewardLogger(BaseCallback):
    def __init__(self, verbose=0):
        super().__init__(verbose)
        self.episode_rewards = []

    def _on_step(self):
        rewards = self.locals.get("rewards", [])
        dones = self.locals.get("dones", [])
        for r, d in zip(rewards, dones):
            if d:
                self.episode_rewards.append(r)
        return True


def main():
    print("=" * 80)
    print(f"  RL Training v2 (with DNA context) — {INSTRUMENT}")
    print("=" * 80)

    train_path = Path(DATASET_DIR) / TRAIN_PARQUET
    valid_path = Path(DATASET_DIR) / VALID_PARQUET

    if not train_path.exists():
        print(f"ERROR: {train_path} not found")
        return

    print(f"Training:   {train_path.name}")
    print(f"Validation: {valid_path.name if valid_path.exists() else 'not found'}")
    print(f"Spread:     {SPREAD}")
    print(f"Slippage:   {SLIPPAGE}")
    print(f"Episode:    {EPISODE_LEN}")
    print(f"Steps:      {TOTAL_TIMESTEPS:,}")
    print()

    train_env = SyntXEnv(
        train_path, spread=SPREAD, slippage=SLIPPAGE,
        episode_length=EPISODE_LEN, seed=42, churn_penalty=CHURN_PENALTY,
    )
    train_env = Monitor(train_env, LOG_DIR)

    eval_env = None
    if valid_path.exists():
        eval_env = SyntXEnv(
            valid_path, spread=SPREAD, slippage=SLIPPAGE,
            episode_length=min(EPISODE_LEN, 5000), seed=123,
        )
        eval_env = Monitor(eval_env, LOG_DIR)

    print(f"Obs dim: {train_env.observation_space.shape[0]} "
          f"(123 base + 31 DNA)")

    model = PPO(
        "MlpPolicy", train_env,
        learning_rate=3e-4,
        n_steps=2048, batch_size=64, n_epochs=10,
        gamma=0.99, gae_lambda=0.95, clip_range=0.2,
        ent_coef=0.01, vf_coef=0.5,
        verbose=1, tensorboard_log=LOG_DIR, seed=42,
    )

    reward_logger = RewardLogger()
    callbacks = [reward_logger]

    if eval_env is not None:
        eval_cb = EvalCallback(
            eval_env,
            best_model_save_path=MODEL_DIR,
            log_path=LOG_DIR,
            eval_freq=20000,
            n_eval_episodes=10,
            deterministic=True,
            verbose=1,
        )
        callbacks.append(eval_cb)

    checkpoint_cb = CheckpointCallback(
        save_freq=100000, save_path=MODEL_DIR,
        name_prefix=f"ppo_v2_{INSTRUMENT}",
    )
    callbacks.append(checkpoint_cb)

    print("\nStarting training...\n")
    t0 = time.time()
    model.learn(total_timesteps=TOTAL_TIMESTEPS, callback=callbacks)
    elapsed = time.time() - t0

    print(f"\nTraining complete in {elapsed:.1f}s")
    final = Path(MODEL_DIR) / f"ppo_v2_{INSTRUMENT}_final"
    model.save(str(final))
    print(f"Saved: {final}.zip")

    if reward_logger.episode_rewards:
        recent = reward_logger.episode_rewards[-50:]
        print(f"\nLast 50 episodes:")
        print(f"  Mean reward: {np.mean(recent):.2f}")
        print(f"  Std reward:  {np.std(recent):.2f}")
        print(f"  Max reward:  {np.max(recent):.2f}")
        print(f"  Min reward:  {np.min(recent):.2f}")


if __name__ == "__main__":
    main()