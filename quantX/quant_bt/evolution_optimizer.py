"""Chronological GA/DE strategy tuning with hierarchical context fallbacks."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from quant_bt.engine.vectorized import VectorizedBacktester
from quant_bt.strategy_optimizer import (
    DEFAULT_CONFIG,
    DEFAULT_DATA_DIR,
    _load_ohlc,
    _numeric_parameter_defaults,
    _strategy_config_names,
    _static_skip_reason,
)
from quant_strategies.core.base import StrategyConfig
from quant_strategies.core.regime import RegimeDetector
from quant_strategies.core.session import classify_session
from quant_strategies.strategies import STRATEGY_REGISTRY, get_strategy


@dataclass(frozen=True)
class Gene:
    name: str
    index: int | None
    lower: float
    upper: float
    integer: bool
    default: float


@dataclass
class SearchResult:
    algorithm: str
    params: dict[str, Any]
    fitness: float
    evaluations: int


@dataclass
class ContextResult:
    regime: str
    session: str
    source_regime: str
    source_session: str
    params: dict[str, Any]
    algorithm: str
    fitness: float
    train: dict[str, float]
    validation: dict[str, float]
    holdout: dict[str, float]


@dataclass(frozen=True)
class ParameterResolution:
    params: dict[str, Any]
    matched_regime: str
    matched_session: str
    source_regime: str
    source_session: str


class ParameterMapResolver:
    """Resolve a generated parameter map from exact to global context."""

    def __init__(self, path: Path):
        with Path(path).open("r", encoding="utf-8") as file:
            document = json.load(file)
        if document.get("metadata", {}).get("schema_version") != 1:
            raise ValueError("unsupported parameter map schema version")
        entries = document.get("entries")
        if not isinstance(entries, list):
            raise ValueError("parameter map must contain an entries list")
        self._entries: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("params"), dict):
                raise ValueError("parameter map entries must contain parameter objects")
            key = (
                str(entry.get("strategy", "")).strip().lower(),
                str(entry.get("symbol", "")).strip().lower(),
                str(entry.get("timeframe", "")).strip().upper(),
                str(entry.get("regime", "")).strip().lower(),
                str(entry.get("session", "")).strip().lower(),
            )
            if not all(key[:3]) or not key[3] or not key[4]:
                raise ValueError("parameter map entries have incomplete context keys")
            if key in self._entries:
                previous = self._entries[key]
                if previous.get("params") != entry["params"]:
                    raise ValueError(f"conflicting parameter map entries for {key}")
            else:
                self._entries[key] = entry

    def resolve(
        self,
        strategy: str,
        symbol: str,
        timeframe: str,
        regime: str,
        session: str,
    ) -> ParameterResolution | None:
        prefix = (
            strategy.strip().lower(),
            symbol.strip().lower(),
            timeframe.strip().upper(),
        )
        context = (regime.strip().lower(), session.strip().lower())
        for matched_regime, matched_session in (
            context,
            (context[0], "*"),
            ("*", context[1]),
            ("*", "*"),
        ):
            entry = self._entries.get(
                (*prefix, matched_regime, matched_session)
            )
            if entry is not None:
                return ParameterResolution(
                    params=dict(entry["params"]),
                    matched_regime=matched_regime,
                    matched_session=matched_session,
                    source_regime=str(
                        entry.get("source_regime", matched_regime)
                    ),
                    source_session=str(
                        entry.get("source_session", matched_session)
                    ),
                )
        return None


def _gene_bounds(default: float, integer: bool) -> tuple[float, float]:
    if integer:
        lower = max(1, math.floor(default * 0.5))
        upper = max(lower + 1, math.ceil(default * 1.5))
    else:
        width = max(abs(default) * 0.5, 0.1)
        lower, upper = default - width, default + width
    return float(lower), float(upper)


def _build_genes(strategy_class: type, max_genes: int = 12) -> list[Gene]:
    genes: list[Gene] = []
    for name, default in _numeric_parameter_defaults(strategy_class):
        values = list(default) if isinstance(default, (list, tuple)) else [default]
        for index, value in enumerate(values):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            lower, upper = _gene_bounds(value, isinstance(value, int))
            genes.append(
                Gene(
                    name=name,
                    index=index if isinstance(default, (list, tuple)) else None,
                    lower=lower,
                    upper=upper,
                    integer=isinstance(value, int),
                    default=float(value),
                )
            )
            if len(genes) >= max_genes:
                return genes
    return genes


def _encode_defaults(genes: list[Gene]) -> np.ndarray:
    return np.asarray([gene.default for gene in genes], dtype=float)


def _decode_genome(
    genome: np.ndarray,
    genes: list[Gene],
    defaults: list[tuple[str, Any]],
) -> dict[str, Any]:
    params: dict[str, Any] = {}
    default_map = dict(defaults)
    for gene, raw_value in zip(genes, genome):
        value: int | float
        clipped = float(np.clip(raw_value, gene.lower, gene.upper))
        value = int(round(clipped)) if gene.integer else round(clipped, 8)
        if gene.index is None:
            params[gene.name] = value
        else:
            values = params.setdefault(
                gene.name, list(default_map[gene.name])
            )
            values[gene.index] = value

    for name in ("ema_periods", "periods"):
        values = params.get(name)
        if isinstance(values, list) and all(isinstance(v, int) for v in values):
            for index in range(1, len(values)):
                values[index] = max(values[index], values[index - 1] + 1)
    return params


def _initial_population(
    genes: list[Gene], population_size: int, rng: np.random.Generator
) -> np.ndarray:
    defaults = _encode_defaults(genes)
    population = np.asarray(
        [
            [
                rng.uniform(gene.lower, gene.upper)
                for gene in genes
            ]
            for _ in range(population_size)
        ],
        dtype=float,
    )
    population[0] = defaults
    return population


def _genetic_generation(
    population: np.ndarray,
    scores: np.ndarray,
    genes: list[Gene],
    rng: np.random.Generator,
) -> np.ndarray:
    next_population = [population[int(np.argmax(scores))].copy()]
    gene_spans = np.asarray([gene.upper - gene.lower for gene in genes])

    def tournament() -> np.ndarray:
        choices = rng.integers(0, len(population), size=3)
        winner = choices[int(np.argmax(scores[choices]))]
        return population[winner]

    while len(next_population) < len(population):
        left, right = tournament(), tournament()
        mask = rng.random(len(genes)) < 0.5
        child = np.where(mask, left, right)
        if rng.random() < 0.8:
            alpha = rng.random(len(genes))
            child = alpha * left + (1 - alpha) * right
        mutation_mask = rng.random(len(genes)) < (1.0 / len(genes))
        child[mutation_mask] += rng.normal(
            0.0, gene_spans[mutation_mask] * 0.15
        )
        for index, gene in enumerate(genes):
            child[index] = np.clip(child[index], gene.lower, gene.upper)
        next_population.append(child)
    return np.asarray(next_population)


def _differential_evolution_generation(
    population: np.ndarray,
    scores: np.ndarray,
    genes: list[Gene],
    rng: np.random.Generator,
    differential_weight: float = 0.7,
    crossover_rate: float = 0.8,
) -> np.ndarray:
    if len(population) < 4:
        raise ValueError("Differential Evolution requires population_size >= 4")
    next_population = population.copy()
    dimensions = population.shape[1]
    for target_index, target in enumerate(population):
        pool = np.delete(np.arange(len(population)), target_index)
        a, b, c = rng.choice(pool, size=3, replace=False)
        mutant = population[a] + differential_weight * (
            population[b] - population[c]
        )
        crossover = rng.random(dimensions) < crossover_rate
        crossover[rng.integers(0, dimensions)] = True
        trial = np.where(crossover, mutant, target)
        for index, gene in enumerate(genes):
            trial[index] = np.clip(trial[index], gene.lower, gene.upper)
        next_population[target_index] = trial
    return next_population


def evolve(
    objective: Callable[[dict[str, Any]], float],
    strategy_class: type,
    algorithm: str,
    *,
    population_size: int = 12,
    generations: int = 8,
    seed: int = 42,
    max_genes: int = 12,
) -> SearchResult:
    algorithm = algorithm.lower()
    if algorithm not in {"ga", "de"}:
        raise ValueError("algorithm must be 'ga' or 'de'")
    minimum_population = 4 if algorithm == "de" else 2
    if population_size < minimum_population:
        raise ValueError(
            f"{algorithm.upper()} requires population_size >= {minimum_population}"
        )
    if generations < 1:
        raise ValueError("generations must be positive")

    defaults = _numeric_parameter_defaults(strategy_class)
    genes = _build_genes(strategy_class, max_genes=max_genes)
    if not genes:
        params = {}
        return SearchResult(algorithm, params, float(objective(params)), 1)

    rng = np.random.default_rng(seed)
    population = _initial_population(genes, population_size, rng)
    cache: dict[str, float] = {}

    def score(genome: np.ndarray) -> float:
        params = _decode_genome(genome, genes, defaults)
        key = json.dumps(params, sort_keys=True, separators=(",", ":"))
        if key not in cache:
            value = float(objective(params))
            cache[key] = value if math.isfinite(value) else -1e12
        return cache[key]

    scores = np.asarray([score(candidate) for candidate in population])
    for _ in range(generations):
        if algorithm == "ga":
            proposals = _genetic_generation(population, scores, genes, rng)
            population = proposals
            scores = np.asarray([score(candidate) for candidate in population])
        else:
            proposals = _differential_evolution_generation(
                population, scores, genes, rng
            )
            proposal_scores = np.asarray(
                [score(candidate) for candidate in proposals]
            )
            improved = proposal_scores > scores
            population[improved] = proposals[improved]
            scores[improved] = proposal_scores[improved]

    best_index = int(np.argmax(scores))
    best_params = _decode_genome(population[best_index], genes, defaults)
    return SearchResult(
        algorithm=algorithm,
        params=best_params,
        fitness=float(scores[best_index]),
        evaluations=len(cache),
    )


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    positions = np.flatnonzero(mask)
    if not len(positions):
        return []
    boundaries = np.flatnonzero(np.diff(positions) > 1)
    starts = np.r_[positions[0], positions[boundaries + 1]]
    ends = np.r_[positions[boundaries], positions[-1]] + 1
    return list(zip(starts.tolist(), ends.tolist()))


def _score_context(
    frame: pd.DataFrame,
    signals: pd.Series,
    mask: np.ndarray,
    timeframe: str,
    commission_bps: float,
    slippage_bps: float,
) -> dict[str, float]:
    returns: list[float] = []
    trades: list[pd.DataFrame] = []
    backtester = VectorizedBacktester(
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        timeframe=timeframe,
    )
    for start, end in _runs(mask):
        result = backtester.run(
            frame.iloc[start:end],
            signals.iloc[start:end],
        )
        returns.extend(result.returns.fillna(0).tolist())
        if not result.trades.empty:
            trades.append(result.trades)

    trade_frame = pd.concat(trades, ignore_index=True) if trades else pd.DataFrame()
    if "pnl_net" in trade_frame:
        pnl = pd.to_numeric(trade_frame["pnl_net"], errors="coerce").dropna()
        gains = float(pnl[pnl > 0].sum())
        losses = float(-pnl[pnl <= 0].sum())
        profit_factor = gains / losses if losses > 0 else (math.inf if gains > 0 else 0.0)
    else:
        profit_factor = 0.0

    if returns:
        equity = np.cumprod(1.0 + np.asarray(returns, dtype=float))
        peaks = np.maximum.accumulate(equity)
        drawdown = float(np.min((equity - peaks) / np.maximum(peaks, 1e-12)) * 100)
        total_return = float((equity[-1] - 1.0) * 100)
    else:
        drawdown = total_return = 0.0
    return {
        "trades": int(len(trade_frame)),
        "profit_factor": float(profit_factor),
        "max_drawdown_pct": drawdown,
        "total_return_pct": total_return,
    }


def robust_profit_factor_fitness(
    train: dict[str, float],
    validation: dict[str, float],
    min_train_trades: int,
    min_validation_trades: int,
    pf_cap: float = 10.0,
    drawdown_weight: float = 0.5,
    sample_weight: float = 0.25,
) -> float:
    if (
        train["trades"] < min_train_trades
        or validation["trades"] < min_validation_trades
    ):
        return -1e9
    train_pf = min(max(train["profit_factor"], 0.0), pf_cap)
    validation_pf = min(max(validation["profit_factor"], 0.0), pf_cap)
    train_log_pf = math.log1p(train_pf)
    validation_log_pf = math.log1p(validation_pf)
    worst_drawdown = max(
        abs(train["max_drawdown_pct"]),
        abs(validation["max_drawdown_pct"]),
    )
    min_sample = min(train["trades"], validation["trades"])
    sample_penalty = sample_weight / math.sqrt(max(min_sample, 1))
    return (
        min(train_log_pf, validation_log_pf)
        - 0.5 * abs(train_log_pf - validation_log_pf)
        - drawdown_weight * worst_drawdown / 100.0
        - sample_penalty
    )


def _normalise_labels(values: pd.Series, name: str) -> pd.Series:
    labels = values.astype("string").str.strip()
    if labels.isna().any() or labels.eq("").any():
        raise ValueError(f"{name} labels must be present for every bar")
    return labels.astype(str).str.lower()


def _ensure_session_labels(frame: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(frame.index, pd.DatetimeIndex):
        raise ValueError("input timestamps must be a DatetimeIndex to derive session labels")

    labels = (
        frame["session"].astype("string").str.strip()
        if "session" in frame.columns
        else pd.Series(pd.NA, index=frame.index, dtype="string")
    )
    missing = labels.isna() | labels.eq("")
    if not missing.any():
        return frame

    result = frame.copy()
    labels.loc[missing] = [
        classify_session(timestamp.to_pydatetime())
        for timestamp in frame.index[missing]
    ]
    result["session"] = labels
    return result


def _regimes(frame: pd.DataFrame) -> pd.Series:
    if "regime" in frame.columns:
        return _normalise_labels(frame["regime"], "regime")
    return RegimeDetector(lookback=50).detect(frame).astype(str).str.lower()


def _timeframe_from_path(path: Path, frame: pd.DataFrame) -> str:
    match = re.search(r"_(M\d+|H\d+|D1)_", path.stem, flags=re.IGNORECASE)
    if match:
        return match.group(1).upper()
    if len(frame.index) > 1:
        minutes = int((frame.index[1] - frame.index[0]).total_seconds() // 60)
        known = {1: "M1", 5: "M5", 15: "M15", 30: "M30", 60: "H1", 240: "H4", 1440: "D1"}
        if minutes in known:
            return known[minutes]
    raise ValueError(f"Cannot determine timeframe from {path.name}")


def _strategy_timeframe(timeframe: str) -> str:
    match = re.fullmatch(r"([MHD])(\d+)", timeframe.upper())
    if not match:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    unit, amount = match.groups()
    return f"{amount}{unit.lower()}"


def _group_mask(
    regimes: pd.Series,
    sessions: pd.Series,
    regime: str,
    session: str,
) -> np.ndarray:
    mask = np.ones(len(regimes), dtype=bool)
    if regime != "*":
        mask &= regimes.to_numpy() == regime
    if session != "*":
        mask &= sessions.to_numpy() == session
    return mask


def _context_keys(regimes: pd.Series, sessions: pd.Series) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = [("*", "*")]
    keys.extend((regime, "*") for regime in sorted(regimes.unique()))
    keys.extend(("*", session) for session in sorted(sessions.unique()))
    keys.extend(
        (regime, session)
        for regime in sorted(regimes.unique())
        for session in sorted(sessions.unique())
    )
    return list(dict.fromkeys(keys))


def optimize_strategy_contexts(
    frame: pd.DataFrame,
    strategy_name: str,
    symbol: str,
    timeframe: str,
    *,
    algorithms: tuple[str, ...] = ("ga", "de"),
    population_size: int = 12,
    generations: int = 8,
    min_train_trades: int = 30,
    min_validation_trades: int = 10,
    min_holdout_trades: int = 5,
    commission_bps: float = 5.0,
    slippage_bps: float = 2.0,
    seed: int = 42,
    max_genes: int = 12,
) -> tuple[list[ContextResult], list[dict[str, Any]]]:
    if not frame.index.is_monotonic_increasing or frame.index.has_duplicates:
        raise ValueError("input timestamps must be sorted and unique")
    frame = _ensure_session_labels(frame)
    if len(frame) < 100:
        raise ValueError("at least 100 bars are required for chronological splits")
    if strategy_name not in STRATEGY_REGISTRY:
        raise ValueError(f"unknown QuantX strategy: {strategy_name}")

    frame = frame.copy()
    sessions = _normalise_labels(frame["session"], "session")
    regimes = _regimes(frame)
    frame["regime"] = regimes
    frame["session"] = sessions
    strategy_class = STRATEGY_REGISTRY[strategy_name]
    skip_reason = _static_skip_reason(strategy_name, strategy_class, frame)
    if skip_reason:
        raise ValueError(f"{strategy_name} is not eligible: {skip_reason}")

    train_end = int(len(frame) * 0.6)
    validation_end = int(len(frame) * 0.8)
    slices = {
        "train": np.arange(len(frame)) < train_end,
        "validation": (np.arange(len(frame)) >= train_end)
        & (np.arange(len(frame)) < validation_end),
        "holdout": np.arange(len(frame)) >= validation_end,
    }
    if min(int(mask.sum()) for mask in slices.values()) < 10:
        raise ValueError("chronological train/validation/holdout segments are too small")

    strategy_tf = _strategy_timeframe(timeframe)
    candidate_cache: dict[str, pd.Series] = {}

    def signals_for(params: dict[str, Any]) -> pd.Series:
        cache_key = json.dumps(params, sort_keys=True, separators=(",", ":"))
        if cache_key not in candidate_cache:
            strategy = get_strategy(
                strategy_name,
                StrategyConfig(
                    name=strategy_name,
                    timeframe=strategy_tf,
                    params=params,
                    regime_filter=False,
                ),
            )
            generated = strategy.generate_signals(frame.copy())
            if generated is None or "signal" not in generated.columns:
                raise ValueError("strategy must return a signal column")
            signals = pd.to_numeric(generated["signal"], errors="raise").fillna(0)
            if not signals.isin([-2, -1, 0, 1, 2]).all():
                raise ValueError("strategy signals must be in {-2, -1, 0, 1, 2}")
            candidate_cache[cache_key] = signals.reindex(frame.index)
        return candidate_cache[cache_key]

    group_results: dict[tuple[str, str], ContextResult] = {}
    group_summaries: list[dict[str, Any]] = []
    for regime, session in _context_keys(regimes, sessions):
        context = _group_mask(regimes, sessions, regime, session)
        split_masks = {
            name: context & mask for name, mask in slices.items()
        }
        if not split_masks["train"].any() or not split_masks["validation"].any():
            continue

        def objective(params: dict[str, Any]) -> float:
            signals = signals_for(params)
            train_metrics = _score_context(
                frame, signals, split_masks["train"], timeframe,
                commission_bps, slippage_bps,
            )
            validation_metrics = _score_context(
                frame, signals, split_masks["validation"], timeframe,
                commission_bps, slippage_bps,
            )
            return robust_profit_factor_fitness(
                train_metrics,
                validation_metrics,
                min_train_trades,
                min_validation_trades,
            )

        searches = []
        for algorithm in algorithms:
            search = evolve(
                objective,
                strategy_class,
                algorithm,
                population_size=population_size,
                generations=generations,
                seed=seed,
                max_genes=max_genes,
            )
            searches.append(search)
        if not searches:
            continue
        best = max(searches, key=lambda result: result.fitness)
        if best.fitness <= -1e8:
            group_summaries.append(
                {
                    "regime": regime,
                    "session": session,
                    "status": "insufficient_trades",
                    "fitness": best.fitness,
                }
            )
            continue

        signals = signals_for(best.params)
        train_metrics = _score_context(
            frame, signals, split_masks["train"], timeframe,
            commission_bps, slippage_bps,
        )
        validation_metrics = _score_context(
            frame, signals, split_masks["validation"], timeframe,
            commission_bps, slippage_bps,
        )
        holdout_metrics = _score_context(
            frame, signals, split_masks["holdout"], timeframe,
            commission_bps, slippage_bps,
        )
        if holdout_metrics["trades"] < min_holdout_trades:
            group_summaries.append(
                {
                    "regime": regime,
                    "session": session,
                    "status": "holdout_below_minimum",
                    "fitness": best.fitness,
                }
            )
            continue

        group_results[(regime, session)] = ContextResult(
            regime=regime,
            session=session,
            source_regime=regime,
            source_session=session,
            params=best.params,
            algorithm=best.algorithm,
            fitness=best.fitness,
            train=train_metrics,
            validation=validation_metrics,
            holdout=holdout_metrics,
        )
        group_summaries.append(
            {
                "regime": regime,
                "session": session,
                "algorithm": best.algorithm,
                "fitness": best.fitness,
                "status": "ok",
                "train_trades": train_metrics["trades"],
                "validation_trades": validation_metrics["trades"],
                "holdout_trades": holdout_metrics["trades"],
            }
        )

    output: list[ContextResult] = []
    output_keys: set[tuple[str, str]] = set()
    for regime in sorted(regimes.unique()):
        for session in sorted(sessions.unique()):
            choices = [
                (regime, session),
                (regime, "*"),
                ("*", session),
                ("*", "*"),
            ]
            source = next((key for key in choices if key in group_results), None)
            if source is None:
                continue
            chosen = group_results[source]
            output_keys.add((regime, session))
            output.append(
                ContextResult(
                    regime=regime,
                    session=session,
                    source_regime=chosen.regime,
                    source_session=chosen.session,
                    params=chosen.params,
                    algorithm=chosen.algorithm,
                    fitness=chosen.fitness,
                    train=chosen.train,
                    validation=chosen.validation,
                    holdout=chosen.holdout,
                )
            )
    for key in sorted(group_results):
        if "*" in key and key not in output_keys:
            output.append(group_results[key])
    return output, group_summaries


def run_evolutionary_optimization(
    config_path: Path = DEFAULT_CONFIG,
    data_dir: Path = DEFAULT_DATA_DIR,
    output_dir: Path | None = None,
    strategy_filter: set[str] | None = None,
    symbol_filter: set[str] | None = None,
    algorithms: tuple[str, ...] = ("ga", "de"),
    population_size: int = 12,
    generations: int = 8,
    min_train_trades: int = 30,
    min_validation_trades: int = 10,
    min_holdout_trades: int = 5,
    commission_bps: float = 5.0,
    slippage_bps: float = 2.0,
    seed: int = 42,
    max_genes: int = 12,
) -> Path:
    strategy_names = _strategy_config_names(config_path)
    if strategy_filter:
        strategy_names = [name for name in strategy_names if name in strategy_filter]
    if not strategy_names:
        raise ValueError("No configured QuantX strategies match the requested filter")
    data_paths = sorted(data_dir.glob("*.parquet"))
    if symbol_filter:
        data_paths = [
            path for path in data_paths
            if path.stem.lower() in symbol_filter
            or re.sub(r"_(M\d+|H\d+|D1)_.*$", "", path.stem, flags=re.IGNORECASE).lower()
            in symbol_filter
        ]
    if not data_paths:
        raise ValueError(f"No matching Parquet files found in {data_dir}")
    if not algorithms or any(value.lower() not in {"ga", "de"} for value in algorithms):
        raise ValueError("algorithms must contain one or both of: ga, de")
    if "de" in {value.lower() for value in algorithms} and population_size < 4:
        raise ValueError("Differential Evolution requires population_size >= 4")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    if output_dir is None:
        output_dir = Path(__file__).resolve().parents[1] / "results" / f"quantx_evolution_{stamp}"
    output_dir.mkdir(parents=True, exist_ok=False)

    parameter_entries: list[dict[str, Any]] = []
    source_entries_seen: set[tuple[str, str, str, str, str]] = set()
    summary_rows: list[dict[str, Any]] = []
    skipped_rows: list[dict[str, Any]] = []
    for data_path in data_paths:
        symbol = re.sub(r"_(M\d+|H\d+|D1)_.*$", "", data_path.stem, flags=re.IGNORECASE)
        try:
            frame = _load_ohlc(data_path)
            timeframe = _timeframe_from_path(data_path, frame)
        except Exception as error:
            for strategy in strategy_names:
                skipped_rows.append(
                    {"strategy": strategy, "symbol": symbol, "data_file": data_path.name,
                     "status": f"invalid_input:{type(error).__name__}:{error}"}
                )
            continue

        for strategy in strategy_names:
            try:
                contexts, summaries = optimize_strategy_contexts(
                    frame,
                    strategy,
                    symbol,
                    timeframe,
                    algorithms=algorithms,
                    population_size=population_size,
                    generations=generations,
                    min_train_trades=min_train_trades,
                    min_validation_trades=min_validation_trades,
                    min_holdout_trades=min_holdout_trades,
                    commission_bps=commission_bps,
                    slippage_bps=slippage_bps,
                    seed=seed,
                    max_genes=max_genes,
                )
                for summary in summaries:
                    summary_rows.append(
                        {"strategy": strategy, "symbol": symbol,
                         "timeframe": timeframe, "data_file": data_path.name, **summary}
                    )
                for result in contexts:
                    entry = {
                        "strategy": strategy,
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "regime": result.regime,
                        "session": result.session,
                        "source_regime": result.source_regime,
                        "source_session": result.source_session,
                        "params": result.params,
                        "algorithm": result.algorithm,
                        "fitness": result.fitness,
                        "train": result.train,
                        "validation": result.validation,
                        "holdout": result.holdout,
                        "data_file": data_path.name,
                        "entry_type": "context",
                    }
                    parameter_entries.append(entry)
                    source_key = (
                        strategy.lower(),
                        symbol.lower(),
                        timeframe.upper(),
                        result.source_regime.lower(),
                        result.source_session.lower(),
                    )
                    target_key = (
                        strategy.lower(),
                        symbol.lower(),
                        timeframe.upper(),
                        result.regime.lower(),
                        result.session.lower(),
                    )
                    if source_key != target_key and source_key not in source_entries_seen:
                        source_entries_seen.add(source_key)
                        parameter_entries.append(
                            {
                                **entry,
                                "regime": result.source_regime,
                                "session": result.source_session,
                                "source_regime": result.source_regime,
                                "source_session": result.source_session,
                                "entry_type": "fallback",
                            }
                        )
            except Exception as error:
                skipped_rows.append(
                    {"strategy": strategy, "symbol": symbol, "data_file": data_path.name,
                     "status": f"optimization_failed:{type(error).__name__}:{error}"}
                )

    metadata = {
        "schema_version": 1,
        "version": output_dir.name,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "algorithms": [value.lower() for value in algorithms],
        "population_size": population_size,
        "generations": generations,
        "seed": seed,
        "split": {"train": 0.6, "validation": 0.2, "holdout": 0.2},
        "context_fallback_order": [
            ["regime", "session"], ["regime", "*"], ["*", "session"], ["*", "*"]
        ],
        "session_labels": (
            "provided by the input Parquet file when present; missing labels are "
            "derived from UTC timestamps using live session boundaries"
        ),
        "parameter_bounds": "numeric strategy defaults bounded to 50%-150% (integers >= 1)",
        "objective": "minimum train/validation log profit factor - instability, drawdown, and sample penalties",
        "holdout_use": "evaluated only after selecting the best algorithm and genome by train/validation fitness",
        "commission_bps": commission_bps,
        "slippage_bps": slippage_bps,
    }
    (output_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    (output_dir / "parameter_map.json").write_text(
        json.dumps({"metadata": metadata, "entries": parameter_entries}, indent=2),
        encoding="utf-8",
    )
    for name, rows in (("summary.csv", summary_rows), ("skipped.csv", skipped_rows)):
        if rows:
            columns = list(dict.fromkeys(key for row in rows for key in row))
            with (output_dir / name).open("w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=columns)
                writer.writeheader()
                writer.writerows(rows)
        else:
            (output_dir / name).write_text("", encoding="utf-8")
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--strategies", nargs="+")
    parser.add_argument("--symbols", nargs="+")
    parser.add_argument("--algorithms", nargs="+", choices=("ga", "de"), default=("ga", "de"))
    parser.add_argument("--population-size", type=int, default=12)
    parser.add_argument("--generations", type=int, default=8)
    parser.add_argument("--min-train-trades", type=int, default=30)
    parser.add_argument("--min-validation-trades", type=int, default=10)
    parser.add_argument("--min-holdout-trades", type=int, default=5)
    parser.add_argument("--commission-bps", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=2.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-genes", type=int, default=12)
    args = parser.parse_args()
    result = run_evolutionary_optimization(
        config_path=args.config,
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        strategy_filter={name.lower() for name in args.strategies} if args.strategies else None,
        symbol_filter={name.lower() for name in args.symbols} if args.symbols else None,
        algorithms=tuple(args.algorithms),
        population_size=args.population_size,
        generations=args.generations,
        min_train_trades=args.min_train_trades,
        min_validation_trades=args.min_validation_trades,
        min_holdout_trades=args.min_holdout_trades,
        commission_bps=args.commission_bps,
        slippage_bps=args.slippage_bps,
        seed=args.seed,
        max_genes=args.max_genes,
    )
    print(f"Evolutionary optimization results: {result}", flush=True)


if __name__ == "__main__":
    main()
