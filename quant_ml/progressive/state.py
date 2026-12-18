"""
state.py — Training state tracking with resumption.
"""
import hashlib
import json
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional


STATE_VERSION = 1


@dataclass
class CellState:
    strategy: str
    symbol: str
    timeframe: str
    status: str = "pending"
    last_trained_at: Optional[str] = None
    last_version: Optional[str] = None
    last_data_hash: Optional[str] = None
    last_data_rows: int = 0
    last_data_start: Optional[str] = None
    last_data_end: Optional[str] = None
    last_oos_sharpe: float = 0.0
    last_oos_edge: float = 0.0
    last_oos_win_rate: float = 0.0
    last_deflated_sharpe: float = 0.0
    last_is_significant: bool = False
    last_n_signals: int = 0
    last_n_trades: int = 0
    last_error: Optional[str] = None
    retrain_count: int = 0
    failed_count: int = 0

    def is_up_to_date(self, current_hash: str, current_rows: int) -> bool:
        if self.status == "failed":
            return False
        if self.status == "pending":
            return False
        if self.last_data_hash != current_hash:
            return False
        if current_rows > self.last_data_rows:
            return False
        return True

    def to_json_dict(self) -> dict:
        """Convert to JSON-safe dict — all keys/values primitive."""
        d = asdict(self)
        # Coerce types
        d["strategy"] = str(d.get("strategy", ""))
        d["symbol"] = str(d.get("symbol", ""))
        d["timeframe"] = str(d.get("timeframe", ""))
        d["status"] = str(d.get("status", "pending"))
        d["last_trained_at"] = str(d["last_trained_at"]) if d.get("last_trained_at") else None
        d["last_version"] = str(d["last_version"]) if d.get("last_version") else None
        d["last_data_hash"] = str(d["last_data_hash"]) if d.get("last_data_hash") else None
        d["last_data_rows"] = int(d.get("last_data_rows", 0))
        d["last_data_start"] = str(d["last_data_start"]) if d.get("last_data_start") else None
        d["last_data_end"] = str(d["last_data_end"]) if d.get("last_data_end") else None
        d["last_oos_sharpe"] = float(d.get("last_oos_sharpe", 0.0))
        d["last_oos_edge"] = float(d.get("last_oos_edge", 0.0))
        d["last_oos_win_rate"] = float(d.get("last_oos_win_rate", 0.0))
        d["last_deflated_sharpe"] = float(d.get("last_deflated_sharpe", 0.0))
        d["last_is_significant"] = bool(d.get("last_is_significant", False))
        d["last_n_signals"] = int(d.get("last_n_signals", 0))
        d["last_n_trades"] = int(d.get("last_n_trades", 0))
        d["last_error"] = str(d["last_error"]) if d.get("last_error") else None
        d["retrain_count"] = int(d.get("retrain_count", 0))
        d["failed_count"] = int(d.get("failed_count", 0))
        return d


class TrainingState:
    def __init__(self, state_path: str = "data/models/training_state.json"):
        self.path = Path(state_path)
        self.cells: Dict[str, CellState] = {}
        self._load()

    @staticmethod
    def _key(strategy: str, symbol: str, timeframe: str) -> str:
        # Ensure all parts are strings
        return f"{str(strategy)}||{str(symbol)}||{str(timeframe)}"

    def _load(self):
        if not self.path.exists():
            return
        try:
            with open(self.path) as f:
                data = json.load(f)
        except Exception:
            return

        for key, cell_dict in data.get("cells", {}).items():
            try:
                # Coerce key fields to str
                if isinstance(cell_dict.get("strategy"), int):
                    cell_dict["strategy"] = str(cell_dict["strategy"])
                if isinstance(cell_dict.get("symbol"), int):
                    cell_dict["symbol"] = str(cell_dict["symbol"])
                if isinstance(cell_dict.get("timeframe"), int):
                    cell_dict["timeframe"] = str(cell_dict["timeframe"])

                self.cells[str(key)] = CellState(**cell_dict)
            except Exception:
                continue

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": STATE_VERSION,
            "updated_at": datetime.utcnow().isoformat(),
            "cells": {str(k): v.to_json_dict() for k, v in self.cells.items()},
        }
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)

    def get(self, strategy: str, symbol: str, timeframe: str) -> Optional[CellState]:
        return self.cells.get(self._key(strategy, symbol, timeframe))

    def update(self, strategy: str, symbol: str, timeframe: str, **kwargs):
        key = self._key(strategy, symbol, timeframe)
        if key not in self.cells:
            self.cells[key] = CellState(
                strategy=str(strategy),
                symbol=str(symbol),
                timeframe=str(timeframe),
            )
        for k, v in kwargs.items():
            if hasattr(self.cells[key], k):
                setattr(self.cells[key], k, v)
        self.cells[key].last_trained_at = datetime.utcnow().isoformat()

    def mark_failed(self, strategy: str, symbol: str, timeframe: str, error: str):
        key = self._key(strategy, symbol, timeframe)
        if key not in self.cells:
            self.cells[key] = CellState(
                strategy=str(strategy),
                symbol=str(symbol),
                timeframe=str(timeframe),
            )
        self.cells[key].status = "failed"
        self.cells[key].last_error = str(error)[:500]
        self.cells[key].failed_count += 1

    def pending_cells(self) -> List[CellState]:
        return [c for c in self.cells.values() if c.status in ("pending", "failed")]

    def trained_cells(self) -> List[CellState]:
        return [c for c in self.cells.values() if c.status == "trained"]

    def summary(self) -> dict:
        statuses = {}
        for c in self.cells.values():
            statuses[c.status] = statuses.get(c.status, 0) + 1
        return {
            "total": len(self.cells),
            "by_status": statuses,
            "trained": len(self.trained_cells()),
            "pending": len([c for c in self.cells.values() if c.status == "pending"]),
            "failed": len([c for c in self.cells.values() if c.status == "failed"]),
        }


def compute_data_fingerprint(rows: int, start: str, end: str, strategy_count: int) -> str:
    s = f"{int(rows)}|{str(start)}|{str(end)}|{int(strategy_count)}"
    return hashlib.sha256(s.encode()).hexdigest()[:16]