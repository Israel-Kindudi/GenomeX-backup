"""
discovery.py — Auto-discover data, live sessions, backtest results, strategies.

Project layout:
  C:\\Users\\PC\\GenomeX\\
    quant_ml\\                                       ← this code
    quantX\\                                         ← quantX strategies only
    genX-feature-dashboard-enhancement\\
      genX-feature-dashboard-enhancement\\
        feature\\                                    ← strategy_loader.py
        live_trading\\                                ← live engine + legacy strategies
        data\\forex_data\\                            ← 410 MT5 CSVs
        live_results\\                                ← live sessions
"""
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd


# =============================================================================
# PATH BOOTSTRAP — all project roots on sys.path
# =============================================================================
_PROJECT_ROOTS = [
    Path(r"C:\Users\PC\GenomeX"),
    Path(r"C:\Users\PC\GenomeX\quantX"),
    Path(r"C:\Users\PC\GenomeX\quant_ml"),
    Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement"),
    Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\feature"),
    Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\live_trading"),
    Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement"),
]

for _p in _PROJECT_ROOTS:
    if _p.exists() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


# =============================================================================
# DATA + RESULTS DIRECTORIES
# =============================================================================
DATA_DIRS = [
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\forex_data",
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\data\clean",
]

RESULTS_DIRS = [
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\live_results",
    r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\results",
    r"C:\Users\PC\GenomeX\quantX\results",
    r"C:\Users\PC\GenomeX\quantX\live_results",
]


# =============================================================================
# DISCOVERED UNIVERSE
# =============================================================================
@dataclass
class DataSource:
    path: str
    symbol: str
    timeframe: str
    size_mb: float
    modified_at: str
    kind: str


@dataclass
class DiscoveredUniverse:
    mt5_files: List[DataSource] = field(default_factory=list)
    live_sessions: List[DataSource] = field(default_factory=list)
    backtest_results: List[DataSource] = field(default_factory=list)
    symbols: List[str] = field(default_factory=list)
    timeframes: List[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"MT5 CSVs: {len(self.mt5_files)} | "
            f"Live sessions: {len(self.live_sessions)} | "
            f"Backtest results: {len(self.backtest_results)} | "
            f"Symbols: {len(self.symbols)} | "
            f"Timeframes: {len(self.timeframes)}"
        )


# =============================================================================
# FILE INDEX
# =============================================================================
_FILE_INDEX: Optional[Dict[tuple, str]] = None


def _build_file_index() -> Dict[tuple, str]:
    index = {}
    TIMEFRAMES = [
        "M1", "M2", "M3", "M4", "M5", "M6", "M10", "M12",
        "M15", "M20", "M30",
        "H1", "H2", "H3", "H4", "H6", "H8", "H12",
        "D1", "W1", "MN1",
    ]
    for d in DATA_DIRS:
        root = Path(d)
        if not root.exists():
            continue
        for csv in root.glob("OHLC_*.csv"):
            stem = csv.stem
            if not stem.startswith("OHLC_"):
                continue
            stem = stem[5:]
            matched_tf = None
            for tf in TIMEFRAMES:
                suffix = f"_{tf}"
                if stem.endswith(suffix):
                    matched_tf = tf
                    stem = stem[:-len(suffix)]
                    break
            if matched_tf is None:
                continue
            symbol = stem.strip()
            key = (symbol, matched_tf)
            if key not in index:
                index[key] = str(csv)
    return index


def rebuild_file_index():
    global _FILE_INDEX
    _FILE_INDEX = _build_file_index()


def find_mt5_file(symbol: str, timeframe: str) -> Optional[str]:
    global _FILE_INDEX
    if _FILE_INDEX is None:
        _FILE_INDEX = _build_file_index()
    key = (symbol.strip(), timeframe.strip())
    if key in _FILE_INDEX:
        return _FILE_INDEX[key]
    for (sym, tf), path in _FILE_INDEX.items():
        if tf == timeframe and (symbol in sym or sym in symbol):
            return path
    return None


# =============================================================================
# DISCOVERY
# =============================================================================
def discover_all() -> DiscoveredUniverse:
    universe = DiscoveredUniverse()

    rebuild_file_index()
    global _FILE_INDEX
    if _FILE_INDEX:
        for (sym, tf), path in _FILE_INDEX.items():
            p = Path(path)
            try:
                stat = p.stat()
                universe.mt5_files.append(DataSource(
                    path=path,
                    symbol=sym,
                    timeframe=tf,
                    size_mb=stat.st_size / (1024 * 1024),
                    modified_at=datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    kind="mt5_csv",
                ))
            except Exception:
                pass

    for d in RESULTS_DIRS:
        root = Path(d)
        if not root.exists():
            continue
        for session_dir in root.glob("session_*"):
            for fname in ("trades.json", "events.jsonl"):
                f = session_dir / fname
                if f.exists():
                    try:
                        stat = f.stat()
                        universe.live_sessions.append(DataSource(
                            path=str(f),
                            symbol="MULTI",
                            timeframe="MULTI",
                            size_mb=stat.st_size / (1024 * 1024),
                            modified_at=datetime.fromtimestamp(stat.st_mtime).isoformat(),
                            kind="live_trades" if fname == "trades.json" else "session_event",
                        ))
                    except Exception:
                        pass

    for d in RESULTS_DIRS:
        root = Path(d)
        if not root.exists():
            continue
        for result_file in root.rglob("backtest_results.json"):
            try:
                stat = result_file.stat()
                universe.backtest_results.append(DataSource(
                    path=str(result_file),
                    symbol="MULTI",
                    timeframe="MULTI",
                    size_mb=stat.st_size / (1024 * 1024),
                    modified_at=datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    kind="backtest",
                ))
            except Exception:
                pass

    universe.symbols = sorted(set(f.symbol for f in universe.mt5_files))
    universe.timeframes = sorted(set(f.timeframe for f in universe.mt5_files))
    return universe


# =============================================================================
# STRATEGY LOADING — uses strategy_loader from feature/ (both engines)
# =============================================================================
def list_strategies_from_engine(verbose: bool = True) -> List[str]:
    """
    Get ALL registered strategies from the live engine.

    This uses strategy_loader.py from feature/ which registers BOTH:
      - 17 native legacy strategies (Scalping RSI+VWMA, Trend Following, ...)
      - 56 quantX strategies (adx_trend, donchian_breakout, ...)

    Total: 73 strategies by default.
    """
    errors = []

    # Attempt 1: strategy_loader (preferred — has BOTH legacy + quantX)
    try:
        from strategy_loader import list_quantx_strategies, build_quantx_registry
        # Reconstruct the FULL class map: legacy + quantX
        # The engine's STRATEGY_CLASS_MAP has both.
        # strategy_loader only knows quantX, so we need the engine's map.
        try:
            from live_trading.live_trading_ml_gate_v2 import STRATEGY_CLASS_MAP
            if verbose:
                print(f"[Discovery] live engine STRATEGY_CLASS_MAP: "
                      f"{len(STRATEGY_CLASS_MAP)} strategies (legacy + quantX)")
            return sorted(STRATEGY_CLASS_MAP.keys())
        except Exception as e:
            errors.append(f"live_trading_ml_gate_v2: {type(e).__name__}: {e}")
            # Fall through to quantX-only
    except Exception as e:
        errors.append(f"strategy_loader: {type(e).__name__}: {e}")

    # Attempt 2: quantX only via strategy_loader
    try:
        from strategy_loader import list_quantx_strategies
        names = list_quantx_strategies()
        if verbose:
            print(f"[Discovery] strategy_loader (quantX only): {len(names)} strategies")
        return names
    except Exception as e:
        errors.append(f"strategy_loader.list_quantx: {type(e).__name__}: {e}")

    # Attempt 3: direct quantX registry
    try:
        from quant_strategies.strategies import STRATEGY_REGISTRY
        names = [f"quantX: {n}" for n in sorted(STRATEGY_REGISTRY.keys())]
        if verbose:
            print(f"[Discovery] quant_strategies.STRATEGY_REGISTRY (quantX only): "
                  f"{len(names)} strategies")
        return names
    except Exception as e:
        errors.append(f"quant_strategies: {type(e).__name__}: {e}")

    if verbose:
        print("[Discovery] ⚠ Could not load strategies from any source:")
        for err in errors:
            print(f"           {err}")
        print(f"[Discovery]   sys.path[:8] = {sys.path[:8]}")
    return []


# =============================================================================
# DATA LOADING
# =============================================================================
def load_live_trades() -> pd.DataFrame:
    records = []
    for d in RESULTS_DIRS:
        root = Path(d)
        if not root.exists():
            continue
        for session_dir in root.glob("session_*"):
            trades_file = session_dir / "trades.json"
            if not trades_file.exists():
                continue
            try:
                with open(trades_file) as f:
                    trades = json.load(f)
                for t in trades:
                    t["session_dir"] = str(session_dir)
                    records.append(t)
            except Exception:
                continue
    return pd.DataFrame(records) if records else pd.DataFrame()


def load_backtest_signals() -> pd.DataFrame:
    records = []
    for d in RESULTS_DIRS:
        root = Path(d)
        if not root.exists():
            continue
        for result_file in root.rglob("backtest_results.json"):
            try:
                with open(result_file) as f:
                    data = json.load(f)
                if isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict):
                            records.append(item)
            except Exception:
                continue
    return pd.DataFrame(records) if records else pd.DataFrame()