"""
Analyze live_trades_analysis.csv to extract real costs and real PnL.

Outputs:
- per-strategy summary (trades, win rate, avg win, avg loss, total pnl)
- per-symbol summary
- slippage estimate: exit_price vs. sl/tp
- holding time distribution
- written to backtest_reports/experiments/live_trade_summary.csv
"""

from pathlib import Path
import numpy as np
import pandas as pd

SRC = Path("live_trades_analysis.csv")
OUT_DIR = Path("backtest_reports/experiments")
OUT_DIR.mkdir(parents=True, exist_ok=True)

def load():
    df = pd.read_csv(SRC)
    df["entry_time"] = pd.to_datetime(df["entry_time"], errors="coerce")
    df["exit_time"] = pd.to_datetime(df["exit_time"], errors="coerce")
    df["hold_seconds"] = (df["exit_time"] - df["entry_time"]).dt.total_seconds()
    df["hold_minutes"] = df["hold_seconds"] / 60.0
    df["pnl"] = pd.to_numeric(df["pnl"], errors="coerce")
    df["entry_price"] = pd.to_numeric(df["entry_price"], errors="coerce")
    df["exit_price"] = pd.to_numeric(df["exit_price"], errors="coerce")
    df["sl"] = pd.to_numeric(df["sl"], errors="coerce")
    df["tp"] = pd.to_numeric(df["tp"], errors="coerce")
    df["lot"] = pd.to_numeric(df["lot"], errors="coerce")
    return df

def per_strategy(df):
    g = df.groupby("strategy")
    out = pd.DataFrame({
        "trades": g.size(),
        "wins": g["pnl"].apply(lambda s: (s > 0).sum()),
        "losses": g["pnl"].apply(lambda s: (s < 0).sum()),
        "win_rate": g["pnl"].apply(lambda s: (s > 0).mean()),
        "avg_win": g["pnl"].apply(lambda s: s[s > 0].mean()),
        "avg_loss": g["pnl"].apply(lambda s: s[s < 0].mean()),
        "total_pnl": g["pnl"].sum(),
        "median_hold_min": g["hold_minutes"].median(),
    }).sort_values("total_pnl", ascending=False)
    return out

def per_symbol(df):
    g = df.groupby("symbol")
    out = pd.DataFrame({
        "trades": g.size(),
        "win_rate": g["pnl"].apply(lambda s: (s > 0).mean()),
        "total_pnl": g["pnl"].sum(),
        "avg_pnl": g["pnl"].mean(),
        "median_hold_min": g["hold_minutes"].median(),
    }).sort_values("total_pnl", ascending=False)
    return out

def slippage(df):
    """
    For each closed trade, compare exit_price against the level it should have hit.

    If close_reason mentions SL, exit_price should equal sl.
    If close_reason mentions TP, exit_price should equal tp.
    Otherwise skip.
    """
    d = df.copy()
    d = d[d["close_reason"].astype(str).str.len() > 0]
    d["slip"] = np.nan

    is_sl = d["close_reason"].str.contains("SL", case=False, na=False)
    is_tp = d["close_reason"].str.contains("TP", case=False, na=False)

    d.loc[is_sl, "slip"] = d.loc[is_sl, "exit_price"] - d.loc[is_sl, "sl"]
    d.loc[is_tp, "slip"] = d.loc[is_tp, "exit_price"] - d.loc[is_tp, "tp"]

    # For SELL, a favorable slip is negative; for BUY, favorable slip is positive.
    # Normalize: sign of slip in the direction of loss.
    d["slip_signed"] = np.where(d["action"].str.upper() == "SELL", d["slip"], -d["slip"])

    s = d["slip_signed"].dropna()
    if len(s) == 0:
        return {"n": 0}
    return {
        "n": int(len(s)),
        "mean": float(s.mean()),
        "median": float(s.median()),
        "std": float(s.std()),
        "p05": float(s.quantile(0.05)),
        "p95": float(s.quantile(0.95)),
    }

def main():
    df = load()
    print(f"Loaded {len(df)} trades from {SRC}")
    print(f"Date range: {df['entry_time'].min()} -> {df['entry_time'].max()}")
    print(f"Symbols: {sorted(df['symbol'].dropna().unique())}")
    print()

    ps = per_strategy(df)
    print("=== Per strategy ===")
    print(ps.to_string())
    print()

    sy = per_symbol(df)
    print("=== Per symbol ===")
    print(sy.to_string())
    print()

    sl = slippage(df)
    print("=== Slippage (in price units, signed so positive = worse for us) ===")
    print(sl)
    print()

    ps.to_csv(OUT_DIR / "live_per_strategy.csv")
    sy.to_csv(OUT_DIR / "live_per_symbol.csv")
    df.to_csv(OUT_DIR / "live_trades_enriched.csv", index=False)

    print(f"Wrote {OUT_DIR / 'live_per_strategy.csv'}")
    print(f"Wrote {OUT_DIR / 'live_per_symbol.csv'}")
    print(f"Wrote {OUT_DIR / 'live_trades_enriched.csv'}")

if __name__ == "__main__":
    main()