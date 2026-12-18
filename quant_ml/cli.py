"""
quant_ml/cli.py — CLI for the ML training pipeline.

Usage:
    python -m quant_ml.cli train --data "path/to/ohlc.csv" \
        --strategies "quantX: adx_trend,quantX: donchian_breakout" \
        --folds 5 --hpo

    python -m quant_ml.cli validate --version v20261104_150000

    python -m quant_ml.cli list
"""
import argparse
import json
import logging
import sys
from pathlib import Path

from quant_ml.pipeline import Pipeline, PipelineConfig
from quant_ml.analysis.metrics import deflated_sharpe_ratio


def cmd_train(args):
    strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]
    if not strategies:
        print("✗ No strategies specified")
        return 1

    config = PipelineConfig(
        data_path=args.data,
        strategies=strategies,
        start_date=args.start,
        end_date=args.end,
        timeframe=args.timeframe,
        barrier_type=args.barrier,
        horizon_bars=args.horizon,
        n_splits=args.folds,
        embargo_bars=args.embargo,
        use_svm=not args.no_svm,
        ensemble_mode="heterogeneous" if not args.no_svm else "lgbm_only",
        enable_hpo=args.hpo,
        hpo_n_trials=args.hpo_trials,
        hpo_timeout_seconds=args.hpo_timeout,
        output_dir=args.output,
        version=args.version,
        verbose=not args.quiet,
    )

    print(f"=" * 76)
    print(f"  ML TRAINING PIPELINE")
    print(f"=" * 76)
    print(f"  Data:        {args.data}")
    print(f"  Strategies:  {len(strategies)}")
    print(f"  Folds:       {args.folds}")
    print(f"  HPO:         {args.hpo} ({args.hpo_trials} trials)")
    print(f"  SVM:         {not args.no_svm}")
    print(f"=" * 76)
    print()

    try:
        pipeline = Pipeline(config)
        report = pipeline.run()
    except Exception as e:
        print(f"✗ Pipeline failed: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        return 1

    print()
    print(report.summary())

    if report.is_significant:
        print(f"\n✅ Model is statistically significant (DSR={report.deflated_sharpe:.3f})")
        print(f"   Version: {report.version}")
        print(f"   Deploy:  Set this version as active in the live engine")
    else:
        print(f"\n⚠️  Model is NOT statistically significant (DSR={report.deflated_sharpe:.3f})")
        print(f"   Options:")
        print(f"   - Add more strategies (diversification)")
        print(f"   - Add more data (increase history)")
        print(f"   - Try different hyperparameters")
        print(f"   - Accept as-is if the mean edge is positive")

    return 0


def cmd_validate(args):
    model_dir = Path(args.models_root or "data/models") / args.version
    if not model_dir.exists():
        print(f"✗ Model version not found: {model_dir}")
        return 1

    report_file = model_dir / "report.json"
    if not report_file.exists():
        print(f"✗ Report not found: {report_file}")
        return 1

    with open(report_file) as f:
        report = json.load(f)

    print(f"=" * 76)
    print(f"  VALIDATION: {args.version}")
    print(f"=" * 76)
    print()

    agg = report.get("aggregate", {})
    print(f"  Mean edge:       {agg.get('mean_edge', 0):+.4f}")
    print(f"  Mean Sharpe:     {agg.get('mean_sharpe', 0):+.3f}")
    print(f"  Mean win rate:   {agg.get('mean_win_rate', 0) * 100:.1f}%")
    print(f"  Total trades:    {agg.get('total_trades', 0)}")
    print(f"  Deflated Sharpe: {agg.get('deflated_sharpe', 0):.3f}")
    print(f"  Significant:     {agg.get('is_significant', False)}")
    print()

    folds = report.get("folds", [])
    print(f"  Per-fold breakdown:")
    print(f"  {'Fold':<6} {'Taken':<7} {'MeanR':<9} {'WinRate':<9} {'Edge':<9} {'Sharpe':<9}")
    print(f"  {'-' * 60}")
    for f in folds:
        print(f"  {f['fold']:<6} {f['n_trades_taken']:<7} "
              f"{f['mean_r_taken']:>+8.3f} {f['win_rate_taken']*100:>7.1f}% "
              f"{f['edge']:>+8.3f} {f['sharpe']:>+8.2f}")

    return 0


def cmd_list(args):
    models_root = Path(args.models_root or "data/models")
    if not models_root.exists():
        print(f"No models directory: {models_root}")
        return 0

    versions = []
    for d in sorted(models_root.iterdir(), reverse=True):
        if d.is_dir():
            report_file = d / "report.json"
            if report_file.exists():
                try:
                    with open(report_file) as f:
                        r = json.load(f)
                    agg = r.get("aggregate", {})
                    versions.append({
                        "version": d.name,
                        "edge": agg.get("mean_edge", 0),
                        "sharpe": agg.get("mean_sharpe", 0),
                        "trades": agg.get("total_trades", 0),
                        "significant": agg.get("is_significant", False),
                    })
                except Exception:
                    pass

    if not versions:
        print(f"No trained models in {models_root}")
        return 0

    print(f"{'Version':<25} {'Edge':<10} {'Sharpe':<10} {'Trades':<8} {'Significant':<12}")
    print("-" * 66)
    for v in versions:
        sig = "✅ YES" if v["significant"] else "❌ NO"
        print(f"{v['version']:<25} {v['edge']:>+9.4f} {v['sharpe']:>+9.3f} "
              f"{v['trades']:<8} {sig:<12}")

    return 0


def main():
    parser = argparse.ArgumentParser(description="ML training pipeline")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # --- train ---
    p_train = sub.add_parser("train", help="Train a new model")
    p_train.add_argument("--data", required=True, help="Path to OHLC CSV")
    p_train.add_argument("--strategies", required=True,
                         help="Comma-separated strategy names")
    p_train.add_argument("--start", default=None, help="Start date")
    p_train.add_argument("--end", default=None, help="End date")
    p_train.add_argument("--timeframe", default="M5")
    p_train.add_argument("--barrier", default="atr",
                         choices=["fixed_pct", "atr", "sigma"])
    p_train.add_argument("--horizon", type=int, default=20)
    p_train.add_argument("--folds", type=int, default=5)
    p_train.add_argument("--embargo", type=int, default=40)
    p_train.add_argument("--no-svm", action="store_true")
    p_train.add_argument("--hpo", action="store_true",
                         help="Enable Optuna hyperparameter search")
    p_train.add_argument("--hpo-trials", type=int, default=30)
    p_train.add_argument("--hpo-timeout", type=int, default=300)
    p_train.add_argument("--output", default="data/models")
    p_train.add_argument("--version", default=None)
    p_train.add_argument("--quiet", action="store_true")
    p_train.set_defaults(func=cmd_train)

    # --- validate ---
    p_val = sub.add_parser("validate", help="Validate an existing model")
    p_val.add_argument("--version", required=True)
    p_val.add_argument("--models-root", default=None)
    p_val.set_defaults(func=cmd_validate)

    # --- list ---
    p_list = sub.add_parser("list", help="List all trained models")
    p_list.add_argument("--models-root", default=None)
    p_list.set_defaults(func=cmd_list)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())