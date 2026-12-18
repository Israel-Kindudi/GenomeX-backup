"""Bounded chronological optimizer for QuantX strategies and cached OHLC data."""

from __future__ import annotations

import argparse
import ast
import csv
import inspect
import json
import math
import os
import re
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

from quant_bt.engine.vectorized import VectorizedBacktester
from quant_strategies.core.base import StrategyConfig
from quant_strategies.strategies import STRATEGY_REGISTRY, get_strategy


QUANTX_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = QUANTX_ROOT.parent
DEFAULT_CONFIG = (
    WORKSPACE_ROOT
    / "genX-feature-dashboard-enhancement"
    / "genX-feature-dashboard-enhancement"
    / "utils"
    / "live_config_interactive.json"
)
DEFAULT_DATA_DIR = (
    WORKSPACE_ROOT
    / "genX-feature-dashboard-enhancement"
    / "genX-feature-dashboard-enhancement"
    / "mining_results"
    / "bar_cache"
)

UNAVAILABLE_INPUTS = {
    "markov_regime_transition": "requires a volatility series; cached files contain price OHLC only",
    "momentum_rotation": "requires a multi-asset return panel; cache files are single-market",
    "pairs_trading": "requires a paired close_pair series; cache files are single-market",
    "term_structure_carry": "requires a volatility term-structure input",
    "vol_of_vol_cascade": "requires VIX and VVIX inputs",
    "volatility_contagion_pca": "requires a cross-asset volatility panel",
    "weltrade_cross_ratio": "requires two aligned market close series",
    "signal_voting_ensemble": "requires configured component strategies; none are supplied by the live config",
    "hurst_regime_switch": "per-bar rescaled-range estimation is too slow for the 36-file sweep",
    "weltrade_serial_corr_cascade": "rolling autocorrelation is too slow for the 36-file sweep",
}

OUTPUT_COLUMNS = [
    "strategy",
    "symbol",
    "data_file",
    "bars",
    "train_bars",
    "train_start",
    "train_end",
    "holdout_bars",
    "holdout_start",
    "holdout_end",
    "tuned_parameter",
    "best_value",
    "train_sharpe",
    "train_return_pct",
    "train_max_drawdown_pct",
    "train_trades",
    "holdout_sharpe",
    "holdout_return_pct",
    "holdout_max_drawdown_pct",
    "holdout_trades",
    "holdout_profit_factor",
    "status",
]


def _strategy_config_names(config_path: Path) -> list[str]:
    with config_path.open(encoding="utf-8") as file:
        config = json.load(file)
    names = []
    for entry in config.get("strategies", []):
        prefix, separator, name = entry.partition(":")
        if separator and prefix.strip().lower() == "quantx":
            names.append(name.strip().lower())
    if not names:
        raise ValueError(f"No 'quantX:' strategies found in {config_path}")
    return list(dict.fromkeys(names))


def _load_ohlc(path: Path) -> pd.DataFrame:
    frame = pd.read_parquet(path)
    frame = frame.rename(columns={column: str(column).lower() for column in frame.columns})
    if "time" in frame.columns:
        frame["time"] = pd.to_datetime(frame["time"], errors="raise")
        frame = frame.set_index("time")
    if not {"open", "high", "low", "close"}.issubset(frame.columns):
        raise ValueError(f"{path.name} must contain open, high, low, and close columns")
    if not isinstance(frame.index, pd.DatetimeIndex):
        raise ValueError(f"{path.name} has no datetime time column")
    if frame.index.has_duplicates:
        raise ValueError(f"{path.name} contains duplicate timestamps")

    frame = frame.sort_index()
    for column in ("open", "high", "low", "close"):
        frame[column] = pd.to_numeric(frame[column], errors="raise")
    if not frame[["open", "high", "low", "close"]].map(math.isfinite).all().all():
        raise ValueError(f"{path.name} contains non-finite OHLC values")
    if (frame["close"] <= 0).any():
        raise ValueError(f"{path.name} contains non-positive close prices")
    if (frame["high"] < frame["low"]).any():
        raise ValueError(f"{path.name} contains high prices below low prices")
    if (
        (frame["high"] < frame[["open", "close"]].max(axis=1)).any()
        or (frame["low"] > frame[["open", "close"]].min(axis=1)).any()
    ):
        raise ValueError(f"{path.name} contains inconsistent OHLC bars")
    return frame


@lru_cache(maxsize=None)
def _strategy_source(strategy_class: type) -> str:
    return inspect.getsource(strategy_class)


def _is_parameter_mapping(node: ast.AST, aliases: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in aliases
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "params"
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "config"
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id == "self"
    )


@lru_cache(maxsize=None)
def _numeric_parameter_defaults(strategy_class: type) -> list[tuple[str, Any]]:
    tree = ast.parse(_strategy_source(strategy_class))
    aliases: set[str] = set()
    parameter_calls = sorted(ast.walk(tree), key=lambda node: getattr(node, "lineno", 0))
    for node in parameter_calls:
        if isinstance(node, ast.Assign) and _is_parameter_mapping(node.value, set()):
            aliases.update(
                target.id for target in node.targets if isinstance(target, ast.Name)
            )
        elif isinstance(node, ast.AnnAssign) and _is_parameter_mapping(node.value, set()):
            if isinstance(node.target, ast.Name):
                aliases.add(node.target.id)

    defaults: list[tuple[str, Any]] = []
    seen: set[str] = set()
    parameter_calls = sorted(ast.walk(tree), key=lambda node: getattr(node, "lineno", 0))
    for node in parameter_calls:
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and _is_parameter_mapping(node.func.value, aliases)
            and len(node.args) > 1
        ):
            continue
        try:
            value = ast.literal_eval(node.args[1])
        except (ValueError, TypeError):
            continue
        if isinstance(value, bool) or not (
            isinstance(value, (int, float))
            or (
                isinstance(value, (list, tuple))
                and value
                and all(
                    isinstance(item, (int, float)) and not isinstance(item, bool)
                    for item in value
                )
            )
        ):
            continue
        key = node.args[0].value
        if key not in seen:
            defaults.append((key, value))
            seen.add(key)
    return defaults


def _nearby_values(default: Any) -> list[Any]:
    if isinstance(default, (list, tuple)):
        candidates = []
        for factor in (0.8, 1.2):
            values = []
            for item in default:
                scaled = item * factor
                values.append(
                    max(1, round(scaled))
                    if isinstance(item, int)
                    else round(scaled, 8)
                )
            for index in range(1, len(values)):
                if values[index] <= values[index - 1]:
                    values[index] = values[index - 1] + 1
            if values != list(default) and values not in candidates:
                candidates.append(values)
        return candidates

    if isinstance(default, int):
        lower = max(1, round(default * 0.8))
        upper = max(1, round(default * 1.2))
        if lower == default:
            lower = max(1, default - 1)
        if upper == default:
            upper = default + 1
        values: list[int | float] = [lower, upper]
    else:
        delta = abs(default) * 0.2 if default else 0.2
        values = [round(default - delta, 8), round(default + delta, 8)]
    return list(dict.fromkeys(value for value in values if value != default))


def _candidate_params(
    strategy_class: type, max_parameters: int
) -> list[tuple[str | None, Any, dict[str, Any]]]:
    trials: list[tuple[str | None, Any, dict[str, Any]]] = [(None, None, {})]
    for key, default in _numeric_parameter_defaults(strategy_class)[:max_parameters]:
        for value in _nearby_values(default):
            if (
                isinstance(value, (list, tuple))
                and len(value) > 1
                and all(isinstance(item, int) for item in value)
                and key in {"ema_periods", "periods"}
                and value != sorted(value)
            ):
                continue
            trials.append((key, value, {key: value}))
    return trials


@lru_cache(maxsize=None)
def _has_negative_shift(strategy_class: type) -> bool:
    tree = ast.parse(_strategy_source(strategy_class))
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "shift"
            and node.args
        ):
            continue
        if isinstance(node.args[0], ast.UnaryOp) and isinstance(node.args[0].op, ast.USub):
            return True
    return False


@lru_cache(maxsize=None)
def _uses_volume(strategy_class: type) -> bool:
    tree = ast.parse(_strategy_source(strategy_class))
    return any(
        isinstance(node, ast.Subscript)
        and isinstance(node.ctx, ast.Load)
        and isinstance(node.value, ast.Name)
        and node.value.id == "df"
        and isinstance(node.slice, ast.Constant)
        and node.slice.value == "volume"
        for node in ast.walk(tree)
    )


def _static_skip_reason(name: str, strategy_class: type, frame: pd.DataFrame) -> str | None:
    if name in UNAVAILABLE_INPUTS:
        return UNAVAILABLE_INPUTS[name]
    if _has_negative_shift(strategy_class):
        return "signal construction uses future-shifted returns; optimization would leak holdout outcomes"
    if _uses_volume(strategy_class) and "volume" not in frame.columns:
        return "requires volume, which is absent from the cached OHLC data"
    if not _numeric_parameter_defaults(strategy_class):
        return "no tunable numeric strategy parameters are exposed for the automatic search"
    return None


def _metrics_row(
    strategy: str,
    symbol: str,
    data_file: str,
    bars: int,
    train_bars: int,
    train_start: Any,
    train_end: Any,
    holdout_bars: int,
    holdout_start: Any,
    holdout_end: Any,
    parameter: str | None,
    value: Any,
    train: dict[str, Any],
    holdout: dict[str, Any],
) -> dict[str, Any]:
    return {
        "strategy": strategy,
        "symbol": symbol,
        "data_file": data_file,
        "bars": bars,
        "train_bars": train_bars,
        "train_start": train_start,
        "train_end": train_end,
        "holdout_bars": holdout_bars,
        "holdout_start": holdout_start,
        "holdout_end": holdout_end,
        "tuned_parameter": parameter or "",
        "best_value": value if value is not None else "",
        "train_sharpe": train.get("sharpe", 0.0),
        "train_return_pct": train.get("total_return_pct", 0.0),
        "train_max_drawdown_pct": train.get("max_drawdown_pct", 0.0),
        "train_trades": train.get("n_trades", 0),
        "holdout_sharpe": holdout.get("sharpe", 0.0),
        "holdout_return_pct": holdout.get("total_return_pct", 0.0),
        "holdout_max_drawdown_pct": holdout.get("max_drawdown_pct", 0.0),
        "holdout_trades": holdout.get("n_trades", 0),
        "holdout_profit_factor": holdout.get("profit_factor", 0.0),
        "status": "ok",
    }


def _score(
    strategy_name: str,
    data: pd.DataFrame,
    signals: pd.Series,
    commission_bps: float,
    slippage_bps: float,
) -> dict[str, Any]:
    result = VectorizedBacktester(
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        timeframe="M5",
    ).run(data, signals)
    return result.metrics


def _append_csv(path: Path, columns: list[str], row: dict[str, Any]) -> None:
    write_header = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        if write_header:
            writer.writeheader()
        writer.writerow(row)


def _process_market(
    data_path: Path,
    strategy_names: list[str],
    max_parameters: int,
    train_fraction: float,
    min_train_trades: int,
    min_holdout_trades: int,
    commission_bps: float,
    slippage_bps: float,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    symbol = re.sub(r"_M5_.*$", "", data_path.stem)
    summary_rows: list[dict[str, Any]] = []
    skipped_rows: list[dict[str, Any]] = []

    def skip(strategy: str, reason: str) -> None:
        skipped_rows.append(
            {
                "strategy": strategy,
                "symbol": symbol,
                "data_file": data_path.name,
                "reason": reason,
            }
        )

    try:
        frame = _load_ohlc(data_path)
    except Exception as error:
        for strategy_name in strategy_names:
            skip(strategy_name, f"invalid data: {type(error).__name__}: {error}")
        return symbol, summary_rows, skipped_rows

    if len(frame) < 50:
        reason = f"only {len(frame)} bars; at least 50 are required"
        for strategy_name in strategy_names:
            skip(strategy_name, reason)
        return symbol, summary_rows, skipped_rows

    split = int(len(frame) * train_fraction)
    train_data = frame.iloc[:split]
    holdout_data = frame.iloc[split:]

    for strategy_name in strategy_names:
        strategy_class = STRATEGY_REGISTRY.get(strategy_name)
        if strategy_class is None:
            skip(strategy_name, "strategy is not present in STRATEGY_REGISTRY")
            continue

        reason = _static_skip_reason(strategy_name, strategy_class, frame)
        if reason:
            skip(strategy_name, reason)
            continue

        best: tuple[
            tuple[float, float, float],
            str | None,
            Any,
            dict[str, Any],
            pd.Series,
        ] | None = None
        errors: list[str] = []
        for parameter, value, params in _candidate_params(
            strategy_class, max_parameters
        ):
            try:
                strategy = get_strategy(
                    strategy_name,
                    StrategyConfig(
                        name=strategy_name,
                        timeframe="5m",
                        params=params,
                    ),
                )
                generated = strategy.generate_signals(frame.copy())
                if "signal" not in generated.columns:
                    raise ValueError("strategy did not return a signal column")
                signals = pd.to_numeric(generated["signal"], errors="raise").fillna(0)
                if not signals.isin([-2, -1, 0, 1, 2]).all():
                    raise ValueError("signal values must be in {-2, -1, 0, 1, 2}")
                train_metrics = _score(
                    strategy_name,
                    train_data,
                    signals.reindex(train_data.index),
                    commission_bps,
                    slippage_bps,
                )
                trade_count = int(train_metrics.get("n_trades", 0))
                sharpe = float(train_metrics.get("sharpe", 0.0))
                if trade_count < min_train_trades or not math.isfinite(sharpe):
                    continue
                rank = (
                    sharpe,
                    float(train_metrics.get("total_return_pct", 0.0)),
                    -abs(float(train_metrics.get("max_drawdown_pct", 0.0))),
                )
                if best is None or rank > best[0]:
                    best = (rank, parameter, value, train_metrics, signals)
            except Exception as error:
                errors.append(f"{parameter}={value}: {type(error).__name__}: {error}")

        if errors:
            skip(
                strategy_name,
                f"{len(errors)} candidate trial(s) failed: " + "; ".join(errors[:3]),
            )

        if best is None:
            error_detail = "; ".join(errors[:3])
            reason = (
                f"no candidate met the {min_train_trades}-trade training guard"
                if not error_detail
                else f"all candidates failed or were ineligible; {error_detail}"
            )
            skip(strategy_name, reason)
            continue

        _, parameter, value, train_metrics, selected_signals = best
        holdout_metrics = _score(
            strategy_name,
            holdout_data,
            selected_signals.reindex(holdout_data.index),
            commission_bps,
            slippage_bps,
        )
        status = (
            "ok"
            if int(holdout_metrics.get("n_trades", 0)) >= min_holdout_trades
            else f"holdout_below_{min_holdout_trades}_trades"
        )
        row = _metrics_row(
            strategy_name,
            symbol,
            data_path.name,
            len(frame),
            len(train_data),
            train_data.index[0],
            train_data.index[-1],
            len(holdout_data),
            holdout_data.index[0],
            holdout_data.index[-1],
            parameter,
            value,
            train_metrics,
            holdout_metrics,
        )
        row["status"] = status
        summary_rows.append(row)

    return symbol, summary_rows, skipped_rows


def run_optimization(
    config_path: Path = DEFAULT_CONFIG,
    data_dir: Path = DEFAULT_DATA_DIR,
    output_dir: Path | None = None,
    strategy_filter: set[str] | None = None,
    symbol_filter: set[str] | None = None,
    max_parameters: int = 1,
    train_fraction: float = 0.8,
    min_train_trades: int = 10,
    min_holdout_trades: int = 3,
    commission_bps: float = 5.0,
    slippage_bps: float = 2.0,
    workers: int | None = None,
) -> Path:
    if not 0.5 <= train_fraction < 1:
        raise ValueError("train_fraction must be at least 0.5 and below 1")
    if max_parameters < 1:
        raise ValueError("max_parameters must be at least 1")
    if min_train_trades < 1 or min_holdout_trades < 0:
        raise ValueError("trade-count guards must be non-negative and training must be positive")
    if workers is None:
        workers = max(1, min(8, (os.cpu_count() or 1) - 1))
    if workers < 1:
        raise ValueError("workers must be at least 1")

    strategy_names = _strategy_config_names(config_path)
    if strategy_filter:
        strategy_names = [name for name in strategy_names if name in strategy_filter]
    if not strategy_names:
        raise ValueError("No configured QuantX strategies match the requested filter")

    data_paths = sorted(data_dir.glob("*_M5_*.parquet"))
    if symbol_filter:
        data_paths = [
            path
            for path in data_paths
            if path.stem.lower() in symbol_filter
            or re.sub(r"_M5_.*$", "", path.stem).lower() in symbol_filter
        ]
    if not data_paths:
        raise ValueError(f"No matching M5 parquet files found in {data_dir}")

    if output_dir is None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        output_dir = QUANTX_ROOT / "results" / f"quantx_optimization_{stamp}"
    output_dir.mkdir(parents=True, exist_ok=False)
    summary_path = output_dir / "summary.csv"
    skipped_path = output_dir / "skipped.csv"
    skipped_columns = ["strategy", "symbol", "data_file", "reason"]

    metadata = {
        "config": str(config_path),
        "data_dir": str(data_dir),
        "strategies_requested": strategy_names,
        "data_files": [path.name for path in data_paths],
        "train_fraction": train_fraction,
        "min_train_trades": min_train_trades,
        "min_holdout_trades": min_holdout_trades,
        "commission_bps": commission_bps,
        "slippage_bps": slippage_bps,
        "workers": workers,
        "search": (
            "baseline plus lower/upper 20% perturbations of up to "
            f"{max_parameters} numeric parameters, one parameter at a time"
        ),
        "holdout": "last chronological segment; never used to select parameters",
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    metadata_path = output_dir / "metadata.json"
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    if workers == 1:
        results = (
            _process_market(
                data_path,
                strategy_names,
                max_parameters,
                train_fraction,
                min_train_trades,
                min_holdout_trades,
                commission_bps,
                slippage_bps,
            )
            for data_path in data_paths
        )
        for completed, (symbol, summary_rows, skipped_rows) in enumerate(
            results, start=1
        ):
            for row in summary_rows:
                _append_csv(summary_path, OUTPUT_COLUMNS, row)
            for row in skipped_rows:
                _append_csv(skipped_path, skipped_columns, row)
            print(
                f"[{completed}/{len(data_paths)} markets] {symbol}: "
                f"{len(summary_rows)} optimized, {len(skipped_rows)} exclusions",
                flush=True,
            )
    else:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(
                    _process_market,
                    data_path,
                    strategy_names,
                    max_parameters,
                    train_fraction,
                    min_train_trades,
                    min_holdout_trades,
                    commission_bps,
                    slippage_bps,
                ): data_path
                for data_path in data_paths
            }
            for completed, future in enumerate(as_completed(futures), start=1):
                data_path = futures[future]
                try:
                    symbol, summary_rows, skipped_rows = future.result()
                except Exception as error:
                    symbol = re.sub(r"_M5_.*$", "", data_path.stem)
                    summary_rows = []
                    skipped_rows = [
                        {
                            "strategy": strategy_name,
                            "symbol": symbol,
                            "data_file": data_path.name,
                            "reason": (
                                f"worker failed: {type(error).__name__}: {error}"
                            ),
                        }
                        for strategy_name in strategy_names
                    ]

                for row in summary_rows:
                    _append_csv(summary_path, OUTPUT_COLUMNS, row)
                for row in skipped_rows:
                    _append_csv(skipped_path, skipped_columns, row)
                print(
                    f"[{completed}/{len(data_paths)} markets] {symbol}: "
                    f"{len(summary_rows)} optimized, {len(skipped_rows)} exclusions",
                    flush=True,
                )

    if not summary_path.exists():
        summary_path.write_text(",".join(OUTPUT_COLUMNS) + "\n", encoding="utf-8")
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--strategies", nargs="+", help="Optional QuantX strategy names")
    parser.add_argument("--symbols", nargs="+", help="Optional cache file stems or symbols")
    parser.add_argument("--max-parameters", type=int, default=1)
    parser.add_argument("--train-fraction", type=float, default=0.8)
    parser.add_argument("--min-train-trades", type=int, default=10)
    parser.add_argument("--min-holdout-trades", type=int, default=3)
    parser.add_argument("--commission-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument(
        "--workers",
        type=int,
        default=max(1, min(8, (os.cpu_count() or 1) - 1)),
    )
    args = parser.parse_args()

    result_dir = run_optimization(
        config_path=args.config,
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        strategy_filter={name.lower() for name in args.strategies}
        if args.strategies
        else None,
        symbol_filter={name.lower() for name in args.symbols}
        if args.symbols
        else None,
        max_parameters=args.max_parameters,
        train_fraction=args.train_fraction,
        min_train_trades=args.min_train_trades,
        min_holdout_trades=args.min_holdout_trades,
        commission_bps=args.commission_bps,
        slippage_bps=args.slippage_bps,
        workers=args.workers,
    )
    print(f"Optimization results: {result_dir}", flush=True)


if __name__ == "__main__":
    main()
