"""
equity_tape.py — Load and normalize historical equity performance into
a replay tape for the GenX Cycle Model.

Handles:
  - CSV parsing (date, equity, drawdown, returns)
  - Resampling to a fixed cadence
  - Normalization to a target pool_equity scale
  - Regime classification per tick (trend / drawdown / recovery / chop)
"""

from __future__ import annotations
import csv
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Iterator
import statistics


@dataclass
class Tick:
    ts: datetime
    equity: float          # raw equity from CSV
    drawdown: float        # negative %
    ret: float             # bar return
    # normalized
    pool_equity: float = 0.0
    delta: float = 0.0     # pool_equity[i] - pool_equity[i-1]
    regime: str = "chop"   # trend_up / trend_down / drawdown / recovery / chop


class EquityTape:
    """
    A replayable tape of pool PnL derived from a real equity curve.

    Usage:
        tape = EquityTape.from_csv("date,equity,drawdown,returns.csv",
                                   target_equity=1000.0)
        for tick in tape:
            engine.step(tick)
    """

    def __init__(self, ticks: List[Tick], target_equity: float = 1000.0,
                 vol_scale: float = 1.0):
        self.ticks = ticks
        self.target_equity = target_equity
        self.vol_scale = vol_scale
        self._normalize()

    # ─────────────────────────────────────────────────────────────
    @classmethod
    def from_csv(cls, path: str | Path, target_equity: float = 1000.0,
                 vol_scale: float = 1.0) -> "EquityTape":
        rows: List[Tick] = []
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            for r in reader:
                try:
                    ts = datetime.fromisoformat(r["date"])
                    eq = float(r["equity"])
                    dd = float(r["drawdown"] or 0.0)
                    ret = float(r["returns"]) if r["returns"] else 0.0
                except (ValueError, KeyError, TypeError):
                    continue
                rows.append(Tick(ts=ts, equity=eq, drawdown=dd, ret=ret))
        if not rows:
            raise ValueError(f"No valid rows in {path}")
        return cls(rows, target_equity=target_equity, vol_scale=vol_scale)

    # ─────────────────────────────────────────────────────────────
    def _normalize(self):
        """
        Map raw equity → pool_equity scale anchored at target_equity.

        We anchor at the FIRST row so pool starts at exactly target_equity,
        then apply fractional changes. This preserves the shape of the
        curve (drawdowns, recoveries) while rescaling magnitude.
        """
        base = self.ticks[0].equity
        if base <= 0:
            base = 1.0
        for i, t in enumerate(self.ticks):
            frac = t.equity / base
            t.pool_equity = self.target_equity * frac
            if i > 0:
                raw_delta = t.pool_equity - self.ticks[i - 1].pool_equity
                t.delta = raw_delta * self.vol_scale
                # rescale the pool_equity too so deltas are consistent
                t.pool_equity = self.ticks[i - 1].pool_equity + t.delta
        self._classify_regimes()

    # ─────────────────────────────────────────────────────────────
    def _classify_regimes(self):
        """
        Label each tick by market regime.

        Rules (on the normalized tape):
          - drawdown:   drawdown < -5% AND ret < 0
          - recovery:   drawdown < -5% AND ret > 0
          - trend_up:   last 3 deltas all > 0
          - trend_down: last 3 deltas all < 0
          - chop:       otherwise
        """
        for i, t in enumerate(self.ticks):
            recent = [self.ticks[j].delta for j in range(max(0, i - 2), i + 1)]
            if t.drawdown < -0.05 and t.ret < 0:
                t.regime = "drawdown"
            elif t.drawdown < -0.05 and t.ret > 0:
                t.regime = "recovery"
            elif len(recent) == 3 and all(d > 0 for d in recent):
                t.regime = "trend_up"
            elif len(recent) == 3 and all(d < 0 for d in recent):
                t.regime = "trend_down"
            else:
                t.regime = "chop"

    # ─────────────────────────────────────────────────────────────
    def __iter__(self) -> Iterator[Tick]:
        return iter(self.ticks)

    def __len__(self) -> int:
        return len(self.ticks)

    # ─────────────────────────────────────────────────────────────
    def stats(self) -> dict:
        eqs = [t.pool_equity for t in self.ticks]
        rets = [t.ret for t in self.ticks if t.ret]
        dds = [t.drawdown for t in self.ticks]
        return {
            "n_ticks": len(self.ticks),
            "start_equity": eqs[0],
            "end_equity": eqs[-1],
            "min_equity": min(eqs),
            "max_equity": max(eqs),
            "total_return": (eqs[-1] / eqs[0] - 1) if eqs[0] else 0,
            "max_drawdown": min(dds) if dds else 0,
            "vol_per_bar": statistics.pstdev(rets) if len(rets) > 1 else 0,
            "regimes": self._regime_counts(),
        }

    def _regime_counts(self) -> dict:
        counts: dict = {}
        for t in self.ticks:
            counts[t.regime] = counts.get(t.regime, 0) + 1
        return counts

    # ─────────────────────────────────────────────────────────────
    def describe(self) -> str:
        s = self.stats()
        lines = [
            f"EquityTape: {s['n_ticks']} ticks",
            f"  start=${s['start_equity']:.2f}  end=${s['end_equity']:.2f}  "
            f"min=${s['min_equity']:.2f}  max=${s['max_equity']:.2f}",
            f"  total return: {s['total_return']*100:+.2f}%   "
            f"max drawdown: {s['max_drawdown']*100:+.2f}%",
            f"  vol/bar: {s['vol_per_bar']*100:.4f}%",
            f"  regimes: {s['regimes']}",
        ]
        return "\n".join(lines)