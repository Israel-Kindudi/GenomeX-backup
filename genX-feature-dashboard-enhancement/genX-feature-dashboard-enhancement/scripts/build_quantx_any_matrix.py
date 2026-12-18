#!/usr/bin/env python
"""Build a pooled quantX ANY-regime edge matrix from closed trade outcomes."""

import argparse
import json
import math
import os
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Iterable

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRADE_LOG = PROJECT_ROOT / "research_data" / "trades.jsonl"
DEFAULT_PARQUET_DIR = PROJECT_ROOT / "research_data" / "_trades_parquet"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "optimized_strategies"
DEFAULT_SCHEDULE = DEFAULT_OUTPUT_DIR / "matrix_rotation.json"
MATRIX_NAME = "quantX__any__ANY"
PROB_FILENAME = f"{MATRIX_NAME}__prob.json"
ALLOW_FILENAME = f"{MATRIX_NAME}__allow.json"


def _is_quantx_strategy(value: object) -> bool:
    name = str(value or "").strip().lower()
    return name.startswith("quantx:") or name.startswith("quantx ")


def _normalize_trade(record: dict) -> dict | None:
    if str(record.get("status", "")).strip().lower() != "closed":
        return None
    if not _is_quantx_strategy(record.get("strategy")):
        return None
    try:
        pnl = float(record["pnl"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(pnl):
        return None

    strategy = str(record.get("strategy", "")).strip()
    symbol = str(record.get("symbol", "")).strip()
    session = str(record.get("session", "")).strip()
    regime = str(record.get("regime_new") or record.get("regime") or "").strip()
    if not strategy or not symbol or not session or not regime:
        return None

    ticket = record.get("ticket")
    fingerprint = record.get("fingerprint")
    identity = (
        ("ticket", str(ticket), symbol)
        if ticket is not None
        else ("fingerprint", str(fingerprint))
        if fingerprint
        else (
            "trade",
            strategy,
            symbol,
            str(record.get("entry_time", "")),
            str(record.get("exit_time", "")),
            format(pnl, ".12g"),
        )
    )
    return {
        "identity": identity,
        "strategy": strategy,
        "symbol": symbol,
        "session": session,
        "pnl": pnl,
    }


def _iter_jsonl(path: Path) -> Iterable[dict]:
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as trade_file:
        for line in trade_file:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def _iter_parquet(parquet_dir: Path) -> Iterable[dict]:
    if not parquet_dir.exists():
        return
    for path in sorted(parquet_dir.glob("trades_*.parquet")):
        try:
            frame = pd.read_parquet(path)
        except (OSError, ValueError, ImportError) as error:
            print(f"Warning: could not read {path}: {error}", file=sys.stderr)
            continue
        for record in frame.to_dict(orient="records"):
            yield record


def collect_trades(trade_log: Path, parquet_dir: Path) -> list[dict]:
    records_by_identity = {}
    for raw_record in _iter_parquet(parquet_dir):
        record = _normalize_trade(raw_record)
        if record:
            records_by_identity[record["identity"]] = record
    for raw_record in _iter_jsonl(trade_log):
        record = _normalize_trade(raw_record)
        if record:
            records_by_identity[record["identity"]] = record
    return list(records_by_identity.values())


def build_cells(
    trades: list[dict],
    min_samples: int,
    min_win_rate: float,
    min_expected_pnl: float,
    multiplier: float,
) -> tuple[dict, list[dict]]:
    grouped = defaultdict(list)
    for trade in trades:
        key = (trade["strategy"], trade["symbol"], trade["session"])
        grouped[key].append(float(trade["pnl"]))

    cells = {}
    qualified = []
    for (strategy, symbol, session), pnls in sorted(grouped.items()):
        sample_count = len(pnls)
        expected_pnl = sum(pnls) / sample_count
        win_rate = sum(pnl > 0 for pnl in pnls) / sample_count
        if (
            sample_count < min_samples
            or win_rate < min_win_rate
            or expected_pnl <= min_expected_pnl
        ):
            continue

        key = f"{strategy}||{symbol}||ANY||{session}"
        stats = {
            "win_rate": round(win_rate, 6),
            "n_historical": sample_count,
            "expected_pnl": round(expected_pnl, 8),
            "multiplier": multiplier,
        }
        cells[key] = stats
        qualified.append({
            "strategy": strategy,
            "symbol": symbol,
            "regime": "ANY",
            "session": session,
            **stats,
        })
    return cells, qualified


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(payload, temporary_file, indent=2)
            temporary_file.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def install_matrix(
    schedule_path: Path,
    output_dir: Path,
    prob_payload: dict,
    allow_payload: dict,
    qualified_cells: list[dict],
) -> None:
    if not schedule_path.exists():
        raise FileNotFoundError(f"Rotation schedule not found: {schedule_path}")
    with schedule_path.open("r", encoding="utf-8") as schedule_file:
        schedule = json.load(schedule_file)
    if not isinstance(schedule, dict):
        raise ValueError("Rotation schedule root must be a JSON object")

    routing = schedule.get("routing")
    matrices = schedule.get("matrices")
    if not isinstance(routing, dict) or not isinstance(matrices, dict):
        raise ValueError("Rotation schedule routing and matrices must be JSON objects")
    quantx_routing = routing.get("quantX")
    if not isinstance(quantx_routing, dict):
        raise ValueError("Rotation schedule routing.quantX must be a JSON object")

    _atomic_write_json(output_dir / PROB_FILENAME, prob_payload)
    _atomic_write_json(output_dir / ALLOW_FILENAME, allow_payload)

    quantx_routing["ANY"] = [MATRIX_NAME]
    matrices[MATRIX_NAME] = {
        "role": "any",
        "prob_file": PROB_FILENAME,
        "allow_file": ALLOW_FILENAME,
        "cells": len(qualified_cells),
        "trades": sum(cell["n_historical"] for cell in qualified_cells),
        "expected_pnl": round(
            sum(
                cell["expected_pnl"] * cell["n_historical"]
                for cell in qualified_cells
            ),
            2,
        ),
    }
    schedule["generated_at"] = datetime.now().isoformat(timespec="seconds")
    version = str(schedule.get("version", "rotation"))
    if version.endswith(".any"):
        version = version[:-4]
    schedule["version"] = f"{version}.any"
    _atomic_write_json(schedule_path, schedule)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-log", type=Path, default=DEFAULT_TRADE_LOG)
    parser.add_argument("--parquet-dir", type=Path, default=DEFAULT_PARQUET_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--schedule", type=Path, default=DEFAULT_SCHEDULE)
    parser.add_argument("--min-samples", type=int, default=20)
    parser.add_argument("--min-win-rate", type=float, default=0.65)
    parser.add_argument("--min-expected-pnl", type=float, default=0.0)
    parser.add_argument("--multiplier", type=float, default=0.25)
    parser.add_argument(
        "--install",
        action="store_true",
        help="Install qualified matrix files and register the ANY fallback",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.min_samples < 1:
        print("--min-samples must be >= 1", file=sys.stderr)
        return 2
    if not 0 <= args.min_win_rate <= 1:
        print("--min-win-rate must be between 0 and 1", file=sys.stderr)
        return 2
    if not math.isfinite(args.min_expected_pnl):
        print("--min-expected-pnl must be finite", file=sys.stderr)
        return 2
    if (
        not math.isfinite(args.multiplier)
        or not 0.1 <= args.multiplier <= 0.5
    ):
        print("--multiplier must be between 0.1 and 0.5", file=sys.stderr)
        return 2

    trades = collect_trades(args.trade_log, args.parquet_dir)
    cells, qualified = build_cells(
        trades,
        min_samples=args.min_samples,
        min_win_rate=args.min_win_rate,
        min_expected_pnl=args.min_expected_pnl,
        multiplier=args.multiplier,
    )
    print(
        f"Closed quantX trades: {len(trades)}; "
        f"qualified pooled strategy/symbol/session cells: {len(qualified)}"
    )
    if not qualified:
        print(
            "No matrix written or installed: no cell met the configured support "
            "and edge thresholds."
        )
        return 1

    prob_payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "matrix_id": MATRIX_NAME,
        "engine": "quantX",
        "regime": "ANY",
        "min_samples": args.min_samples,
        "min_win_rate": args.min_win_rate,
        "min_expected_pnl": args.min_expected_pnl,
        "lookup_order": ["L4_strategy_symbol_regime_session"],
        "cells": cells,
    }
    allow_payload = {
        "generated_at": prob_payload["generated_at"],
        "matrix_id": MATRIX_NAME,
        "default_action": "block",
        "allow": [
            {
                "strategy": cell["strategy"],
                "symbol": cell["symbol"],
                "regime": "ANY",
                "session": cell["session"],
            }
            for cell in qualified
        ],
    }

    if args.install:
        try:
            install_matrix(
                args.schedule,
                args.output_dir,
                prob_payload,
                allow_payload,
                qualified,
            )
        except (OSError, json.JSONDecodeError, ValueError) as error:
            print(f"Could not install pooled matrix: {error}", file=sys.stderr)
            return 2
        print(
            f"Installed {MATRIX_NAME} and registered it in {args.schedule}"
        )
    else:
        _atomic_write_json(args.output_dir / PROB_FILENAME, prob_payload)
        _atomic_write_json(args.output_dir / ALLOW_FILENAME, allow_payload)
        print(
            f"Wrote pooled matrix files under {args.output_dir}; "
            "use --install to register the fallback."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
