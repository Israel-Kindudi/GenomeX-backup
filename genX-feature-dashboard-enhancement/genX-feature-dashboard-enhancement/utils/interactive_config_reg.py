#!/usr/bin/env python
"""
Interactive configuration for live trading.
Supports breakeven, profit lock, and regime detection.
"""

import os
import json
import pandas as pd
from typing import List, Optional

# Default config file location (inside utils/)
DEFAULT_CONFIG_PATH = os.path.join(
    os.path.dirname(__file__),
    "live_config_interactive.json"
)


def load_strategy_groups(csv_path: Optional[str] = None) -> pd.DataFrame:
    if csv_path is None:
        possible_paths = [
            "analysis/strategy_groups.csv",
            "strategy_groups.csv",
            "../analysis/strategy_groups.csv"
        ]
        for p in possible_paths:
            if os.path.exists(p):
                csv_path = p
                break
    if csv_path and os.path.exists(csv_path):
        df = pd.read_csv(csv_path)
        group_col = None
        for col in ['group', 'category', 'rating', 'performance']:
            if col in df.columns:
                group_col = col
                break
        if group_col is None:
            df['group'] = 'Unknown'
            group_col = 'group'
        strategy_col = None
        for col in ['strategy', 'Strategy', 'name', 'Name']:
            if col in df.columns:
                strategy_col = col
                break
        if strategy_col is None:
            strategy_col = df.columns[0]
        df.rename(columns={strategy_col: 'strategy', group_col: 'group'}, inplace=True)
        return df[['strategy', 'group']]
    return pd.DataFrame()


def interactive_select_strategies(available_strategies: List[str],
                                  grouping_csv: Optional[str] = None) -> List[str]:
    print("\n" + "=" * 60)
    print("📊 Strategy Selection")
    print("=" * 60)

    df_groups = load_strategy_groups(grouping_csv)
    if not df_groups.empty:
        print("Found strategy groups:")
        groups = df_groups['group'].unique()
        for g in groups:
            count = len(df_groups[df_groups['group'] == g])
            print(f"  - {g}: {count} strategies")
        print()
        enabled_groups = []
        for g in groups:
            default = 'y' if g.lower() in ['good', 'average', 'medium'] else 'n'
            prompt = f"Enable {g} strategies? (y/n) [default={default}]: "
            resp = input(prompt).strip().lower()
            if resp == '':
                resp = default
            if resp in ['y', 'yes']:
                enabled_groups.append(g)
        enabled_from_groups = df_groups[df_groups['group'].isin(enabled_groups)]['strategy'].tolist()
        print(f"\n✅ Enabled {len(enabled_from_groups)} strategies from groups: {enabled_groups}")
        if input("Review individual strategies? (y/n) [default=n]: ").strip().lower() in ['y', 'yes']:
            enabled_from_groups = _review_strategies(enabled_from_groups, available_strategies)
        return enabled_from_groups
    else:
        print("No strategy grouping file found. Please select strategies individually.")
        enabled = []
        for s in available_strategies:
            resp = input(f"Enable '{s}'? (y/n) [default=y]: ").strip().lower()
            if resp == '' or resp in ['y', 'yes']:
                enabled.append(s)
        return enabled


def _review_strategies(current_enabled: List[str], all_strategies: List[str]) -> List[str]:
    print("\n📋 Current enabled strategies:")
    for i, s in enumerate(current_enabled, 1):
        print(f"  {i}. {s}")
    while True:
        resp = input("\nEnter number to toggle, 'done' to finish: ").strip().lower()
        if resp == 'done':
            break
        try:
            idx = int(resp) - 1
            if 0 <= idx < len(current_enabled):
                s = current_enabled[idx]
                current_enabled.pop(idx)
                print(f"❌ Removed '{s}'")
            else:
                print("Invalid number.")
        except ValueError:
            resp2 = input("Add strategy name (or 'done'): ").strip()
            if resp2.lower() == 'done':
                break
            if resp2 in all_strategies and resp2 not in current_enabled:
                current_enabled.append(resp2)
                print(f"✅ Added '{resp2}'")
            else:
                print("Strategy not found or already enabled.")
    return current_enabled


def interactive_select_symbols(all_symbols: List[str]) -> List[str]:
    print("\n" + "=" * 60)
    print("💹 Symbol Selection")
    print("=" * 60)
    prompt = (f"Enter symbols to enable (comma-separated), or 'all' for all, 'none' for none. "
              f"\nAvailable: {', '.join(all_symbols)}\n> ")
    resp = input(prompt).strip()
    if resp.lower() == 'all':
        return all_symbols
    if resp.lower() == 'none':
        return []
    chosen = [s.strip() for s in resp.split(',') if s.strip()]
    valid = [s for s in chosen if s in all_symbols]
    invalid = [s for s in chosen if s not in all_symbols]
    if invalid:
        print(f"⚠️ Invalid symbol(s): {invalid}")
    if not valid:
        print("No valid symbols selected. Enabling all as fallback.")
        return all_symbols
    return valid


# ---- Defaults for fields that may not be present in older configs ----
_ML_GATE_DEFAULTS = {
    'enable_stacking': False,
    'max_size_multiplier': 1.5,
    'use_fourrier_gate': False,
    'fourrier_symbols': ["BreakX 1200"],
    'fourrier_buy_threshold': 0.5,
    'fourrier_sell_threshold': 0.5,
}


def save_config(config: dict, path: str = DEFAULT_CONFIG_PATH):
    config.setdefault('profit_lock_fraction', 0.5)
    config.setdefault('breakeven_trigger', 0.4)
    config.setdefault('use_regime_detection', True)
    # Preserve/seed ML gate fields
    for k, v in _ML_GATE_DEFAULTS.items():
        config.setdefault(k, v)
    with open(path, 'w') as f:
        json.dump(config, f, indent=2)
    print(f"✅ Configuration saved to {path}")


def load_config(path: str = DEFAULT_CONFIG_PATH) -> dict:
    if os.path.exists(path):
        with open(path, 'r') as f:
            config = json.load(f)
        config.setdefault('profit_lock_fraction', 0.5)
        config.setdefault('breakeven_trigger', 0.4)
        config.setdefault('use_regime_detection', True)
        # Fill in ML gate defaults if missing (never overwrites existing)
        for k, v in _ML_GATE_DEFAULTS.items():
            config.setdefault(k, v)
        return config
    return {}


if __name__ == "__main__":
    print("This module is designed to be imported by run_live.py.")
    print("Run: python feature/run_live.py")