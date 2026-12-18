"""
cell_coverage.py — read backtest_reports/*_trades.csv, aggregate per
(strategy, symbol), report trade count / Sharpe / PnL / win-rate, and
flag which cells meet the GA-eligibility threshold (n >= 100).

Usage:
    python scripts/cell_coverage.py
    python scripts/cell_coverage.py --min-trades 100 --top 40
"""
import argparse
import glob
import os
import re
import sys
from collections import defaultdict

import numpy as np
import pandas as pd


KNOWN_SYMBOLS = [
    # Add more as needed — the script also has a heuristic fallback
    "BreakX 600", "BreakX 1200", "BreakX 1800",
    "SwitchX 600", "SwitchX 1200", "SwitchX 1800",
    "TrendX 600", "TrendX 1200", "TrendX 1800",
    "PainX 200", "PainX 400", "PainX 600", "PainX 800",
    "PainX 1000", "PainX 1200", "PainX 1800", "PainX 2000",
    "GainX 400", "GainX 600", "GainX 999",
    "FlipX 1", "FlipX 2", "FlipX 3", "FlipX 4", "FlipX 5",
    "FX Vol 20", "FX Vol 40", "FX Vol 60", "FX Vol 80", "FX Vol 99",
    "MAX PainX 2000",
]


def parse_filename(path):
    base = os.path.basename(path)
    if not base.endswith('_trades.csv'):
        return None, None, None
    base = base[:-len('_trades.csv')]
    # Right side: tf + timestamp
    parts = base.split('_')
    if len(parts) < 4:
        return None, None, None
    # tf = third from right (heuristic)
    tf = parts[-3].upper()
    # strategy_symbol = everything before tf
    try:
        idx = next(i for i in range(len(parts) - 1, -1, -1)
                   if parts[i].upper() == tf)
    except StopIteration:
        return None, None, None
    prefix = '_'.join(parts[:idx])
    # Match longest known symbol suffix
    symbol = None
    for s in sorted(KNOWN_SYMBOLS, key=len, reverse=True):
        if prefix.endswith('_' + s) or prefix.endswith(s):
            symbol = s
            strategy = prefix[: -len(s)].rstrip('_') if prefix.endswith(s) else prefix
            break
    if symbol is None:
        # Fallback: assume last token is symbol
        strategy, _, symbol = prefix.rpartition('_')
    return strategy, symbol, tf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default="backtest_reports")
    ap.add_argument("--min-trades", type=int, default=100)
    ap.add_argument("--top", type=int, default=60)
    args = ap.parse_args()

    files = sorted(glob.glob(os.path.join(args.report, "*_trades.csv")))
    if not files:
        print(f"No *_trades.csv under {args.report}/")
        sys.exit(2)

    agg = defaultdict(lambda: {
        'trades': 0, 'wins': 0, 'pnl_sum': 0.0, 'pnl_list': []
    })
    parse_fails = 0

    for f in files:
        strategy, symbol, tf = parse_filename(f)
        if not strategy or not symbol:
            parse_fails += 1
            continue
        try:
            df = pd.read_csv(f, usecols=['PnL', 'Direction'])
        except Exception:
            parse_fails += 1
            continue
        key = (strategy, symbol)
        a = agg[key]
        pnl = pd.to_numeric(df['PnL'], errors='coerce').dropna()
        a['trades'] += len(pnl)
        a['wins'] += int((pnl > 0).sum())
        a['pnl_sum'] += float(pnl.sum())
        a['pnl_list'].extend(pnl.tolist())

    rows = []
    for (strategy, symbol), a in agg.items():
        n = a['trades']
        if n == 0:
            continue
        pnl = np.array(a['pnl_list'])
        win_rate = a['wins'] / n * 100
        mean = pnl.mean()
        std = pnl.std() if n > 1 else 0
        sharpe = mean / std * np.sqrt(n) if std > 0 else 0
        rows.append({
            'strategy': strategy,
            'symbol': symbol,
            'trades': n,
            'win_rate': win_rate,
            'pnl': a['pnl_sum'],
            'mean_pnl': mean,
            'sharpe': sharpe,
            'eligible': n >= args.min_trades,
        })

    rows.sort(key=lambda r: (-r['eligible'], -r['trades']))
    rows = rows[:args.top]

    print(f"{'Strategy':<38} {'Symbol':<16} {'Trades':>8} {'Win%':>7} {'PnL':>12} {'Sharpe':>8}  El")
    print("-" * 100)
    n_eligible = 0
    for r in rows:
        el = '✅' if r['eligible'] else '  '
        if r['eligible']:
            n_eligible += 1
        print(f"{r['strategy']:<38} {r['symbol']:<16} {r['trades']:>8,} "
              f"{r['win_rate']:>6.1f}% ${r['pnl']:>10,.0f} {r['sharpe']:>8.2f}  {el}")

    print("-" * 100)
    print(f"Eligible cells (n >= {args.min_trades}): {n_eligible}")
    if parse_fails:
        print(f"Parse failures: {parse_fails}")
    sys.exit(0)


if __name__ == "__main__":
    main()