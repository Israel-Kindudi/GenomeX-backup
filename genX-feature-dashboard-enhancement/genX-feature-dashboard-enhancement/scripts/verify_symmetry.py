"""
verify_symmetry.py — Re-run the directional bias inventory.

Reads backtest_reports/*_trades.csv (filename format:
    {strategy}_{symbol}_{tf}_{timestamp}_trades.csv)
and reports BUY/SELL counts per (strategy, timeframe).

Fails (exit 1) if any (strategy, tf) group has SELL% outside [40, 60].

Usage:
    python scripts/verify_symmetry.py
    python scripts/verify_symmetry.py --min-trades 200
    python scripts/verify_symmetry.py --report backtest_reports
"""
import argparse
import glob
import os
import re
import sys
from collections import defaultdict

import pandas as pd


VALID_TFS = {'M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1', 'W1'}
TARGET_LO, TARGET_HI = 40.0, 60.0


def parse_filename(path: str):
    """
    Parse {strategy}_{symbol}_{tf}_{timestamp}_trades.csv.

    Strategy and symbol can contain spaces, underscores, and parentheses,
    so we parse from the right: strip extension, then split off the last
    three underscore-separated tokens (timestamp, tf, and the trailing
    'trades'). Everything before that is 'strategy_symbol', which we can't
    unambiguously split without a known symbol list — we only need the
    strategy grouping for this script, so we return the whole prefix.
    """
    base = os.path.basename(path)
    if base.endswith('_trades.csv'):
        base = base[:-len('_trades.csv')]
    parts = base.split('_')

    # Right-most token is timestamp like 20261011_143022 → actually two tokens.
    # Then tf, then everything else is strategy_symbol.
    # Strategy_symbol may itself contain underscores, so walk from right.
    if len(parts) < 4:
        return None, None

    # Last two tokens = timestamp (date_hhmmss)
    timestamp = f"{parts[-2]}_{parts[-1]}"

    # Third-from-right = tf (hopefully)
    candidate_tf = parts[-3].upper()
    if candidate_tf not in VALID_TFS:
        # Fallback: search any token for a valid tf
        for p in reversed(parts):
            if p.upper() in VALID_TFS:
                candidate_tf = p.upper()
                break
        else:
            candidate_tf = 'UNKNOWN'

    # Everything before the tf token = strategy + symbol (ambiguous split)
    idx = None
    for i in range(len(parts) - 1, -1, -1):
        if parts[i].upper() == candidate_tf:
            idx = i
            break
    if idx is None:
        prefix = '_'.join(parts[:-3])
    else:
        prefix = '_'.join(parts[:idx])

    return prefix, candidate_tf


def strategy_from_prefix(prefix: str) -> str:
    """
    Extract a best-effort strategy label from the 'strategy_symbol' prefix.

    Strategy names we care about are known-vocabulary. Match the longest
    known strategy name that the prefix starts with; fall back to the
    whole prefix (truncated) if no match.
    """
    known = [
        "Scalping RSI+VWMA (default)",
        "Scalping RSI+VWMA (tuned)",
        "Scalping DMI+MACD (default)",
        "Scalping DMI+MACD (tuned)",
        "Scalping BB+MACD+TM (default)",
        "Scalping BB+MACD+TM (tuned)",
        "Scalping HMA+Stoch (default)",
        "Scalping HMA+Stoch (tuned)",
        "Scalping VWAP+StochRSI (default)",
        "Scalping VWAP+StochRSI (tuned)",
        "Scalping (default)",
        "Trend Following (default)",
        "Trend Following (tuned)",
        "Trend Following ADX (default)",
        "Trend Following ADX (tuned)",
        "Trend VWMA+SOTT (default)",
        "Trend VWMA+SOTT (tuned)",
        "Trend PMax+NSM (default)",
        "Trend PMax+NSM (tuned)",
        "Trend Aroon+RSI+SMA (default)",
        "Trend Aroon+RSI+SMA (tuned)",
    ]
    # Longest-match first
    for name in sorted(known, key=len, reverse=True):
        if prefix.startswith(name):
            return name
    # Fallback: truncate at first underscore after the first word
    return prefix[:45]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default="backtest_reports",
                    help="Directory containing *_trades.csv (default: backtest_reports)")
    ap.add_argument("--min-trades", type=int, default=100,
                    help="Minimum total trades per (strategy, tf) group to evaluate (default: 100)")
    args = ap.parse_args()

    pattern = os.path.join(args.report, "*_trades.csv")
    files = sorted(glob.glob(pattern))
    if not files:
        print(f"No *_trades.csv found under {args.report}/")
        sys.exit(2)

    # agg[(strategy, tf)] = {'BUY': n, 'SELL': n}
    agg = defaultdict(lambda: {'BUY': 0, 'SELL': 0})
    parse_failures = []

    for f in files:
        prefix, tf = parse_filename(f)
        if prefix is None or tf is None:
            parse_failures.append(f)
            continue
        strategy = strategy_from_prefix(prefix)
        try:
            df = pd.read_csv(f, usecols=['Direction'])
        except Exception as e:
            parse_failures.append(f"{f} (read error: {e})")
            continue
        for d in df['Direction'].dropna():
            d = str(d).strip().upper()
            if d in ('BUY', 'SELL'):
                agg[(strategy, tf)][d] += 1

    if not agg:
        print("No valid Direction values found.")
        print("Parse failures:")
        for pf in parse_failures[:20]:
            print(f"  - {pf}")
        sys.exit(2)

    print(f"{'Strategy':<40} {'TF':<5} {'BUY':>10} {'SELL':>10} {'Total':>10} {'SELL %':>8}  {'Verdict'}")
    print("-" * 100)

    failures = []
    skipped = []
    for (strategy, tf) in sorted(agg.keys()):
        b = agg[(strategy, tf)]['BUY']
        s = agg[(strategy, tf)]['SELL']
        total = b + s
        if total < args.min_trades:
            skipped.append((strategy, tf, total))
            verdict = 'SKIP (low n)'
            pct_str = f"{(s / total * 100) if total else 0:.1f}%"
            print(f"{strategy:<40} {tf:<5} {b:>10,} {s:>10,} {total:>10,} {pct_str:>8}  {verdict}")
            continue
        pct = s / total * 100
        if TARGET_LO <= pct <= TARGET_HI:
            verdict = 'OK'
        else:
            verdict = 'FAIL'
            failures.append((strategy, tf, pct, total))
        print(f"{strategy:<40} {tf:<5} {b:>10,} {s:>10,} {total:>10,} {pct:>7.1f}%  {verdict}")

    print("-" * 100)
    if skipped:
        print(f"\n{len(skipped)} group(s) skipped for low sample size (< {args.min_trades} trades).")

    if failures:
        print(f"\n{len(failures)} (strategy, tf) group(s) FAILED symmetry:")
        for strategy, tf, pct, n in failures:
            direction = 'too few SELL' if pct < TARGET_LO else 'too many SELL'
            print(f"  - {strategy} @ {tf}: SELL% = {pct:.1f}% ({direction}, n={n:,})")
        print("\nInvestigate: the strategy's exit-mirror logic may be asymmetric "
              "at this timeframe, OR the strategy was designed for another TF.")
        sys.exit(1)

    if parse_failures:
        print(f"\n{len(parse_failures)} file(s) failed to parse (first 5):")
        for pf in parse_failures[:5]:
            print(f"  - {pf}")

    print("\nAll (strategy, tf) groups with n >= "
          f"{args.min_trades} are symmetric. Ready for re-baseline.")
    sys.exit(0)


if __name__ == "__main__":
    main()