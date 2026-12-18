"""
Run a walk-forward tuning pass on an addon strategy.

Example:
    python scripts/run_walkforward.py \
        --csv /path/to/BTCUSD_M1.csv \
        --symbol BTCUSD --timeframe M1 \
        --strategy ScalpingVolBreakout \
        --trials 60 --splits 3 \
        --train 1000 --val 250 --test 250 --embargo 20 \
        --cost_bps 1.0 \
        --out backtest_reports/experiments/wf_vol_breakout.json
"""

import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)
import argparse
import json
from pathlib import Path

import pandas as pd

from strategies.research.mt5_loader import normalize_mt5_df
from strategies.research.tune import tune_strategy, report_to_dataframe
from strategies.new.scalping_vol_breakout import ScalpingVolBreakout


from strategies.new.mean_reversion_ou import MeanReversionOU

STRATEGIES = {
    "ScalpingVolBreakout": ScalpingVolBreakout,
    "MeanReversionOU": MeanReversionOU,
}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--symbol", default="UNKNOWN")
    ap.add_argument("--timeframe", default="M1")
    ap.add_argument("--strategy", required=True, choices=list(STRATEGIES))
    ap.add_argument("--trials", type=int, default=60)
    ap.add_argument("--splits", type=int, default=3)
    ap.add_argument("--train", type=int, default=1000)
    ap.add_argument("--val", type=int, default=250)
    ap.add_argument("--test", type=int, default=250)
    ap.add_argument("--embargo", type=int, default=20)
    ap.add_argument("--cost_bps", type=float, default=1.0)
    ap.add_argument("--spread_price", type=float, default=0.0)
    ap.add_argument("--out", default="backtest_reports/experiments/wf_result.json")
    args = ap.parse_args()

    raw = pd.read_csv(args.csv)
    df = normalize_mt5_df(raw)

    feature_cfg = {"atr_period": 14}
    result = tune_strategy(
        strategy_cls=STRATEGIES[args.strategy],
        df=df,
        symbol=args.symbol,
        timeframe=args.timeframe,
        n_trials=args.trials,
        n_splits=args.splits,
        train=args.train,
        val=args.val,
        test=args.test,
        embargo=args.embargo,
        cost_bps=args.cost_bps,
        spread_price=args.spread_price,
        feature_cfg=feature_cfg,
    )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, default=str))

    df_report = report_to_dataframe(result)
    csv_path = out_path.with_suffix(".csv")
    df_report.to_csv(csv_path, index=False)

    print(f"Wrote {out_path}")
    print(f"Wrote {csv_path}")
    print(df_report.to_string(index=False))


if __name__ == "__main__":
    main()