"""
Research Database – Live trades + backtest trades.

Architecture:
  - Live trades:     research_data/trades.jsonl    (append-only audit log, live only)
  - Backtest trades: backtest_reports/*.csv         (read via dashboard.utils.backtest_loader)

Backtest data is NEVER written to trades.jsonl. This is intentional:
trades.jsonl is the live-trade audit log, backtest is read fresh from CSVs
every time (which also means bug fixes in the parser propagate instantly).
"""

import os
import json
import pandas as pd


class ResearchDatabase:
    def __init__(self, include_live=True):
        """
        include_live: if True, read_all_trades() also includes backtest trades.
                      (Kept for backward compatibility; live trades are always read.)
        """
        self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.trades_file = os.path.join(self.base_dir, "research_data", "trades.jsonl")
        self.include_live = include_live
        os.makedirs(os.path.dirname(self.trades_file), exist_ok=True)

    # ========================================================================
    # LIVE TRADES — read/write trades.jsonl
    # ========================================================================
    def _load_live_trades(self):
        """Read live trades from research_data/trades.jsonl (JSONL, one trade per line)."""
        trades = []
        if not os.path.exists(self.trades_file):
            return trades
        with open(self.trades_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    trades.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return trades

    def append_trade(self, trade):
        """Append a single live trade to trades.jsonl."""
        with open(self.trades_file, "a", encoding="utf-8") as f:
            json.dump(trade, f, default=str)
            f.write("\n")

    def append_trades(self, trades):
        """Append multiple live trades to trades.jsonl."""
        with open(self.trades_file, "a", encoding="utf-8") as f:
            for trade in trades:
                json.dump(trade, f, default=str)
                f.write("\n")

    # ========================================================================
    # BACKTEST TRADES — read from CSVs via the canonical loader
    # ========================================================================
    def _load_backtest_trades(self):
        """
        Read backtest trades from backtest_reports/*.csv.

        Uses dashboard.utils.backtest_loader as the single source of truth for
        filename parsing. Never reads from trades.jsonl.
        """
        try:
            from dashboard.utils.backtest_loader import (
                list_backtest_runs,
                load_backtest_trades,
            )
        except Exception as e:
            print(f"⚠️ Could not import backtest_loader: {e}")
            return []

        index = list_backtest_runs()
        if index.empty:
            return []

        frames = []
        for run_id in index["run_id"]:
            try:
                df = load_backtest_trades(run_id)
            except Exception as e:
                print(f"⚠️ Skipping run {run_id}: {e}")
                continue
            if not df.empty:
                frames.append(df)

        if not frames:
            return []

        combined = pd.concat(frames, ignore_index=True)
        return combined.to_dict("records")

    # ========================================================================
    # UNIFIED VIEW
    # ========================================================================
    def read_all_trades(self):
        """
        Return a normalized DataFrame containing live trades,
        optionally combined with backtest trades.

        Returns columns (where available):
            source, ticket, strategy, symbol, timeframe, action/direction,
            entry_time, exit_time, entry_price, exit_price, pnl, status, regime
        """
        all_trades = []
        all_trades.extend(self._load_live_trades())
        if self.include_live:
            all_trades.extend(self._load_backtest_trades())

        if not all_trades:
            print("⚠️ No trades found in any source.")
            return pd.DataFrame()

        df = pd.DataFrame(all_trades)

        for col in ("entry_time", "exit_time"):
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors="coerce")

        # Normalize direction naming: backtest uses 'direction', live uses 'action'
        if "action" in df.columns and "direction" not in df.columns:
            df["direction"] = df["action"]
        elif "direction" in df.columns and "action" not in df.columns:
            df["action"] = df["direction"]

        return df

    # ========================================================================
    # CONVENIENCE QUERIES
    # ========================================================================
    def get_win_rate_by_strategy(self):
        """Return win rate per strategy from closed trades."""
        df = self.read_all_trades()
        if df.empty:
            return pd.DataFrame()
        closed = df[df["status"] == "closed"]
        if closed.empty:
            return pd.DataFrame()
        return closed.groupby("strategy")["pnl"].apply(
            lambda x: (x > 0).mean() * 100
        ).round(2)

    def sync_live_to_research(self):
        """
        Deprecated: live trades are now written directly by the live engine
        via append_trade/append_trades. This method exists only for
        backward compatibility with older callers.
        """
        print("ℹ️ sync_live_to_research is deprecated — live engine writes directly.")
        return 0