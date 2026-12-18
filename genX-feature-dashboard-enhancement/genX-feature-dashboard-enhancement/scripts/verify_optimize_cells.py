#!/usr/bin/env python
"""Verify strategy/symbol/regime/session cells and optionally optimize them."""

from __future__ import annotations

import argparse
import glob
import json
import logging
import math
import re
import sys
import time
from datetime import timezone
from pathlib import Path
    
import pandas as pd
from rich import box
from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

console = Console()
LOG_DIR = PROJECT_ROOT / "optimization" / "logs"
VALID_REGIMES = {
    "STRONG_TREND_UP",
    "STRONG_TREND_DOWN",
    "WEAK_TREND",
    "RANGING",
    "HIGH_VOLATILITY",
}
VALID_SESSIONS = {
    "ASIAN",
    "LONDON",
    "NY_OVERLAP",
    "NY_AFTERNOON",
    "DEAD_ZONE",
}


def configure_logging(debug: bool) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / f"cell_optimization_{time.strftime('%Y%m%d_%H%M%S')}.log"
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
            RichHandler(console=console, show_path=False, show_time=False,
                        markup=True, rich_tracebacks=True, level=level),
        ],
        force=True,
    )
    return log_path


def latest_coverage_file(directory: Path) -> Path | None:
    files = sorted(directory.glob("regime_matrix_session_*.parquet"))
    return files[-1] if files else None


def _ticket_key(value) -> str | None:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text


def _session_key(value) -> str | None:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    return text or None


def load_live_session_trades(live_results_dir: Path) -> pd.DataFrame:
    """Load closed trades from session JSON and paired open/close events."""
    records_by_ticket = {}
    fallback_records = {}
    if not live_results_dir.exists():
        return pd.DataFrame()

    session_dirs = sorted(
        path for path in live_results_dir.iterdir()
        if path.is_dir() and path.name.startswith(("session_", "forex_session_"))
    )
    for session_dir in session_dirs:
        trades_path = session_dir / "trades.json"
        if trades_path.exists():
            try:
                session_trades = json.loads(trades_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                session_trades = []
            if isinstance(session_trades, list):
                for trade in session_trades:
                    if not isinstance(trade, dict):
                        continue
                    if str(trade.get("status", "")).lower() != "closed":
                        continue
                    pnl = pd.to_numeric(trade.get("pnl"), errors="coerce")
                    if pd.isna(pnl):
                        continue
                    record = dict(trade)
                    record.setdefault("session_id", session_dir.name)
                    record.setdefault("source", "live_session")
                    record["pnl"] = float(pnl)
                    record["regime_new"] = record.get("regime_new") or record.get("regime")
                    key = _ticket_key(record.get("ticket"))
                    if key is not None:
                        records_by_ticket[(session_dir.name, key)] = record
                    else:
                        fallback = (
                            session_dir.name, record.get("strategy"), record.get("symbol"),
                            record.get("entry_time"), record.get("action"),
                        )
                        fallback_records[fallback] = record

        events_path = session_dir / "events.jsonl"
        if not events_path.exists():
            continue
        opens = {}
        closes = {}
        try:
            with events_path.open("r", encoding="utf-8") as events_file:
                for line in events_file:
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    data = event.get("data") or {}
                    ticket = _ticket_key(data.get("ticket"))
                    if ticket is None:
                        continue
                    if event.get("type") == "trade_open":
                        opens.setdefault(ticket, (event, data))
                    elif event.get("type") == "trade_close":
                        closes[ticket] = (event, data)
        except OSError:
            continue

        for ticket, (close_event, close_data) in closes.items():
            opened = opens.get(ticket)
            ticket_identity = (session_dir.name, ticket)
            existing = records_by_ticket.get(ticket_identity)
            open_event, open_data = opened if opened else ({}, {})
            record = {
                **open_data,
                **close_data,
                "ticket": close_data.get("ticket", open_data.get("ticket", ticket)),
                "entry_time": open_event.get("timestamp"),
                "exit_time": close_event.get("timestamp"),
                "status": "closed",
                "session_id": session_dir.name,
                "source": "live_session_events",
            }
            if existing:
                record = {**record, **existing}
                record["pnl"] = float(pd.to_numeric(close_data.get("pnl", existing.get("pnl")), errors="coerce"))
                record["regime_new"] = existing.get("regime_new") or record.get("regime")
                record["session"] = existing.get("session") or open_data.get("session")
            else:
                record["regime_new"] = record.get("regime_new") or record.get("regime")
                record["session"] = record.get("session") or open_data.get("session")
            if record.get("strategy") and record.get("symbol") and not pd.isna(record.get("pnl")):
                records_by_ticket[ticket_identity] = record

    records = list(records_by_ticket.values()) + list(fallback_records.values())
    return pd.DataFrame(records)


def merge_live_sessions(coverage: pd.DataFrame, live_results_dir: Path) -> tuple[pd.DataFrame, int, int]:
    live = load_live_session_trades(live_results_dir)
    if live.empty:
        return coverage, 0, 0

    required = {"strategy", "symbol", "regime_new", "session", "pnl"}
    if not required.issubset(live.columns):
        return coverage, len(live), 0

    live = live.copy()
    for column in ("strategy", "symbol", "regime_new", "session"):
        live[column] = live[column].fillna("").astype(str).str.strip()
    live["regime_new"] = live["regime_new"].str.upper()
    live["session"] = live["session"].str.upper()
    live["pnl"] = pd.to_numeric(live["pnl"], errors="coerce")
    live = live.dropna(subset=["pnl"])
    live = live[
        live["regime_new"].isin(VALID_REGIMES)
        & live["session"].isin(VALID_SESSIONS)
        & live["strategy"].ne("")
        & live["symbol"].ne("")
    ].copy()
    if live.empty:
        return coverage, len(load_live_session_trades(live_results_dir)), 0

    covered_ticket_sessions = set()
    covered_tickets_without_session = set()
    if "ticket" in coverage.columns:
        for _, row in coverage.iterrows():
            ticket = _ticket_key(row.get("ticket"))
            if ticket is None:
                continue
            session_id = _session_key(row.get("session_id"))
            if session_id is None:
                covered_tickets_without_session.add(ticket)
            else:
                covered_ticket_sessions.add((session_id, ticket))

    if "ticket" in live.columns:
        live["_ticket_key"] = live["ticket"].map(_ticket_key)
        live["_session_key"] = live.get(
            "session_id", pd.Series(index=live.index, dtype=object),
        ).map(_session_key)

        def is_covered(row):
            ticket = row["_ticket_key"]
            if ticket is None:
                return False
            session_id = row["_session_key"]
            if session_id is None:
                return (
                    ticket in covered_tickets_without_session
                    or any(key == ticket for _, key in covered_ticket_sessions)
                )
            return (
                (session_id, ticket) in covered_ticket_sessions
                or ticket in covered_tickets_without_session
            )

        new_live = live[~live.apply(is_covered, axis=1)].copy()
    else:
        new_live = live.copy()

    # Prefer valid live entry-time labels when either parquet classification is unusable.
    if "ticket" in coverage.columns and "ticket" in live.columns:
        live_by_ticket = {}
        for _, live_row in live.iterrows():
            key = _ticket_key(live_row.get("ticket"))
            if key is not None:
                live_by_ticket.setdefault(key, []).append(live_row)
        for index, row in coverage.iterrows():
            matches = live_by_ticket.get(_ticket_key(row.get("ticket")), [])
            session_id = _session_key(row.get("session_id"))
            if session_id is not None:
                live_row = next(
                    (candidate for candidate in matches
                     if _session_key(candidate.get("session_id")) == session_id),
                    None,
                )
            else:
                live_row = matches[0] if len(matches) == 1 else None
            if live_row is None:
                continue
            old_regime = str(row.get("regime_new", "")).upper()
            old_session = str(row.get("session", "")).upper()
            if old_regime not in VALID_REGIMES or old_session not in VALID_SESSIONS:
                coverage.at[index, "regime_new"] = live_row.get("regime_new")
                coverage.at[index, "session"] = live_row.get("session")

    if new_live.empty:
        return coverage, len(live), 0
    merged = pd.concat(
        [coverage, new_live.drop(
            columns=["_ticket_key", "_session_key"], errors="ignore",
        )],
        ignore_index=True,
        sort=False,
    )
    return merged, len(live), len(new_live)


def load_coverage(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".parquet":
        frame = pd.read_parquet(path)
    elif path.suffix.lower() == ".csv":
        frame = pd.read_csv(path)
    else:
        raise ValueError(f"Unsupported coverage file format: {path.suffix}")

    required = {"strategy", "symbol", "regime_new", "session"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"Coverage data is missing columns: {', '.join(sorted(missing))}")

    if "status" in frame.columns:
        frame = frame[frame["status"].astype(str).str.lower() == "closed"].copy()
    if "pnl" not in frame.columns:
        frame["pnl"] = 0.0
    frame["pnl"] = pd.to_numeric(frame["pnl"], errors="coerce")
    frame = frame.dropna(subset=["strategy", "symbol", "regime_new", "session", "pnl"])
    for column in ("strategy", "symbol", "regime_new", "session"):
        frame[column] = frame[column].astype(str).str.strip()
    frame["regime_new"] = frame["regime_new"].str.upper()
    frame["session"] = frame["session"].str.upper()
    return frame


def aggregate_cells(frame: pd.DataFrame) -> pd.DataFrame:
    valid = frame[
        frame["regime_new"].isin(VALID_REGIMES)
        & frame["session"].isin(VALID_SESSIONS)
    ]
    if valid.empty:
        return pd.DataFrame(columns=[
            "strategy", "symbol", "regime", "session", "trades",
            "win_rate", "total_pnl", "avg_pnl",
        ])

    return (
        valid.groupby(["strategy", "symbol", "regime_new", "session"], dropna=False)
        .agg(
            trades=("pnl", "count"),
            win_rate=("pnl", lambda values: float((values > 0).mean() * 100)),
            total_pnl=("pnl", "sum"),
            avg_pnl=("pnl", "mean"),
        )
        .reset_index()
        .rename(columns={"regime_new": "regime"})
        .sort_values(["trades", "total_pnl"], ascending=[False, False])
        .reset_index(drop=True)
    )


def matches_filters(frame: pd.DataFrame, args) -> pd.DataFrame:
    selected = frame
    for column, values in (
        ("strategy", args.strategy),
        ("symbol", args.symbol),
        ("regime", args.regime),
        ("session", args.session),
    ):
        if values:
            selected = selected[selected[column].isin(values)]
    return selected.copy()


def find_ohlc_file(data_dir: Path, symbol: str, timeframe: str) -> Path | None:
    symbol_options = [symbol]
    if symbol.endswith("_i"):
        symbol_options.append(symbol[:-2])
    else:
        symbol_options.append(f"{symbol}_i")

    timeframe_candidates = []
    for option in symbol_options:
        timeframe_candidates.extend(data_dir.glob(f"*{option}*{timeframe}*.csv"))
    exact_matches = sorted(set(path.resolve() for path in timeframe_candidates))
    if exact_matches:
        return exact_matches[0]

    fallback_candidates = []
    for option in symbol_options:
        fallback_candidates.extend(data_dir.glob(f"*{option}*.csv"))
    fallback_matches = sorted(set(path.resolve() for path in fallback_candidates))
    return fallback_matches[0] if fallback_matches else None


def load_ohlc(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path)
    frame.columns = [str(column).strip().lower() for column in frame.columns]
    date_column = next(
        (column for column in ("date", "time", "datetime", "timestamp")
         if column in frame.columns),
        None,
    )
    if date_column is None:
        raise ValueError("OHLC CSV must contain a date/time column")

    frame["Date"] = pd.to_datetime(frame[date_column], errors="coerce", utc=True)
    frame["Date"] = frame["Date"].dt.tz_convert("UTC").dt.tz_localize(None)
    aliases = {
        "o": "open", "h": "high", "l": "low", "c": "close",
        "vol": "volume", "tick_volume": "volume",
    }
    frame = frame.rename(columns={key: value for key, value in aliases.items()
                                  if key in frame.columns and value not in frame.columns})
    required = ("open", "high", "low", "close")
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError(f"OHLC CSV missing columns: {', '.join(missing)}")
    if "volume" not in frame.columns:
        frame["volume"] = 1.0
    for column in (*required, "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["Date", *required]).sort_values("Date")
    frame = frame.drop_duplicates(subset=["Date"], keep="last").reset_index(drop=True)
    frame["Open"] = frame["open"]
    frame["High"] = frame["high"]
    frame["Low"] = frame["low"]
    frame["Close"] = frame["close"]
    frame["Volume"] = frame["volume"]
    return frame


def normalized_timestamp(value) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert("UTC").tz_localize(None)
    return stamp


def build_bar_cell_lookup(frame: pd.DataFrame, console_progress=None) -> dict:
    from mining.market_regime_detector_live import LiveRegimeDetector

    detector = LiveRegimeDetector(lookback=100)
    lookup = {}
    dates = frame["Date"].tolist()
    if console_progress is not None:
        task = console_progress.add_task("Classifying OHLC bars", total=len(frame))
    else:
        task = None

    for index, value in enumerate(dates):
        timestamp = normalized_timestamp(value)
        if index >= detector.lookback - 1:
            window = frame.iloc[index - detector.lookback + 1:index + 1]
            utc_time = timestamp.to_pydatetime().replace(tzinfo=timezone.utc)
            regime, metrics = detector.detect(
                window[["Open", "High", "Low", "Close"]], dt_utc=utc_time,
            )
            cell = (regime.name, str(metrics.get("session", "UNKNOWN")).upper())
        else:
            cell = ("INSUFFICIENT", "UNKNOWN")
        lookup[timestamp] = cell
        if console_progress is not None:
            console_progress.advance(task)
    return lookup


def cell_slug(regime: str, session: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", f"{regime}_{session}").strip("_")


def _quantx_strategy_key(value) -> str:
    name = str(value or "").strip().casefold()
    for prefix in ("quantx:", "quantx "):
        if name.startswith(prefix):
            return name[len(prefix):].strip()
    return name


def _decision_matches_cell(decision, candidate: dict, cell_lookup: dict) -> bool:
    strategy = _quantx_strategy_key(decision.get("strategy"))
    candidate_strategy = _quantx_strategy_key(candidate.get("strategy"))
    timestamp = decision.get("timestamp")
    if not strategy or strategy != candidate_strategy or timestamp is None or pd.isna(timestamp):
        return False
    try:
        cell = cell_lookup.get(normalized_timestamp(timestamp))
    except (TypeError, ValueError, OverflowError):
        return False
    return cell == (candidate["regime"], candidate["session"])


def _matching_quantx_decisions(
    decisions: pd.DataFrame,
    candidate: dict,
    cell_lookup: dict,
) -> pd.DataFrame:
    return decisions.loc[
        decisions.apply(
            lambda decision: _decision_matches_cell(
                decision, candidate, cell_lookup,
            ),
            axis=1,
        )
    ].copy()


def render_cells(cells: pd.DataFrame, min_trades: int, limit: int,
                 strategy_map: dict, data_dir: Path, timeframe: str) -> list[dict]:
    table = Table(box=box.SIMPLE_HEAVY, header_style="bold cyan")
    for title in ("#", "Strategy", "Symbol", "Regime", "Session", "N", "Win%",
                  "Total PnL", "Route", "Availability", "Data"):
        table.add_column(title, justify="right" if title in {"#", "N", "Win%", "Total PnL"} else "left")

    candidates = []
    for _, row in cells.iterrows():
        strategy = str(row["strategy"])
        symbol = str(row["symbol"])
        ga_available = strategy in strategy_map
        is_quantx = strategy.startswith("quantX:") or strategy.startswith("quantx:")
        data_file = find_ohlc_file(data_dir, symbol, timeframe)
        sample_ok = int(row["trades"]) >= min_trades
        available = sample_ok and data_file is not None and (ga_available or is_quantx)
        status = "GA" if ga_available else ("ML" if is_quantx else "unsupported")
        data_status = "found" if data_file else "missing"
        if available:
            candidates.append({
                "strategy": strategy,
                "symbol": symbol,
                "regime": str(row["regime"]),
                "session": str(row["session"]),
                "trades": int(row["trades"]),
                "win_rate": float(row["win_rate"]),
                "total_pnl": float(row["total_pnl"]),
                "ohlc_file": data_file,
                "optimizer": "GA" if ga_available else "QuantX ML only",
            })

        verdict = "eligible" if available else "coverage only"
        if sample_ok and (ga_available or is_quantx) and not data_file:
            verdict = "missing OHLC"
        table.add_row(
            str(len(candidates)) if available else "-",
            strategy[:38], symbol[:20], str(row["regime"]), str(row["session"]),
            str(int(row["trades"])), f"{row['win_rate']:.1f}",
            f"{row['total_pnl']:+,.2f}", status, verdict, data_status,
        )
        if len(candidates) >= limit:
            break

    console.print(table)
    return candidates


def confirm_run(job_count: int, assume_yes: bool) -> bool:
    if job_count == 0:
        return False
    if assume_yes:
        console.print("[yellow]Explicit --yes supplied; starting selected jobs.[/yellow]")
        return True
    try:
        answer = console.input(
            f"\n[bold yellow]Run genetic optimization for {job_count} eligible cell(s)? [y/N]: [/bold yellow]"
        )
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in {"y", "yes"}


def run_quantx_inference(model_dir: Path, candidates: list[dict], loaded_data: dict,
                         cell_lookups: dict, logger: logging.Logger) -> int:
    quantx_root = Path(r"C:\Users\PC\GenomeX\quantX")
    if quantx_root.exists() and str(quantx_root) not in sys.path:
        sys.path.insert(0, str(quantx_root))
    metadata_path = model_dir / "metadata.json"
    models_path = model_dir / "fold_models.pkl"
    if not metadata_path.exists() or not models_path.exists():
        console.print(Panel(
            f"QuantX ML inference skipped: expected [bold]metadata.json[/bold] and "
            f"[bold]fold_models.pkl[/bold] in {model_dir}.",
            title="QuantX ML", border_style="yellow",
        ))
        return 0

    try:
        from quant_ml.inference.engine import MLInferenceEngine
        from quant_ml.training.trainer import MLTrainer

        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        strategy_names = metadata.get("strategies", [])
        if not strategy_names:
            raise ValueError("model metadata contains no strategy names")
        trainer = MLTrainer.load(str(model_dir))
        engine = MLInferenceEngine(
            trained_models=trainer.fold_models,
            strategy_names=strategy_names,
        )
    except Exception as error:
        logger.exception("QuantX ML model load failed")
        console.print(f"[red]QuantX ML model load failed: {error}[/red]")
        return 1

    from live_trading.edge_matrix_router import EdgeMatrixRouter

    edge_map_dir = PROJECT_ROOT / "rotation_matrices_v2"
    edge_router = EdgeMatrixRouter(
        rotation_path=str(edge_map_dir / "rotation_schedule.json"),
        matrix_dir=str(edge_map_dir),
        verbose=False,
    )
    if not edge_router.load():
        logger.error("Unable to load Edge Map schedule from %s", edge_map_dir)
        console.print(f"[red]Unable to load Edge Map schedule from {edge_map_dir}.[/red]")
        return 1

    table = Table(
        title="QuantX ML / Edge Map (advisory only)",
        box=box.SIMPLE_HEAVY,
    )
    for title in (
        "Symbol", "Cell", "Strategy", "Model", "Direction",
        "P(win)", "ML Size", "Edge Map",
    ):
        table.add_column(title)
    evaluated = 0
    symbols = sorted({candidate["symbol"] for candidate in candidates})
    for symbol in symbols:
        frame = loaded_data.get(symbol)
        if frame is None or frame.empty:
            continue
        symbol_candidates = [
            candidate for candidate in candidates if candidate["symbol"] == symbol
        ]
        lookup = cell_lookups.get(symbol, {})
        ml_frame = frame.set_index("Date")[["open", "high", "low", "close", "volume"]].copy()
        try:
            decisions = engine.generate_decisions(ml_frame)
            if decisions.empty:
                for candidate in symbol_candidates:
                    table.add_row(
                        symbol,
                        f"{candidate['regime']} / {candidate['session']}",
                        candidate["strategy"],
                        "no signal",
                        "-",
                        "-",
                        "-",
                        "-",
                    )
                    evaluated += 1
                continue

            required = {"strategy", "timestamp", "take_trade", "final_direction"}
            missing = required - set(decisions.columns)
            if missing:
                raise ValueError(
                    "QuantX inference results missing columns: "
                    f"{', '.join(sorted(missing))}"
                )

            for candidate in symbol_candidates:
                matched = _matching_quantx_decisions(decisions, candidate, lookup)
                takes = matched[matched["take_trade"].fillna(False).astype(bool)]
                if takes.empty:
                    table.add_row(
                        symbol,
                        f"{candidate['regime']} / {candidate['session']}",
                        candidate["strategy"],
                        "no matching signal" if matched.empty else "rejected",
                        "-",
                        "-",
                        "-",
                        "-",
                    )
                    evaluated += 1
                    continue

                for _, decision in takes.iterrows():
                    timestamp = normalized_timestamp(decision["timestamp"])
                    edge = edge_router.decide(
                        strategy=candidate["strategy"],
                        symbol=symbol,
                        regime=candidate["regime"],
                        session=candidate["session"],
                        timestamp=timestamp.to_pydatetime(),
                    )
                    edge_status = (
                        f"ALLOW {edge.matrix_name} ({edge.multiplier:.2f}x)"
                        if edge.allowed
                        else f"BLOCK {edge.reason}"
                    )
                    table.add_row(
                        symbol,
                        f"{candidate['regime']} / {candidate['session']}",
                        candidate["strategy"],
                        "take",
                        str(int(decision["final_direction"])),
                        f"{float(decision.get('p_win', float('nan'))):.3f}",
                        f"{float(decision.get('size_multiplier', 1.0)):.2f}x",
                        edge_status,
                    )
                    evaluated += 1
        except Exception as error:
            logger.exception("QuantX ML inference failed for %s", symbol)
            console.print(f"[red]ML inference failed for {symbol}: {error}[/red]")

    console.print(table)
    console.print(
        "[dim]Cell-scoped inference and Edge Map decisions are advisory only; "
        "this tool does not send broker orders.[/dim]"
    )
    return 0 if evaluated else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify strategy/symbol/regime/session cells, then optionally run cell-scoped GA."
    )
    parser.add_argument("--coverage-file", type=Path, default=None,
                        help="Regime/session trade parquet or CSV; defaults to newest mining_results file.")
    parser.add_argument("--data-dir", type=Path, default=PROJECT_ROOT / "data")
    parser.add_argument("--timeframe", default="M5")
    parser.add_argument("--data-utc-offset-hours", type=float, default=0.0,
                        help="Hours to subtract from CSV timestamps to convert broker time to UTC.")
    parser.add_argument("--strategy", action="append", default=[])
    parser.add_argument("--symbol", action="append", default=[])
    parser.add_argument("--regime", action="append", default=[])
    parser.add_argument("--session", action="append", default=[])
    parser.add_argument("--min-trades", type=int, default=15,
                        help="Historical closed-trade minimum for listing a cell as eligible.")
    parser.add_argument("--min-ga-trades", type=int, default=5,
                        help="Minimum matching backtest trades per GA candidate evaluation.")
    parser.add_argument("--limit", type=int, default=100,
                        help="Maximum available cells shown/considered.")
    parser.add_argument("--generations", type=int, default=5)
    parser.add_argument("--population", type=int, default=10)
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "optimized_strategies")
    parser.add_argument("--quantx-model-dir", "--quant-model", dest="quantx_model_dir",
                        type=Path, default=None,
                        help="Saved quant_ml model directory for cell-aware inference.")
    parser.add_argument("--yes", action="store_true",
                        help="Confirm optimization without prompting.")
    parser.add_argument("--list-only", action="store_true",
                        help="Print cell availability and exit without optimization.")
    parser.add_argument("--overwrite", action="store_true",
                        help="Replace existing cell-specific GA outputs.")
    parser.add_argument("--debug", action="store_true")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.min_trades < 1 or args.min_ga_trades < 1:
        console.print("[red]Trade thresholds must be positive.[/red]")
        return 2
    if args.generations < 1 or args.population < 3 or args.limit < 1:
        console.print("[red]Generations/limit must be positive and population must be >= 3.[/red]")
        return 2

    log_path = configure_logging(args.debug)
    logger = logging.getLogger("cell_optimization")
    console.print(Panel.fit(
        "[bold cyan]Strategy × Symbol × Regime × Session verification[/bold cyan]\n"
        "Historical cell coverage → confirmed, cell-scoped genetic optimization → "
        "optional QuantX ML inference.",
        border_style="cyan",
    ))
    console.print(f"[dim]Debug log: {log_path}[/dim]")

    coverage_path = args.coverage_file or latest_coverage_file(PROJECT_ROOT / "mining_results")
    if coverage_path is not None and coverage_path.exists():
        try:
            coverage = load_coverage(coverage_path)
        except Exception as error:
            logger.exception("Unable to load cell coverage")
            console.print(f"[red]Could not load coverage: {error}[/red]")
            return 1
    else:
        coverage = pd.DataFrame(columns=[
            "strategy", "symbol", "regime_new", "session", "pnl", "ticket",
        ])
        console.print("[yellow]No regime parquet found; using live-session entry regime/session metadata only.[/yellow]")

    coverage, live_session_rows, added_live_rows = merge_live_sessions(
        coverage, PROJECT_ROOT / "live_results",
    )
    logger.info(
        "Loaded live-session cells: eligible_rows=%d added_rows=%d",
        live_session_rows, added_live_rows,
    )
    console.print(
        f"[cyan]Live sessions:[/cyan] {live_session_rows:,} classified closed trades, "
        f"{added_live_rows:,} added after ticket deduplication"
    )
    if coverage.empty:
        console.print("[red]No classified closed trades found in coverage or live sessions.[/red]")
        return 1

    cells = matches_filters(aggregate_cells(coverage), args)
    if cells.empty:
        console.print("[yellow]No classified cells match the requested filters.[/yellow]")
        return 0

    from optimization.strategy_optimizer import STRATEGY_MAP

    console.print(Panel(
        f"Coverage source: [cyan]{coverage_path or 'live session folders'}[/cyan]\n"
        f"Closed trade rows: [bold]{len(coverage):,}[/bold] | Classified 4D cells: "
        f"[bold]{len(cells):,}[/bold] | Historical cell threshold: [bold]{args.min_trades}[/bold]\n"
        f"GA: [bold]{args.generations}[/bold] generations × [bold]{args.population}[/bold] candidates",
        title="Verification inputs", border_style="blue",
    ))
    candidates = render_cells(
        cells, args.min_trades, args.limit, STRATEGY_MAP,
        args.data_dir, args.timeframe,
    )
    if args.list_only:
        console.print("[dim]List-only mode: no optimizer or inference was started.[/dim]")
        return 0

    ga_candidates = [candidate for candidate in candidates if candidate["optimizer"] == "GA"]
    ml_cells = [candidate for candidate in candidates if candidate["optimizer"] == "QuantX ML only"]
    console.print(
        f"\n[bold]Selectable:[/bold] {len(ga_candidates)} GA cell(s), "
        f"{len(ml_cells)} QuantX-ML cell(s) (inference only)."
    )
    if args.quantx_model_dir is None:
        console.print("[dim]QuantX ML is available as optional inference; supply --quant-model (or --quantx-model-dir) with saved models.[/dim]")
    if ga_candidates and not confirm_run(len(ga_candidates), args.yes):
        console.print("[yellow]No optimization started.[/yellow]")
        return 0
    if not ga_candidates and not args.quantx_model_dir:
        message = (
            "QuantX cells are eligible, but inference needs --quant-model."
            if ml_cells
            else "No executable GA or ML jobs match these cells."
        )
        console.print(f"[yellow]{message}[/yellow]")
        return 0
    if not ga_candidates and not ml_cells:
        console.print("[yellow]No QuantX ML cells match the selected filters.[/yellow]")
        return 0
    if not ga_candidates and ml_cells and args.quantx_model_dir:
        console.print("[cyan]No native GA cells selected; continuing with ML inference only.[/cyan]")

    from optimization.strategy_optimizer import get_dna_context, optimize_strategy

    loaded_data = {}
    start = time.monotonic()
    results = []
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with Progress(
        SpinnerColumn(), TextColumn("[progress.description]{task.description}"),
        BarColumn(), TaskProgressColumn(), MofNCompleteColumn(),
        TimeElapsedColumn(), TimeRemainingColumn(), console=console,
    ) as progress:
        job_task = progress.add_task("Cell optimization", total=len(ga_candidates))
        for index, candidate in enumerate(ga_candidates, 1):
            strategy = candidate["strategy"]
            symbol = candidate["symbol"]
            regime = candidate["regime"]
            session = candidate["session"]
            suffix = cell_slug(regime, session)
            final_path = args.output_dir / f"{strategy}_{symbol}_{suffix}_final.json"
            label = f"{index}/{len(ga_candidates)} {strategy} × {symbol} × {regime} × {session}"
            progress.update(job_task, description=label)
            logger.info("Starting cell %s", label)
            if final_path.exists() and not args.overwrite:
                logger.info("Skipping existing output %s", final_path)
                results.append({"cell": label, "status": "exists", "output": str(final_path)})
                progress.advance(job_task)
                continue

            try:
                if symbol not in loaded_data:
                    data_path = candidate["ohlc_file"]
                    frame = load_ohlc(data_path)
                    if args.data_utc_offset_hours:
                        frame["Date"] -= pd.to_timedelta(args.data_utc_offset_hours, unit="h")
                    if len(frame) < 200:
                        raise ValueError(f"Only {len(frame)} OHLC bars; at least 200 required")
                    loaded_data[symbol] = frame
                frame = loaded_data[symbol]
                if f"{symbol}__cell_lookup" not in loaded_data:
                    with Progress(
                        SpinnerColumn(),
                        TextColumn("[progress.description]{task.description}"),
                        BarColumn(),
                        TaskProgressColumn(),
                        MofNCompleteColumn(),
                        TimeElapsedColumn(),
                        console=console,
                    ) as bar_progress:
                        lookup = build_bar_cell_lookup(frame, bar_progress)
                    loaded_data[f"{symbol}__cell_lookup"] = lookup
                    logger.debug("Classified %d bars for %s", len(lookup), symbol)
                lookup = loaded_data[f"{symbol}__cell_lookup"]
                selected_cell = (regime, session)
                if not any(cell == selected_cell for cell in lookup.values()):
                    raise ValueError("OHLC history contains no bars for this regime/session")

                result = optimize_strategy(
                    strategy, symbol, frame, get_dna_context(symbol, args.timeframe),
                    output_dir=str(args.output_dir),
                    generations=args.generations,
                    pop_size=args.population,
                    cell_key=selected_cell,
                    cell_lookup=lookup,
                    min_cell_trades=args.min_ga_trades,
                    output_suffix=suffix,
                )
                status = "success" if result else "failed"
                results.append({
                    "cell": label,
                    "status": status,
                    "best_fitness": result.get("best_fitness") if result else None,
                    "best_params": result.get("best_params") if result else None,
                    "output": str(final_path),
                })
                logger.info("Finished cell %s status=%s", label, status)
            except Exception as error:
                logger.exception("Cell optimization failed: %s", label)
                console.print(f"[red]Cell failed: {label}: {error}[/red]")
                results.append({"cell": label, "status": "error", "error": str(error)})
            progress.advance(job_task)

    elapsed = time.monotonic() - start
    summary_path = args.output_dir / f"cell_optimization_summary_{time.strftime('%Y%m%d_%H%M%S')}.json"
    summary_path.write_text(json.dumps({
        "coverage_file": str(coverage_path),
        "timeframe": args.timeframe,
        "generations": args.generations,
        "population": args.population,
        "elapsed_seconds": elapsed,
        "results": results,
    }, indent=2, default=str), encoding="utf-8")

    summary_table = Table(title="Cell Optimization Results", box=box.SIMPLE_HEAVY)
    for title in ("Cell", "Status", "Fitness", "Output"):
        summary_table.add_column(title)
    for result in results:
        summary_table.add_row(
            result["cell"], result["status"],
            f"{result['best_fitness']:.4f}" if result.get("best_fitness") is not None else "-",
            result.get("output", "-")[-58:],
        )
    console.print(summary_table)
    console.print(f"Elapsed: {elapsed:.1f}s | Summary: {summary_path}")

    if args.quantx_model_dir and ml_cells:
        cell_lookups = {}
        for candidate in ml_cells:
            symbol = candidate["symbol"]
            try:
                if symbol not in loaded_data:
                    loaded_data[symbol] = load_ohlc(candidate["ohlc_file"])
                    if args.data_utc_offset_hours:
                        loaded_data[symbol]["Date"] -= pd.to_timedelta(
                            args.data_utc_offset_hours, unit="h",
                        )
                frame = loaded_data[symbol]
                if len(frame) < 200:
                    raise ValueError(f"Only {len(frame)} OHLC bars; at least 200 required")
                if f"{symbol}__cell_lookup" not in loaded_data:
                    with Progress(
                        SpinnerColumn(),
                        TextColumn("[progress.description]{task.description}"),
                        BarColumn(),
                        TaskProgressColumn(),
                        MofNCompleteColumn(),
                        TimeElapsedColumn(),
                        console=console,
                    ) as bar_progress:
                        loaded_data[f"{symbol}__cell_lookup"] = build_bar_cell_lookup(
                            frame, bar_progress,
                        )
                cell_lookups[symbol] = loaded_data[f"{symbol}__cell_lookup"]
            except Exception as error:
                logger.exception("Unable to prepare inference bars for %s", symbol)
                console.print(f"[red]Could not prepare ML bars for {symbol}: {error}[/red]")
        inference_status = run_quantx_inference(
            args.quantx_model_dir, ml_cells, loaded_data, cell_lookups, logger,
        )
        if inference_status:
            return inference_status
    elif args.quantx_model_dir:
        console.print("[yellow]No QuantX ML cells passed the selected cell filters.[/yellow]")
    else:
        console.print(Panel(
            "QuantX ML inference uses [bold]quant_ml.inference.engine.MLInferenceEngine[/bold]. "
            "No model training or broker orders were started; provide a saved model directory "
            "to print advisory decisions.",
            title="QuantX ML trading hook", border_style="magenta",
        ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())