"""
train_all_agents.py
Train 8 specialized RL agents concurrently — one per instrument.

Each agent trains on its own instrument's data with DNA context.
8 processes run in parallel (one per CPU core).

Runtime: ~60 min wall clock (same as single-agent training).
"""

import os, sys, time, json, multiprocessing as mp
from pathlib import Path
from datetime import datetime

# CRITICAL for Windows
if __name__ == "__main__":
    mp.freeze_support()
    try:
        mp.set_start_method("spawn", force=True)
    except RuntimeError:
        pass

import numpy as np
from stable_baselines3 import PPO
from stable_baselines3.common.callbacks import CheckpointCallback, BaseCallback
from stable_baselines3.common.monitor import Monitor


# ==================================================================
# CONFIG
# ==================================================================
DATASET_DIR = r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets"
MODEL_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\rl_models_multi"
LOG_DIR     = r"C:\Users\PC\GenomeX\LabX\Fourrier\rl_logs_multi"

os.makedirs(MODEL_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

EPISODE_LEN = 5000
TOTAL_TIMESTEPS = 1_000_000
CHURN_PENALTY = 0.05


# Per-instrument configuration
# Format: (name, parquet_filename, spread, instrument_key)
INSTRUMENTS = [
    ("BreakX_600",  "Ticks_BreakX_600_2026.01.01_to_2026.03.02.parquet",   1.30, "BreakX_600"),
    ("BreakX_1200", "Ticks_BreakX_1200_2026.01.01_to_2026.03.02.parquet",  0.74, "BreakX_1200"),
    ("BreakX_1800", "Ticks_BreakX_1800_2026.02.11_to_2026.04.02.parquet",  0.44, "BreakX_1800"),
    ("GainX_999",   "Ticks_GainX_999_2026.01.01_to_2026.03.02.parquet",    0.96, "GainX_999"),
    ("PainX_600",   "Ticks_PainX_600_2026.01.01_to_2026.01.02.parquet",    0.80, "PainX_600"),
    ("FiboX",       "Ticks_FiboX_2025.02.11_to_2026.04.02.parquet",        2.00, "FiboX"),
    ("PlusX_1",     "Ticks_PlusX_1_2025.02.11_to_2026.04.02.parquet",      2.00, "PlusX_1"),
    ("QuadX",       "Ticks_QuadX_2025.02.11_to_2026.04.02.parquet",        2.00, "QuadX"),
]


# ==================================================================
# CALLBACKS
# ==================================================================
class RewardLogger(BaseCallback):
    def __init__(self):
        super().__init__(0)
        self.episode_rewards = []
        self.current_rewards = 0.0

    def _on_step(self):
        rewards = self.locals.get("rewards", [])
        dones = self.locals.get("dones", [])
        for r, d in zip(rewards, dones):
            self.current_rewards += r
            if d:
                self.episode_rewards.append(self.current_rewards)
                self.current_rewards = 0.0
        return True


# ==================================================================
# TRAIN ONE AGENT
# ==================================================================
def train_one_agent(name, parquet_name, spread, instrument_key,
                     total_timesteps=TOTAL_TIMESTEPS):
    """Train a single agent. Runs in its own process."""

    # Import here so the child process loads it fresh
    from rl_env_v3 import SyntXEnv

    parquet_path = Path(DATASET_DIR) / parquet_name
    if not parquet_path.exists():
        print(f"[{name}] MISSING PARQUET: {parquet_path}")
        return {"name": name, "status": "missing_parquet"}

    log_dir = Path(LOG_DIR) / name
    log_dir.mkdir(parents=True, exist_ok=True)

    model_dir = Path(MODEL_DIR) / name
    model_dir.mkdir(parents=True, exist_ok=True)

    print(f"[{name}] Starting — spread {spread}")
    print(f"[{name}]   parquet: {parquet_name}")

    try:
        env = SyntXEnv(
            parquet_path, instrument_key=instrument_key,
            spread=spread, slippage=0.5,
            episode_length=EPISODE_LEN, seed=42,
            churn_penalty=CHURN_PENALTY,
        )
        env = Monitor(env, str(log_dir))
        print(f"[{name}]   env obs dim: {env.observation_space.shape[0]}")
        print(f"[{name}]   data rows:   {env.unwrapped.n}")

        model = PPO(
            "MlpPolicy", env,
            learning_rate=3e-4,
            n_steps=2048, batch_size=64, n_epochs=10,
            gamma=0.99, gae_lambda=0.95, clip_range=0.2,
            ent_coef=0.01, vf_coef=0.5,
            verbose=0, tensorboard_log=str(log_dir), seed=42,
        )

        reward_logger = RewardLogger()
        checkpoint = CheckpointCallback(
            save_freq=200_000, save_path=str(model_dir),
            name_prefix=f"ppo_{name}",
        )

        t0 = time.time()
        model.learn(total_timesteps=total_timesteps,
                     callback=[reward_logger, checkpoint])
        elapsed = time.time() - t0

        final_path = model_dir / f"ppo_{name}_final"
        model.save(str(final_path))

        recent = reward_logger.episode_rewards[-50:]
        result = {
            "name": name,
            "status": "ok",
            "elapsed_sec": round(elapsed, 1),
            "mean_reward_last50": float(np.mean(recent)) if recent else None,
            "std_reward_last50": float(np.std(recent)) if recent else None,
            "max_reward": float(np.max(recent)) if recent else None,
            "min_reward": float(np.min(recent)) if recent else None,
            "n_episodes": len(reward_logger.episode_rewards),
            "model_path": str(final_path) + ".zip",
        }
        print(f"[{name}] DONE — mean={result['mean_reward_last50']:.2f} "
              f"std={result['std_reward_last50']:.2f} "
              f"({elapsed:.0f}s)")
        return result

    except Exception as e:
        import traceback
        print(f"[{name}] FAILED: {e}")
        traceback.print_exc()
        return {"name": name, "status": "failed", "error": str(e)}


# ==================================================================
# MAIN
# ==================================================================
def main():
    print("=" * 90)
    print(f"  TRAINING {len(INSTRUMENTS)} RL AGENTS CONCURRENTLY")
    print("=" * 90)
    print(f"  Total timesteps per agent: {TOTAL_TIMESTEPS:,}")
    print(f"  Parallel workers: {len(INSTRUMENTS)}")
    print(f"  Episode length: {EPISODE_LEN}")
    print()

    # Verify parquets exist before launching
    valid = []
    for name, pname, spread, key in INSTRUMENTS:
        p = Path(DATASET_DIR) / pname
        if p.exists():
            valid.append((name, pname, spread, key))
        else:
            print(f"  SKIP {name}: {pname} not found")

    print(f"\n  Launching {len(valid)} trainers...\n")
    t0 = time.time()

    # Parallel training
    with mp.Pool(processes=len(valid)) as pool:
        results = pool.starmap(train_one_agent, valid)

    total_elapsed = time.time() - t0
    print(f"\nAll agents complete in {total_elapsed:.0f}s wall clock")

    # Save summary
    summary = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "total_elapsed_sec": round(total_elapsed, 1),
        "total_timesteps_per_agent": TOTAL_TIMESTEPS,
        "n_agents": len(valid),
        "results": results,
    }

    summary_path = Path(MODEL_DIR) / "_training_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, default=str))
    print(f"\nSummary saved: {summary_path}")

    # Print final table
    print("\n" + "=" * 90)
    print(f"  {'agent':<15} {'status':<10} {'mean_rew':>10} {'std_rew':>10} "
          f"{'max_rew':>10} {'episodes':>10} {'time':>8}")
    print(f"  {'-'*15} {'-'*10} {'-'*10} {'-'*10} {'-'*10} {'-'*10} {'-'*8}")

    for r in results:
        if r.get("status") == "ok":
            print(f"  {r['name']:<15} {'OK':<10} "
                  f"{r['mean_reward_last50']:>+10.2f} "
                  f"{r['std_reward_last50']:>10.2f} "
                  f"{r['max_reward']:>+10.2f} "
                  f"{r['n_episodes']:>10} "
                  f"{r['elapsed_sec']:>7.0f}s")
        else:
            print(f"  {r['name']:<15} {r.get('status','?'):<10} "
                  f"{'—':>10} {'—':>10} {'—':>10} {'—':>10}")


if __name__ == "__main__":
    main()