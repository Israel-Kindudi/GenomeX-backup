# quant_bt/cli.py
"""
Command-line interface for running backtests against MT5 CSV files.

Usage:
    # Single file, single strategy
    python -m quant_bt.cli backtest \\
        --file "data/clean/OHLC_BreakX 1200_M1.csv" \\
        --strategy pmax_nsm_trend \\
        --start 2025-01-01 --end 2025-12-31

    # All M5 files in a directory
    python -m quant_bt.cli backtest \\
        --dir data/clean --timeframe M5 \\
        --strategy adx_trend \\
        --out results/adx_m5.parquet

    # Compare multiple strategies on one file
    python -m quant_bt.cli compare \\
        --file "data/forex_data/OHLC_XAUUSD_i_M5.csv" \\
        --strategies pmax_nsm_trend,adx_trend,donchian_breakout,weltrade_logou_halflife
"""
import argparse
import sys
from pathlib import Path
import pandas as pd
import numpy as np

from quant_bt.data.mt5_loader import (
    MT5CSVLoader, LoadConfig, MultiSymbolLoader,
    MultiSymbolLoadConfig, MT5Resampler,
)
from quant_bt.engine.event_driven import EventDrivenBacktester
from quant_bt.engine.vectorized import VectorizedBacktester
from quant_bt.execution.costs import MT5SpreadCostModel, FixedCostModel
from quant_bt.execution.simulator import ExecutionConfig
from quant_bt.portfolio.manager import PortfolioConfig
from quant_bt.adapters.rule_strategy import RuleStrategyAdapter
from quant_bt.analysis.metrics import compute_metrics


def _load_single(path: str, start=None, end=None, resample_to=None):
    loader = MT5CSVLoader(LoadConfig())
    df = loader.load(path)
    
    if resample_to:
        df = MT5Resampler().resample_m1_to(df, resample_to)
    
    if start:
        df = df[df.index >= pd.Timestamp(start)]
    if end:
        df = df[df.index <= pd.Timestamp(end)]
    
    print(f"[load] {path}: {len(df)} bars "
          f"({df.index[0]} → {df.index[-1]}), "
          f"symbol={df.attrs.get('symbol')}, tf={df.attrs.get('timeframe')}")
    return df


def cmd_backtest(args):
    df = _load_single(args.file, args.start, args.end, args.resample)
    
    portfolio_cfg = PortfolioConfig(
        initial_capital=args.capital,
        max_open_positions=1,
        risk_per_trade_pct=args.risk_pct,
        max_position_pct=1.0,
    )
    
    # Cost model: use MT5 spread if available
    if 'spread' in df.columns or 'spread_price' in df.columns:
        cost_model = MT5SpreadCostModel()
        print("[cost] Using MT5SpreadCostModel (real spread)")
    else:
        cost_model = FixedCostModel(commission_bps=args.commission_bps,
                                    slippage_bps=args.slippage_bps)
        print(f"[cost] Using FixedCostModel (comm={args.commission_bps}bps, "
              f"slip={args.slippage_bps}bps)")
    
    adapter = RuleStrategyAdapter(
        strategy_name=args.strategy,
        stop_loss_pct=args.sl_pct,
        take_profit_pct=args.tp_pct,
    )
    
    bt = EventDrivenBacktester(
        portfolio_config=portfolio_cfg,
        cost_model=cost_model,
        execution_config=ExecutionConfig(),
    )
    
    result = bt.run(df, adapter, symbol=df.attrs.get('symbol', 'ASSET'))
    
    # Print
    print(f"\n=== Backtest: {args.strategy} on {df.attrs.get('symbol')} "
          f"({df.attrs.get('timeframe')}) ===")
    for k, v in result.metrics.items():
        if isinstance(v, float):
            print(f"  {k}: {v:.4f}")
        else:
            print(f"  {k}: {v}")
    
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        result.equity_curve.to_frame('equity').to_parquet(out_path.with_suffix('.equity.parquet'))
        if len(result.trades) > 0:
            result.trades.to_parquet(out_path.with_suffix('.trades.parquet'))
        print(f"\n[save] Results → {out_path.with_suffix('.equity.parquet')}")
    
    return result


def cmd_compare(args):
    df = _load_single(args.file, args.start, args.end, args.resample)
    strategies = [s.strip() for s in args.strategies.split(',')]
    
    rows = []
    for strat in strategies:
        try:
            adapter = RuleStrategyAdapter(
                strategy_name=strat,
                stop_loss_pct=args.sl_pct,
                take_profit_pct=args.tp_pct,
            )
            cost_model = (MT5SpreadCostModel() if 'spread' in df.columns
                          else FixedCostModel())
            bt = EventDrivenBacktester(
                PortfolioConfig(initial_capital=args.capital),
                cost_model, ExecutionConfig(),
            )
            result = bt.run(df, adapter, symbol=df.attrs.get('symbol', 'ASSET'))
            rows.append({
                'strategy': strat,
                'sharpe': result.metrics.get('sharpe', 0),
                'return_pct': result.metrics.get('total_return_pct', 0),
                'max_dd_pct': result.metrics.get('max_drawdown_pct', 0),
                'win_rate': result.metrics.get('win_rate_pct', 0),
                'n_trades': result.metrics.get('n_trades', 0),
                'profit_factor': result.metrics.get('profit_factor', 0),
                'calmar': result.metrics.get('calmar', 0),
            })
        except Exception as e:
            print(f"  [FAIL] {strat}: {e}")
            rows.append({'strategy': strat, 'sharpe': None})
    
    comparison = pd.DataFrame(rows).sort_values('sharpe', ascending=False)
    print("\n=== Comparison ===")
    print(comparison.to_string(index=False))
    
    if args.out:
        comparison.to_csv(args.out, index=False)
        print(f"\n[save] {args.out}")


def main():
    parser = argparse.ArgumentParser(prog='quant_bt')
    sub = parser.add_subparsers(dest='cmd', required=True)
    
    # backtest
    p = sub.add_parser('backtest')
    p.add_argument('--file', required=True)
    p.add_argument('--strategy', required=True)
    p.add_argument('--start', default=None)
    p.add_argument('--end', default=None)
    p.add_argument('--resample', default=None,
                   choices=['M5', 'M15', 'M30', 'H1', 'H4', 'D1'])
    p.add_argument('--capital', type=float, default=10000.0)
    p.add_argument('--risk-pct', type=float, default=1.0)
    p.add_argument('--sl-pct', type=float, default=1.0)
    p.add_argument('--tp-pct', type=float, default=2.0)
    p.add_argument('--commission-bps', type=float, default=5.0)
    p.add_argument('--slippage-bps', type=float, default=2.0)
    p.add_argument('--out', default=None)
    p.set_defaults(func=cmd_backtest)
    
    # compare
    p = sub.add_parser('compare')
    p.add_argument('--file', required=True)
    p.add_argument('--strategies', required=True,
                   help='Comma-separated list')
    p.add_argument('--start', default=None)
    p.add_argument('--end', default=None)
    p.add_argument('--resample', default=None,
                   choices=['M5', 'M15', 'M30', 'H1', 'H4', 'D1'])
    p.add_argument('--capital', type=float, default=10000.0)
    p.add_argument('--sl-pct', type=float, default=1.0)
    p.add_argument('--tp-pct', type=float, default=2.0)
    p.add_argument('--out', default=None)
    p.set_defaults(func=cmd_compare)
    
    args = parser.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()