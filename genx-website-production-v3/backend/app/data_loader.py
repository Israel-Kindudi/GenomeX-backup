import os
import glob
import json
import math
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any
import pandas as pd
from .config import settings


def _finite_number(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _parse_live_timestamp(value) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _trade_timestamp(trade: Dict[str, Any]) -> Optional[datetime]:
    return _parse_live_timestamp(
        trade.get("exit_time") or trade.get("close_time")
        or trade.get("entry_time") or trade.get("timestamp")
    )


def _closed_trades(trades: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    closed = [
        trade for trade in trades
        if trade.get("status") == "closed" and _finite_number(trade.get("pnl")) is not None
    ]
    return sorted(
        closed,
        key=lambda trade: _trade_timestamp(trade) or datetime.min.replace(tzinfo=timezone.utc),
    )


def _summarize_trades(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    closed = _closed_trades(trades)
    pnl_values = [_finite_number(trade.get("pnl")) or 0.0 for trade in closed]
    wins = [pnl for pnl in pnl_values if pnl > 0]
    losses = [pnl for pnl in pnl_values if pnl < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    cumulative = 0.0
    peak = 0.0
    max_drawdown = 0.0
    for pnl in pnl_values:
        cumulative += pnl
        peak = max(peak, cumulative)
        max_drawdown = max(max_drawdown, peak - cumulative)
    return {
        "trades": len(trades),
        "closed": len(closed),
        "open": sum(trade.get("status") == "open" for trade in trades),
        "stale": sum(trade.get("status") == "stale" for trade in trades),
        "pnl": round(sum(pnl_values), 2),
        "win_rate": round(len(wins) / len(closed) * 100, 2) if closed else None,
        "profit_factor": (
            round(gross_profit / gross_loss, 4)
            if gross_loss > 0
            else None
        ),
        "expectancy": round(sum(pnl_values) / len(closed), 2) if closed else None,
        "average_win": round(gross_profit / len(wins), 2) if wins else None,
        "average_loss": round(gross_loss / len(losses), 2) if losses else None,
        "realized_rr": (
            round((gross_profit / len(wins)) / (gross_loss / len(losses)), 4)
            if wins and losses else None
        ),
        "max_drawdown_pnl": round(max_drawdown, 2),
    }


def _group_trades(
    trades: List[Dict[str, Any]],
    key_for_trade,
) -> List[Dict[str, Any]]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for trade in _closed_trades(trades):
        key = key_for_trade(trade)
        groups.setdefault(key or "Unclassified", []).append(trade)
    result = []
    for key, items in groups.items():
        result.append({"name": str(key), **_summarize_trades(items)})
    return sorted(result, key=lambda group: (-group["pnl"], group["name"]))


def _session_analytics(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    closed = sorted(
        _closed_trades(trades),
        key=lambda trade: _trade_timestamp(trade) or datetime.min.replace(tzinfo=timezone.utc),
    )
    realized = 0.0
    curve = []
    for trade in closed:
        realized += _finite_number(trade.get("pnl")) or 0.0
        timestamp = _trade_timestamp(trade)
        if timestamp:
            curve.append({"timestamp": timestamp.isoformat(), "pnl": round(realized, 2)})

    def timestamp_key(trade):
        return trade.get("entry_time") or trade.get("timestamp")

    def hour_key(trade):
        timestamp = _parse_live_timestamp(timestamp_key(trade))
        return f"{timestamp.hour:02d}:00 UTC" if timestamp else "Unclassified"

    def weekday_key(trade):
        timestamp = _parse_live_timestamp(timestamp_key(trade))
        return timestamp.strftime("%A") if timestamp else "Unclassified"

    return {
        "summary": _summarize_trades(trades),
        "by_hour": _group_trades(trades, hour_key),
        "by_weekday": _group_trades(trades, weekday_key),
        "by_regime": _group_trades(trades, lambda trade: trade.get("regime")),
        "by_symbol": _group_trades(trades, lambda trade: trade.get("symbol")),
        "by_strategy": _group_trades(trades, lambda trade: trade.get("strategy")),
        "realized_pnl_curve": curve,
    }


class GenXDataLoader:
    """Read-only access to GenX project files."""

    def __init__(self, root: Optional[str] = None):
        self.root = os.path.abspath(root or settings.genx_root)

    # -------- DNA --------
    def list_dna(self) -> List[Dict[str, Any]]:
        files = glob.glob(os.path.join(self.root, "dna_results", "*_DNA.json"))
        result = []
        for f in files:
            try:
                with open(f) as fh:
                    data = json.load(fh)
                result.append({
                    "file": os.path.basename(f),
                    "symbol": data.get("symbol"),
                    "timeframe": data.get("timeframe"),
                    "bars": data.get("bars", 0),
                })
            except Exception:
                continue
        return result

    def get_dna(self, symbol: str, timeframe: str = "M5") -> Optional[Dict[str, Any]]:
        pattern = os.path.join(self.root, "dna_results", f"*{symbol}*{timeframe}*_DNA.json")
        files = glob.glob(pattern)
        if not files:
            return None
        try:
            with open(files[0]) as f:
                return json.load(f)
        except Exception:
            return None

    # -------- Strategies --------
    def list_strategies(self) -> List[Dict[str, Any]]:
        """Read the strategy map from the optimizer."""
        try:
            import sys
            if self.root not in sys.path:
                sys.path.insert(0, self.root)
            from optimization.strategy_optimizer import STRATEGY_MAP
            return [
                {
                    "name": name,
                    "class": cls.__name__,
                    "parameters": {k: {"min": v[0], "max": v[1]} for k, v in bounds.items()},
                }
                for name, (cls, bounds) in STRATEGY_MAP.items()
            ]
        except Exception as e:
            return [{"error": str(e)}]

    # -------- Backtest summaries --------
    def load_backtest_summaries(self) -> pd.DataFrame:
        files = glob.glob(os.path.join(self.root, "backtest_reports", "*_summary.csv"))
        frames = []
        for f in files:
            try:
                df = pd.read_csv(f)
                df["_file"] = os.path.basename(f)
                frames.append(df)
            except Exception:
                continue
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    # -------- Optimized parameters --------
    def load_optimized(self) -> pd.DataFrame:
        files = glob.glob(os.path.join(self.root, "optimized_strategies", "*_final.json"))
        records = []
        for f in files:
            try:
                with open(f) as fh:
                    data = json.load(fh)
                report = data.get("best_report", {}) or {}
                records.append({
                    "strategy": data.get("strategy"),
                    "symbol": data.get("symbol"),
                    "best_fitness": data.get("best_fitness"),
                    "total_trades": report.get("total_trades"),
                    "total_pnl": report.get("total_pnl"),
                    "win_rate": report.get("win_rate"),
                    "sharpe": report.get("sharpe_ratio"),
                    "max_drawdown": report.get("max_drawdown"),
                    "file": os.path.basename(f),
                })
            except Exception:
                continue
        return pd.DataFrame(records)

    # -------- Live sessions --------
    def list_live_sessions(self) -> List[Dict[str, Any]]:
        base = os.path.join(self.root, "live_results")
        if not os.path.isdir(base):
            return []
        sessions = []
        for folder in sorted(os.listdir(base)):
            if not folder.startswith("session_"):
                continue
            path = os.path.join(base, folder)
            trades_file = os.path.join(path, "trades.json")
            trades = []
            if os.path.exists(trades_file):
                try:
                    with open(trades_file) as f:
                        trades = json.load(f)
                except Exception:
                    pass
            sessions.append({
                "session_id": folder,
                **_summarize_trades(trades),
            })
        return sessions

    def get_live_analytics(self) -> Dict[str, Any]:
        sessions = self.list_live_sessions()
        all_trades = []
        for session in sessions:
            details = self.get_live_session(session["session_id"])
            if details:
                all_trades.extend(details["trades"])
        analytics = _session_analytics(all_trades)
        by_session = [
            {"name": session["session_id"], **session}
            for session in sessions
            if session.get("closed", 0) > 0
        ]
        return {
            **analytics,
            "summary": {
                **analytics["summary"],
                "sessions": len(sessions),
                "active_sessions": sum(session.get("open", 0) > 0 for session in sessions),
            },
            "by_session": sorted(by_session, key=lambda item: (-item["pnl"], item["name"])),
            "best_sessions": sorted(
                by_session, key=lambda item: (-item["pnl"], item["name"])
            )[:5],
            "worst_sessions": sorted(
                by_session, key=lambda item: (item["pnl"], item["name"])
            )[:5],
            "best_strategies": analytics["by_strategy"][:5],
            "worst_strategies": sorted(
                analytics["by_strategy"], key=lambda item: (item["pnl"], item["name"])
            )[:5],
        }

    def get_live_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        if (
            not session_id.startswith("session_")
            or os.path.basename(session_id) != session_id
            or "/" in session_id
            or "\\" in session_id
        ):
            return None
        path = os.path.join(self.root, "live_results", session_id)
        trades_file = os.path.join(path, "trades.json")
        events_file = os.path.join(path, "events.jsonl")
        if not os.path.exists(trades_file):
            return None
        trades = []
        with open(trades_file) as f:
            trades = json.load(f)
        equity = []
        equity_file = os.path.join(path, "equity.json")
        if os.path.exists(equity_file):
            with open(equity_file, encoding="utf-8") as f:
                snapshots = json.load(f)
            for point in snapshots if isinstance(snapshots, list) else []:
                if not isinstance(point, dict):
                    continue
                value = _finite_number(point.get("equity"))
                if value is None:
                    continue
                equity.append({
                    **point,
                    "equity": value,
                    "timestamp": point.get("timestamp"),
                })
        elif os.path.exists(events_file):
            with open(events_file) as f:
                for line in f:
                    try:
                        e = json.loads(line.strip())
                        if e.get("type") == "equity":
                            data = e.get("data")
                            if isinstance(data, dict):
                                equity.append({
                                    **data,
                                    "timestamp": e.get("timestamp"),
                                })
                    except Exception:
                        continue
        return {
            "session_id": session_id,
            "trades": trades,
            "equity": equity,
            "analytics": _session_analytics(trades),
        }

    # -------- Mining results --------
    def list_mining_runs(self) -> List[Dict[str, Any]]:
        base = os.path.join(self.root, "mining_results")
        if not os.path.isdir(base):
            return []
        runs = []
        for folder in sorted(os.listdir(base), reverse=True):
            if not folder.startswith("run_"):
                continue
            meta_file = os.path.join(base, folder, "run_metadata.json")
            meta = {}
            if os.path.exists(meta_file):
                try:
                    with open(meta_file) as f:
                        meta = json.load(f)
                except Exception:
                    pass
            runs.append({"run_id": folder, "metadata": meta})
        return runs

    def get_mining_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        base = os.path.join(self.root, "mining_results", run_id)
        if not os.path.isdir(base):
            return None
        result = {"run_id": run_id}
        for fname in ["run_metadata.json", "best_per_regime.json"]:
            path = os.path.join(base, fname)
            if os.path.exists(path):
                try:
                    with open(path) as f:
                        result[fname.replace(".json", "")] = json.load(f)
                except Exception:
                    pass
        imp_file = os.path.join(base, "feature_importance.csv")
        if os.path.exists(imp_file):
            try:
                result["feature_importance"] = pd.read_csv(imp_file).to_dict("records")
            except Exception:
                pass
        return result

    # -------- Audit outputs --------
    def list_audit_reports(self) -> List[Dict[str, Any]]:
        base = os.path.join(self.root, "audit_outputs")
        if not os.path.isdir(base):
            return []
        reports = []
        for f in sorted(os.listdir(base), reverse=True):
            if f.endswith(".json"):
                reports.append({"file": f})
        return reports