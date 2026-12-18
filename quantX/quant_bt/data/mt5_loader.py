# quant_bt/data/mt5_loader.py
"""
MT5 CSV loader.
Handles the exact format exported by MT5's "Save as CSV" from chart:

    Time,Open,High,Low,Close,Tick_Volume,Real_Volume,Spread
    2025.09.26 20:35:00,172.44,172.55,172.44,172.55,15,0,20

Key challenges:
  - Dot-separated dates: 2025.09.26 (not ISO)
  - Real_Volume may be 0 for many brokers → fallback to Tick_Volume
  - Spread in points, needs conversion to price via symbol_info
  - Filenames may have spaces and mixed case
"""
import re
from pathlib import Path
from typing import Optional, Union, Dict
from dataclasses import dataclass, field

import numpy as np
import pandas as pd


# Standard MT5 column aliases (case-insensitive matching)
COLUMN_ALIASES = {
    'time': ['time', 'date', 'datetime', 'timestamp'],
    'open': ['open', 'o'],
    'high': ['high', 'h'],
    'low': ['low', 'l'],
    'close': ['close', 'c'],
    'tick_volume': ['tick_volume', 'tickvolume', 'volume', 'tickvol'],
    'real_volume': ['real_volume', 'realvolume', 'real_vol'],
    'spread': ['spread'],
}


@dataclass
class LoadConfig:
    """Configuration for loading an MT5 CSV."""
    timestamp_col: str = 'Time'
    tz: Optional[str] = None                       # e.g. 'UTC'
    real_volume_fallback_to_tick: bool = True
    validate_ohlc: bool = True                     # high >= low, etc.
    drop_duplicates: bool = True
    drop_na: bool = True
    sort_index: bool = True
    # Symbol metadata (needed for spread → price conversion)
    point_value: float = 0.01                      # 1 point = X price units
    spread_in_points: bool = True                  # default for MT5 exports


class MT5CSVLoader:
    """Loads a single MT5 CSV file into a normalized DataFrame."""
    
    def __init__(self, config: Optional[LoadConfig] = None):
        self.cfg = config or LoadConfig()
    
    def load(self, path: Union[str, Path]) -> pd.DataFrame:
        """Load one CSV. Returns normalized OHLCV+spread DataFrame."""
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"CSV not found: {path}")
        
        # Read with explicit encoding fallback
        df = self._read_csv(path)
        
        # Normalize columns
        df = self._normalize_columns(df)
        
        # Parse timestamp
        df = self._parse_timestamp(df)
        
        # Clean
        if self.cfg.drop_na:
            df = df.dropna(subset=['open', 'high', 'low', 'close'])
        if self.cfg.drop_duplicates:
            df = df[~df.index.duplicated(keep='first')]
        if self.cfg.validate_ohlc:
            df = self._validate_ohlc(df)
        if self.cfg.sort_index:
            df = df.sort_index()
        
        # Volume handling
        df = self._resolve_volume(df)
        
        # Spread handling — convert to price units
        if 'spread' in df.columns:
            if self.cfg.spread_in_points:
                df['spread_price'] = df['spread'] * self.cfg.point_value
            else:
                df['spread_price'] = df['spread']
        
        # Attach metadata
        df.attrs['symbol'] = self._infer_symbol(path)
        df.attrs['timeframe'] = self._infer_timeframe(path)
        df.attrs['source_file'] = str(path)
        df.attrs['point_value'] = self.cfg.point_value
        
        return df
    
    def _read_csv(self, path: Path) -> pd.DataFrame:
        for encoding in ['utf-8', 'utf-8-sig', 'cp1252', 'latin-1']:
            try:
                return pd.read_csv(path, encoding=encoding)
            except UnicodeDecodeError:
                continue
        raise ValueError(f"Could not decode {path}")
    
    def _normalize_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Map any MT5 alias → canonical column names."""
        rename = {}
        lower_cols = {c.lower().strip(): c for c in df.columns}
        
        for canonical, aliases in COLUMN_ALIASES.items():
            for alias in aliases:
                if alias in lower_cols:
                    rename[lower_cols[alias]] = canonical
                    break
        
        df = df.rename(columns=rename)
        
        # Required columns
        required = ['open', 'high', 'low', 'close']
        missing = [c for c in required if c not in df.columns]
        if missing:
            raise ValueError(f"Missing required columns {missing}. "
                             f"Found: {list(df.columns)}")
        return df
    
    def _parse_timestamp(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Parse MT5 timestamps. Handles:
          - '2025.09.26 20:35:00'  (dot-separated)
          - '2025-09-26 20:35:00'  (ISO, in case some exports use this)
        """
        time_col = self.cfg.timestamp_col
        # Find timestamp column (aliased to 'time')
        if 'time' not in df.columns:
            # Try case-insensitive
            for c in df.columns:
                if c.lower() == time_col.lower():
                    df = df.rename(columns={c: 'time'})
                    break
        
        ts = df['time'].astype(str).str.strip()
        
        # Detect format: dots vs dashes
        if ts.iloc[0].count('.') >= 2:
            fmt = '%Y.%m.%d %H:%M:%S'
        else:
            fmt = '%Y-%m-%d %H:%M:%S'
        
        parsed = pd.to_datetime(ts, format=fmt, errors='coerce')
        
        # Fallback for other formats (e.g., with milliseconds)
        if parsed.isna().any():
            fallback = pd.to_datetime(ts, errors='coerce')
            parsed = parsed.fillna(fallback)
        
        if parsed.isna().any():
            raise ValueError(f"Could not parse timestamps. "
                             f"Sample: {ts.iloc[:3].tolist()}")
        
        if self.cfg.tz:
            parsed = parsed.dt.tz_localize(self.cfg.tz)
        
        df = df.drop(columns=['time']).set_index(parsed)
        df.index.name = 'timestamp'
        return df
    
    def _validate_ohlc(self, df: pd.DataFrame) -> pd.DataFrame:
        """Drop rows where OHLC is inconsistent."""
        invalid = (
            (df['high'] < df['low']) |
            (df['high'] < df['open']) |
            (df['high'] < df['close']) |
            (df['low'] > df['open']) |
            (df['low'] > df['close']) |
            (df['close'] <= 0) |
            (df['open'] <= 0)
        )
        n_invalid = invalid.sum()
        if n_invalid > 0:
            # Log but don't fail
            df.attrs['n_invalid_rows'] = int(n_invalid)
            df = df[~invalid]
        return df
    
    def _resolve_volume(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Handle Real_Volume = 0 (common with non-crypto brokers).
        Fallback to Tick_Volume if Real_Volume is empty.
        """
        has_real = 'real_volume' in df.columns and (df['real_volume'] > 0).any()
        has_tick = 'tick_volume' in df.columns
        
        if has_real:
            df['volume'] = df['real_volume']
            df.attrs['volume_source'] = 'real'
        elif has_tick and self.cfg.real_volume_fallback_to_tick:
            df['volume'] = df['tick_volume']
            df.attrs['volume_source'] = 'tick'
        else:
            df['volume'] = 1.0
            df.attrs['volume_source'] = 'synthetic'
        
        return df
    
    @staticmethod
    def _infer_symbol(path: Path) -> str:
        """
        Extract symbol from MT5 CSV filename.
        Patterns:
          'OHLC_XAUUSD_i_M1.csv' → 'XAUUSD_i'
          'OHLC_BreakX 1200_M1.csv' → 'BreakX 1200'
          'OHLC_MAX GainX 1000_M1.csv' → 'MAX GainX 1000'
          'OHLC_FX Vol 20_M1.csv' → 'FX Vol 20'
        """
        stem = path.stem
        if stem.startswith('OHLC_'):
            stem = stem[5:]
        # Strip trailing timeframe: _M1, _M5, _M15, _M30, _H1, _H4, _D1
        match = re.search(r'_(M\d+|H\d+|D\d+)$', stem)
        if match:
            stem = stem[:match.start()]
        return stem.strip()
    
    @staticmethod
    def _infer_timeframe(path: Path) -> str:
        match = re.search(r'_(M\d+|H\d+|D\d+)', path.stem)
        return match.group(1) if match else 'unknown'


# =============================================================================
# TIMEFRAME UTILITIES
# =============================================================================

TIMEFRAME_MINUTES = {
    'M1': 1, 'M5': 5, 'M15': 15, 'M30': 30,
    'H1': 60, 'H4': 240, 'D1': 1440,
}


def infer_timeframe_minutes(tf: str) -> int:
    return TIMEFRAME_MINUTES.get(tf, 1)


def bars_per_year(tf: str, trading_hours_per_day: float = 24,
                  trading_days_per_year: float = 252) -> float:
    """
    Bars per calendar year for a timeframe.
    For 24/7 markets (synthetics, crypto): trading_hours_per_day=24,
    trading_days_per_year=365.
    For forex: 24 hours × 252 days ≈ 6048 h/year.
    """
    minutes = infer_timeframe_minutes(tf)
    total_minutes = trading_hours_per_day * 60 * trading_days_per_year
    return total_minutes / minutes


# =============================================================================
# MULTI-SYMBOL LOADER
# =============================================================================

@dataclass
class MultiSymbolLoadConfig:
    """For loading all CSVs in a directory tree."""
    root_dir: Path
    glob_pattern: str = '**/OHLC_*.csv'
    timeframe: Optional[str] = None    # filter by TF, e.g., 'M5'
    symbol_filter: Optional[list] = None   # substring match
    max_files: Optional[int] = None
    load_config: LoadConfig = field(default_factory=LoadConfig)


class MultiSymbolLoader:
    """Load and normalize a whole directory of MT5 CSVs."""
    
    def __init__(self, config: MultiSymbolLoadConfig):
        self.cfg = config
        self.loader = MT5CSVLoader(config.load_config)
    
    def scan(self) -> pd.DataFrame:
        """Return a DataFrame catalog of all matching files."""
        root = Path(self.cfg.root_dir)
        files = list(root.glob(self.cfg.glob_pattern))
        
        if self.cfg.timeframe:
            files = [f for f in files
                     if self.loader._infer_timeframe(f) == self.cfg.timeframe]
        
        if self.cfg.symbol_filter:
            files = [f for f in files
                     if any(s in f.stem for s in self.cfg.symbol_filter)]
        
        if self.cfg.max_files:
            files = files[:self.cfg.max_files]
        
        rows = []
        for f in files:
            rows.append({
                'path': f,
                'filename': f.name,
                'symbol': self.loader._infer_symbol(f),
                'timeframe': self.loader._infer_timeframe(f),
                'size_mb': f.stat().st_size / (1024 * 1024),
            })
        return pd.DataFrame(rows)
    
    def load_all(self, catalog: Optional[pd.DataFrame] = None) -> Dict[str, pd.DataFrame]:
        """
        Load every file → dict keyed by symbol.
        If a symbol appears at multiple timeframes, key is 'symbol|TF'.
        """
        if catalog is None:
            catalog = self.scan()
        
        result = {}
        for _, row in catalog.iterrows():
            try:
                df = self.loader.load(row['path'])
                key = row['symbol']
                # Multi-TF collision → suffix
                if key in result:
                    key = f"{key}|{row['timeframe']}"
                result[key] = df
            except Exception as e:
                print(f"[MultiSymbolLoader] Failed {row['filename']}: {e}")
        
        return result


# =============================================================================
# RESAMPLER (M1 → M5 → M15 → ...)
# =============================================================================

class MT5Resampler:
    """
    Resample M1 bars to a higher timeframe using MT5 conventions:
      - open: first open
      - high: max high
      - low: min low
      - close: last close
      - volume: sum
      - spread: mean (or max, for conservative cost model)
    """
    
    def __init__(self, spread_agg: str = 'max'):
        self.spread_agg = spread_agg
    
    def resample(self, df: pd.DataFrame, rule: str) -> pd.DataFrame:
        agg = {
            'open': 'first',
            'high': 'max',
            'low': 'min',
            'close': 'last',
            'volume': 'sum',
        }
        if 'spread' in df.columns:
            agg['spread'] = self.spread_agg
        if 'spread_price' in df.columns:
            agg['spread_price'] = self.spread_agg
        
        out = df.resample(rule).agg(agg).dropna()
        
        # Preserve metadata
        out.attrs = df.attrs.copy()
        return out
    
    def resample_m1_to(self, df: pd.DataFrame, target_tf: str) -> pd.DataFrame:
        """Resample M1 → target (M5, M15, M30, H1, H4, D1)."""
        rules = {
            'M5': '5min', 'M15': '15min', 'M30': '30min',
            'H1': '1h', 'H4': '4h', 'D1': '1D',
        }
        if target_tf not in rules:
            raise ValueError(f"Unsupported timeframe: {target_tf}. "
                             f"Use: {list(rules)}")
        return self.resample(df, rules[target_tf])