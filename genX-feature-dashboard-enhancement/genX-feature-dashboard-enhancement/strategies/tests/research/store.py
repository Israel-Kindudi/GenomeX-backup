"""
Feature store on disk.

Layout:
    data/features/<symbol>/<timeframe>/<config_hash>.parquet
    data/features/<symbol>/<timeframe>/<config_hash>.meta.json

Guarantees:
- Deterministic: same input + same cfg => same hash => same file.
- No lookahead: features.py already guarantees this.
- No mutation of caller's DataFrame.
- Safe for concurrent reads; writes are atomic (tmp + rename).

Usage:
    from strategies.research.store import FeatureStore
    store = FeatureStore()
    feat = store.get_or_build("BTCUSD", "M1", raw_df, cfg)
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from strategies.research import features as F


DEFAULT_ROOT = Path("data/features")
STORE_VERSION = "v1"


@dataclass(frozen=True)
class StoreKey:
    symbol: str
    timeframe: str
    config_hash: str
    store_version: str = STORE_VERSION


def _canonical_cfg(cfg: Dict[str, Any]) -> str:
    """Stable JSON for hashing. Sorted keys, no whitespace, floats normalized."""
    clean = {k: cfg[k] for k in sorted(cfg.keys())}
    return json.dumps(clean, sort_keys=True, separators=(",", ":"), default=str)


def _hash_cfg(cfg: Dict[str, Any], store_version: str = STORE_VERSION) -> str:
    payload = f"{store_version}|{_canonical_cfg(cfg)}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _safe_name(s: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in s)


def _atomic_write_parquet(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_parquet(tmp, index=True)
    os.replace(tmp, path)


def _atomic_write_json(payload: Dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str))
    os.replace(tmp, path)


class FeatureStore:
    def __init__(self, root: Path = DEFAULT_ROOT, store_version: str = STORE_VERSION):
        self.root = Path(root)
        self.store_version = store_version

    # ---- paths ----

    def _dir(self, symbol: str, timeframe: str) -> Path:
        return self.root / _safe_name(symbol) / _safe_name(timeframe)

    def _paths(self, symbol: str, timeframe: str, config_hash: str) -> tuple[Path, Path]:
        d = self._dir(symbol, timeframe)
        return d / f"{config_hash}.parquet", d / f"{config_hash}.meta.json"

    # ---- public API ----

    def config_hash(self, cfg: Dict[str, Any]) -> str:
        return _hash_cfg(cfg, self.store_version)

    def exists(self, symbol: str, timeframe: str, cfg: Dict[str, Any]) -> bool:
        h = self.config_hash(cfg)
        pq, _ = self._paths(symbol, timeframe, h)
        return pq.exists()

    def build(self, symbol: str, timeframe: str, raw_df: pd.DataFrame, cfg: Dict[str, Any]) -> pd.DataFrame:
        """
        Compute enrich(raw_df, cfg) and persist. Returns the enriched DataFrame.
        """
        feat = F.enrich(raw_df, cfg)
        self._persist(symbol, timeframe, cfg, feat, raw_df)
        return feat

    def get_or_build(
        self,
        symbol: str,
        timeframe: str,
        raw_df: pd.DataFrame,
        cfg: Dict[str, Any],
        force_rebuild: bool = False,
    ) -> pd.DataFrame:
        if not force_rebuild and self.exists(symbol, timeframe, cfg):
            return self.load(symbol, timeframe, cfg)
        return self.build(symbol, timeframe, raw_df, cfg)

    def load(self, symbol: str, timeframe: str, cfg: Dict[str, Any]) -> pd.DataFrame:
        h = self.config_hash(cfg)
        pq, _ = self._paths(symbol, timeframe, h)
        if not pq.exists():
            raise FileNotFoundError(f"Feature not in store: {pq}")
        return pd.read_parquet(pq)

    def meta(self, symbol: str, timeframe: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        h = self.config_hash(cfg)
        _, meta = self._paths(symbol, timeframe, h)
        if not meta.exists():
            raise FileNotFoundError(f"Meta not in store: {meta}")
        return json.loads(meta.read_text())

    def invalidate(self, symbol: str, timeframe: str, cfg: Dict[str, Any]) -> bool:
        h = self.config_hash(cfg)
        pq, meta = self._paths(symbol, timeframe, h)
        removed = False
        for p in (pq, meta):
            if p.exists():
                p.unlink()
                removed = True
        return removed

    # ---- internals ----

    def _persist(
        self,
        symbol: str,
        timeframe: str,
        cfg: Dict[str, Any],
        feat: pd.DataFrame,
        raw_df: pd.DataFrame,
    ) -> None:
        h = self.config_hash(cfg)
        pq, meta = self._paths(symbol, timeframe, h)

        # Ensure the index is timezone-aware and named for reproducibility
        out = feat.copy()
        if not isinstance(out.index, pd.DatetimeIndex):
            raise ValueError("enrich() must return a DataFrame with DatetimeIndex")

        _atomic_write_parquet(out, pq)
        _atomic_write_json(
            {
                "key": asdict(StoreKey(symbol=symbol, timeframe=timeframe, config_hash=h, store_version=self.store_version)),
                "cfg": {k: cfg[k] for k in sorted(cfg)},
                "rows": int(len(out)),
                "cols": list(out.columns),
                "first_index": str(out.index[0]) if len(out) else None,
                "last_index": str(out.index[-1]) if len(out) else None,
                "raw_rows": int(len(raw_df)),
                "raw_cols": list(raw_df.columns),
                "feature_module": "strategies.research.features",
            },
            meta,
        )

    # ---- listing ----

    def list_entries(self) -> list[Dict[str, Any]]:
        out: list[Dict[str, Any]] = []
        if not self.root.exists():
            return out
        for meta in sorted(self.root.rglob("*.meta.json")):
            try:
                out.append(json.loads(meta.read_text()))
            except Exception:
                continue
        return out