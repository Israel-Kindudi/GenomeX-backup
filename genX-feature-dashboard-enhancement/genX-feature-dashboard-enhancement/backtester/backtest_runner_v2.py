#!/usr/bin/env python
"""
Backtest Runner – Compare multiple strategies on all symbols/timeframes.
Generates comprehensive reports including trade DNA for optimization.

Supports two markets:
    --market synthetic  (default)  → data/*.csv
    --market forex                 → data/forex_data/*.csv

PATCH (2026-10-13):
- Added --market and --symbols CLI flags.
- Forex files (OHLC_EURUSD_i_M5.csv) parse correctly: symbol=EURUSD_i, tf=M5.
- Synthetic filename parsing unchanged (BreakX 600_PERIODE_M5_data.csv).
"""
import sys
import os
import argparse
import pandas as pd
import numpy as np
from datetime import datetime
import glob
import time
import json
from tqdm import tqdm


project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from strategies import (
    ScalpingStrategyRSI_VWMA,
    TrendFollowingStrategy,
    ScalpingStrategy,
    TrendFollowingADX,
    ScalpingStrategyDMI_MACD,
    ScalpingStrategyBB_MACD_TM,
    ScalpingStrategyHMA_Stoch,
    ScalpingStrategyVWAP_StochRSI,
    TrendStrategyVWMA_SOTT,
    TrendStrategyPMax_NSM,
    TrendStrategyAroonRSI_SMA,
)
from backtester import FastBacktesterEngine
from backtester.metrics import PerformanceMetrics
from config import DATA_DIR, INITIAL_CAPITAL, RISK_PER_TRADE


# ============================================================================
#  FILENAME PARSERS
# ============================================================================
VALID_TFS = {'M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1'}


def parse_synthetic_name(basename):
    """
    'BreakX 600_PERIODE_M5_data' -> ('BreakX 600', 'M5')
    'BreakX 1200_PERIOD_M1'      -> ('BreakX 1200', 'M1')
    """
    parts = basename.split('_')
    timeframe = None
    symbol_parts = []
    for part in parts:
        if 'PERIOD' in part:
            tf_part = part.replace('PERIODE_', '').replace('PERIOD_', '')
            # Handle case where the TF is glued to the PERIOD token
            if tf_part in VALID_TFS:
                timeframe = tf_part
            else:
                # try splitting further
                for t in VALID_TFS:
                    if tf_part.endswith(t):
                        timeframe = t
                        break
                else:
                    timeframe = tf_part  # keep whatever we got
        elif part in VALID_TFS:
            timeframe = part
        else:
            symbol_parts.append(part)
    symbol = '_'.join(symbol_parts) if symbol_parts else basename
    return symbol, (timeframe or 'M5')


def parse_forex_name(basename):
    """
    'OHLC_EURUSD_i_M5'   -> ('EURUSD_i', 'M5')
    'OHLC_AUDJPY_i_M15'  -> ('AUDJPY_i', 'M15')
    'OHLC_XAUUSD_i_H1'   -> ('XAUUSD_i', 'H1')
    'OHLC_XAGUSD_i_D1'   -> ('XAGUSD_i', 'D1')
    """
    parts = basename.split('_')
    if len(parts) < 3:
        return basename, 'M5'

    # Find timeframe from the right
    timeframe = None
    tf_idx = None
    for i in range(len(parts) - 1, -1, -1):
        if parts[i] in VALID_TFS:
            timeframe = parts[i]
            tf_idx = i
            break

    if timeframe is None:
        return basename, 'M5'

    # Symbol = everything between 'OHLC' (parts[0]) and the timeframe token
    symbol_parts = parts[1:tf_idx]
    symbol = '_'.join(symbol_parts)
    # Strip leading OHLC_ if it slipped in
    if symbol.startswith('OHLC_'):
        symbol = symbol[5:]
    return symbol, timeframe


# ============================================================================
#  DATA LOADING
# ============================================================================
def load_data_from_path(csv_path):
    """Load OHLCV data from a given CSV path."""
    print(f"📂 Loading: {csv_path}")
    df = pd.read_csv(csv_path)
    df.columns = [col.lower() for col in df.columns]

    if 'time' in df.columns:
        df.rename(columns={'time': 'date'}, inplace=True)
    elif 'datetime' in df.columns:
        df.rename(columns={'datetime': 'date'}, inplace=True)

    if 'date' in df.columns:
        df['date'] = pd.to_datetime(df['date'])
    else:
        df.index = pd.to_datetime(df.index)
        df['date'] = df.index

    df = df.sort_values('date').reset_index(drop=True)

    col_map = {}
    for col in df.columns:
        lc = col.lower()
        if lc in ['open', 'o']:
            col_map[col] = 'Open'
        elif lc in ['high', 'h']:
            col_map[col] = 'High'
        elif lc in ['low', 'l']:
            col_map[col] = 'Low'
        elif lc in ['close', 'c']:
            col_map[col] = 'Close'
        elif lc in ['volume', 'vol', 'v', 'tick_volume']:
            col_map[col] = 'Volume'
        elif lc in ['date', 'time', 'datetime']:
            col_map[col] = 'Date'

    df = df.rename(columns=col_map)

    required = ['Date', 'Open', 'High', 'Low', 'Close']
    missing = [c for c in required if c not in df.columns]
    if missing:
        print(f"⚠️ Missing columns: {missing}")
        return None

    if 'Volume' not in df.columns:
        df['Volume'] = 1

    df = df.dropna(subset=['Open', 'High', 'Low', 'Close'])
    return df


def load_dna_context(symbol, timeframe='5m'):
    """Load DNA context for a symbol."""
    dna_file = f"dna_results/{symbol}_{timeframe}_DNA.json"
    if os.path.exists(dna_file):
        try:
            with open(dna_file, 'r') as f:
                return json.load(f)
        except Exception:
            pass
    return None


# ============================================================================
#  BACKTEST RUNNER
# ============================================================================
def run_backtest(df, strategy, strategy_name, symbol, timeframe,
                 verbose=False, dna_context=None, output_dir="backtest_reports"):
    print(f"  ▶️ Running {strategy_name}...")
    start_time = time.time()

    try:
        engine = FastBacktesterEngine(
            df=df,
            strategy=strategy,
            symbol=symbol,
            initial_capital=INITIAL_CAPITAL,
            risk_per_trade=RISK_PER_TRADE,
            timeframe=timeframe,
            verbose=verbose,
            dna_context=dna_context,
        )
        report = engine.run(show_progress=True)
        elapsed = time.time() - start_time

        saved_files = PerformanceMetrics.save_report(
            report,
            strategy_name,
            symbol,
            timeframe=timeframe,
            output_dir=output_dir,
        )

        print(f"  ✅ {strategy_name}: {report['total_trades']} trades, "
              f"Sharpe: {report['sharpe_ratio']:.2f}, "
              f"PnL: ${report['total_pnl']:.2f} "
              f"({elapsed:.1f}s)")
        return report, saved_files

    except Exception as e:
        print(f"  ❌ {strategy_name} failed: {e}")
        import traceback
        traceback.print_exc()
        return {
            'total_trades': 0,
            'win_rate': 0,
            'profit_factor': 0,
            'total_pnl': 0,
            'return_pct': 0,
            'sharpe_ratio': 0,
            'max_drawdown': 0,
            'trades_df': pd.DataFrame(),
            'trade_dna': [],
            'equity_df': pd.DataFrame(),
        }, None


# ============================================================================
#  STRATEGY DEFINITIONS
# ============================================================================
def build_strategy_defs():
    """Return the list of (name, strategy_instance) tuples."""
    return [
        ('Scalping RSI+VWMA (default)', ScalpingStrategyRSI_VWMA()),
        ('Scalping RSI+VWMA (tuned)', ScalpingStrategyRSI_VWMA(
            rsi_period=7, vwma_period=15, sma_200=180, sma_12=10)),
        ('Trend Following (default)', TrendFollowingStrategy()),
        ('Trend Following ADX (default)', TrendFollowingADX()),
        ('Scalping (default)', ScalpingStrategy()),
        ('Scalping DMI+MACD (default)', ScalpingStrategyDMI_MACD()),
        ('Scalping DMI+MACD (tuned)', ScalpingStrategyDMI_MACD(
            dmi_period=10, stoch_k=10, stoch_d=2,
            macd_fast=8, macd_slow=21, macd_signal=7,
            stop_multiplier=1.2, take_profit_multiplier=1.8)),
        ('Scalping BB+MACD+TM (default)', ScalpingStrategyBB_MACD_TM()),
        ('Scalping BB+MACD+TM (tuned)', ScalpingStrategyBB_MACD_TM(
            macd_fast=10, macd_slow=21, macd_signal=7,
            bb_period=15, bb_std=1.8, tm_period=15,
            stop_multiplier=1.2, take_profit_multiplier=1.8)),
        ('Scalping HMA+Stoch (default)', ScalpingStrategyHMA_Stoch()),
        ('Scalping HMA+Stoch (tuned)', ScalpingStrategyHMA_Stoch(
            hma_period=20, stoch_k=10, stoch_d=3, stoch_smooth=5,
            stop_multiplier=1.2, take_profit_multiplier=1.8)),
        ('Scalping VWAP+StochRSI (default)', ScalpingStrategyVWAP_StochRSI()),
        ('Scalping VWAP+StochRSI (tuned)', ScalpingStrategyVWAP_StochRSI(
            vwap_band_multiplier=1.2, sma_period=400,
            stoch_rsi_period=10, stoch_rsi_k=2, stoch_rsi_d=2,
            stop_multiplier=1.2, take_profit_multiplier=1.8)),
        ('Trend VWMA+SOTT (default)', TrendStrategyVWMA_SOTT()),
        ('Trend VWMA+SOTT (tuned)', TrendStrategyVWMA_SOTT(
            vwma_fast=6, vwma_slow=25,
            sott_k=80, sott_k_smooth=8,
            sott_ott_period=2, sott_ott_percent=0.3,
            stop_multiplier=1.2, take_profit_multiplier=2.0)),
        ('Trend PMax+NSM (default)', TrendStrategyPMax_NSM()),
        ('Trend PMax+NSM (tuned)', TrendStrategyPMax_NSM(
            atr_length=6, atr_multiplier=3.0, ma_length=8,
            macd_fast=10, macd_slow=21, macd_signal=7,
            stop_multiplier=1.2, take_profit_multiplier=2.0)),
        ('Trend Aroon+RSI+SMA (default)', TrendStrategyAroonRSI_SMA()),
        ('Trend Aroon+RSI+SMA (tuned)', TrendStrategyAroonRSI_SMA(
            aroon_period=10, rsi_period=10, sma_period=8,
            stop_multiplier=1.2, take_profit_multiplier=2.0)),
    ]


# ============================================================================
#  MAIN
# ============================================================================
def main():
    parser = argparse.ArgumentParser(description="GenX backtest runner")
    parser.add_argument("--market", choices=["synthetic", "forex"],
                        default="synthetic",
                        help="Which dataset to run: synthetic (data/) or "
                             "forex (data/forex_data/).")
    parser.add_argument("--symbols", type=str, default=None,
                        help="Comma-separated symbol filter (optional).")
    parser.add_argument("--out-dir", type=str, default=None,
                        help="Override output directory (default: backtest_reports "
                             "for synthetic, backtest_reports_forex for forex).")
    parser.add_argument("--summary-name", type=str, default=None,
                        help="Override summary CSV filename "
                             "(default: backtest_full_summary.csv).")
    args = parser.parse_args()

    # ---- Resolve data dir + optional symbol filter by market ----
    if args.market == "forex":
        from config_forex import DATA_DIR_FOREX, FOREX_ALL
        market_data_dir = DATA_DIR_FOREX
        symbol_filter = list(FOREX_ALL)
        default_out_dir = "backtest_reports_forex"
        default_summary = "backtest_full_summary_forex.csv"
    else:
        market_data_dir = DATA_DIR
        symbol_filter = None
        default_out_dir = "backtest_reports"
        default_summary = "backtest_full_summary.csv"

    if args.symbols:
        symbol_filter = [s.strip() for s in args.symbols.split(",") if s.strip()]

    out_dir = args.out_dir or default_out_dir
    summary_name = args.summary_name or default_summary
    os.makedirs(out_dir, exist_ok=True)

    print("\n" + "=" * 80)
    print(f"🧬 SYNTHX BACKTEST RUNNER ({args.market.upper()})")
    print("=" * 80)
    print(f"Data Directory: {market_data_dir}")
    print(f"Output Directory: {out_dir}")
    print(f"Initial Capital: ${INITIAL_CAPITAL:,.2f}")
    print(f"Risk per Trade: {RISK_PER_TRADE:.1f}%")
    if symbol_filter:
        print(f"Symbol filter: {symbol_filter}")
    print("=" * 80)

    csv_files = sorted(glob.glob(f"{market_data_dir}/*.csv"))

    # Optional symbol filter
    if symbol_filter:
        csv_files = [
            f for f in csv_files
            if any(s in os.path.basename(f) for s in symbol_filter)
        ]

    if not csv_files:
        print(f"❌ No CSV files found in {market_data_dir}/.")
        return

    print(f"\n📊 Found {len(csv_files)} data files:")
    for f in csv_files:
        print(f"  - {os.path.basename(f)}")

    strategy_defs = build_strategy_defs()
    all_results = []

    for csv_path in csv_files:
        basename = os.path.basename(csv_path).replace('.csv', '')

        if args.market == "forex":
            symbol, timeframe = parse_forex_name(basename)
        else:
            symbol, timeframe = parse_synthetic_name(basename)

        print(f"\n📊 Processing: {symbol} ({timeframe})")
        df = load_data_from_path(csv_path)
        if df is None:
            continue
        print(f"   Loaded {len(df):,} bars")

        dna_context = load_dna_context(symbol, timeframe)
        if dna_context:
            print(f"   Loaded DNA context")

        for strategy_name, strategy in strategy_defs:
            report, saved = run_backtest(
                df, strategy, strategy_name, symbol, timeframe,
                verbose=False, dna_context=dna_context,
                output_dir=out_dir,
            )
            all_results.append({
                'Symbol': symbol,
                'Timeframe': timeframe,
                'Strategy': strategy_name,
                'Trades': report['total_trades'],
                'Win Rate %': report['win_rate'],
                'Profit Factor': report['profit_factor'],
                'Total PnL': report['total_pnl'],
                'Return %': report['return_pct'],
                'Sharpe': report['sharpe_ratio'],
                'Max DD %': report['max_drawdown'],
            })

    # --- Summary across all ---
    print("\n" + "=" * 100)
    print(f"📊 FULL BACKTEST SUMMARY ({args.market.upper()})")
    print("=" * 100)
    summary_df = pd.DataFrame(all_results)
    display_cols = ['Symbol', 'Timeframe', 'Strategy', 'Trades', 'Win Rate %',
                    'Profit Factor', 'Total PnL', 'Return %', 'Sharpe', 'Max DD %']
    if not summary_df.empty:
        print(summary_df[display_cols].to_string(index=False))

    summary_df.to_csv(summary_name, index=False)
    print(f"\n💾 Full summary saved to {summary_name}")

    # Best by Sharpe
    valid = summary_df[summary_df['Trades'] >= 5]
    if not valid.empty:
        best_idx = valid['Sharpe'].idxmax()
        best = valid.loc[best_idx]
        print(f"\n🏆 Best overall by Sharpe: {best['Strategy']} on "
              f"{best['Symbol']} ({best['Timeframe']})")
        print(f"   Sharpe: {best['Sharpe']:.2f}, Trades: {best['Trades']}, "
              f"PnL: ${best['Total PnL']:.2f}")


if __name__ == "__main__":
    main()