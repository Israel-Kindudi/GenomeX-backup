"""
Overview — landing page for the SYNTHX dashboard.

Sections:
  Row 1 — System KPIs
  Row 2 — Latest live session snapshot
  Row 3 — Backtest coverage matrix (by strategy × symbol)
  Row 4 — Live session history (last 10)
  Row 5 — Top optimized strategies
  Row 6 — Roadmap pills + quick links
"""

import os
import json
import glob
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from dashboard.utils import (
    load_all_trades,
    load_incomplete_trades,
    load_dna_results,
    load_live_sessions,
    load_open_positions,
    list_backtest_runs,
    backtest_coverage,
)

GREEN = "#00ff88"
BLUE = "#00ccff"
RED = "#ff4444"
AMBER = "#ffaa00"
PURPLE = "#a855f7"


# ============================================================================
# helpers
# ============================================================================
def _kpi(label: str, value: str, color: str = None, sub: str = None):
    style = f'style="color:{color};-webkit-text-fill-color:{color};"' if color else ""
    sub_html = f'<div class="metric-label" style="margin-top:0.3rem;font-size:0.75rem;opacity:0.7">{sub}</div>' if sub else ""
    st.markdown(f"""
    <div class="metric-card">
        <div class="metric-value" {style}>{value}</div>
        <div class="metric-label">{label}</div>
        {sub_html}
    </div>
    """, unsafe_allow_html=True)


def _optimized_strategies_index() -> pd.DataFrame:
    """Lightweight index of optimized_strategies/*_final.json without loading heavy fields."""
    files = glob.glob("optimized_strategies/*_final.json")
    rows = []
    for f in files:
        try:
            with open(f, "r") as fh:
                data = json.load(fh)
            report = data.get("best_report", {}) or {}
            rows.append({
                "file": os.path.basename(f),
                "strategy": data.get("strategy"),
                "symbol": data.get("symbol"),
                "best_fitness": data.get("best_fitness"),
                "sharpe_ratio": report.get("sharpe_ratio"),
                "max_drawdown": report.get("max_drawdown"),
                "total_pnl": report.get("total_pnl"),
                "win_rate": report.get("win_rate"),
                "total_trades": report.get("total_trades"),
            })
        except Exception:
            continue
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values("best_fitness", ascending=False).reset_index(drop=True)


# ============================================================================
# main
# ============================================================================
def show():
    st.markdown('<div class="main-header">📊 Overview</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="hero-subtitle">One-glance system health — DNA, backtests, live sessions, optimization.</div>',
        unsafe_allow_html=True,
    )

    # ---- load everything ----
    trades_df = load_all_trades()
    incomplete_df = load_incomplete_trades()
    dna_data = load_dna_results()
    sessions = load_live_sessions()
    open_positions = load_open_positions()
    bt_runs = list_backtest_runs()
    bt_opt = _optimized_strategies_index()

    # ========================================================================
    # ROW 1 — SYSTEM KPIs
    # ========================================================================
    st.markdown('<div class="sub-header">System Snapshot</div>', unsafe_allow_html=True)

    n_dna = len(dna_data)
    n_runs = len(bt_runs)
    n_trades = len(trades_df)
    n_opt = len(bt_opt)

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        _kpi("🧬 DNA Profiles", f"{n_dna:,}",
             sub=f"{bt_runs['symbol'].nunique() if not bt_runs.empty else 0} symbols tracked" if not bt_runs.empty else None)
    with c2:
        _kpi("📈 Backtest Runs", f"{n_runs:,}",
             sub=f"{bt_runs['total_trades'].sum():,.0f} sim trades" if not bt_runs.empty and 'total_trades' in bt_runs.columns else None)
    with c3:
        _kpi("💳 Live Trades Analyzed", f"{n_trades:,}",
             sub=f"{len(sessions)} sessions" if sessions else None)
    with c4:
        _kpi("🎯 Optimized Strategies", f"{n_opt:,}",
             sub=f"top Sharpe: {bt_opt['sharpe_ratio'].max():.2f}" if not bt_opt.empty and bt_opt['sharpe_ratio'].notna().any() else None)

    # ========================================================================
    # ROW 2 — LATEST LIVE SESSION SNAPSHOT
    # ========================================================================
    st.markdown('<div class="sub-header">Latest Live Session</div>', unsafe_allow_html=True)

    if not sessions:
        st.info("No live sessions found in `live_results/`.")
    else:
        latest = sorted(sessions, key=lambda s: s["session_id"], reverse=True)[0]
        eq_df = latest.get("equity_df", pd.DataFrame())

        if not eq_df.empty:
            balance = eq_df["balance"].iloc[-1] if "balance" in eq_df.columns else None
            equity = eq_df["equity"].iloc[-1] if "equity" in eq_df.columns else None
            peak = eq_df["equity"].cummax().iloc[-1] if "equity" in eq_df.columns else None
            dd = ((equity - peak) / peak * 100) if peak else None

            c1, c2, c3, c4 = st.columns(4)
            with c1: _kpi("Session", latest["session_id"].replace("session_", ""), sub="latest")
            with c2: _kpi("Balance", f"${balance:,.2f}" if balance is not None else "—", color=BLUE)
            with c3: _kpi("Equity", f"${equity:,.2f}" if equity is not None else "—",
                          color=GREEN if equity and balance and equity >= balance else RED)
            with c4: _kpi("Drawdown", f"{dd:.2f}%" if dd is not None else "—",
                          color=RED if dd and dd < -5 else AMBER if dd and dd < -1 else GREEN)

            # Equity curve (small)
            if len(eq_df) > 1:
                fig = go.Figure()
                fig.add_trace(go.Scatter(
                    x=eq_df["timestamp"], y=eq_df["equity"],
                    mode="lines", name="Equity",
                    line=dict(color=GREEN, width=2),
                    fill="tozeroy", fillcolor="rgba(0,255,136,0.08)",
                ))
                if "balance" in eq_df.columns:
                    fig.add_trace(go.Scatter(
                        x=eq_df["timestamp"], y=eq_df["balance"],
                        mode="lines", name="Balance",
                        line=dict(color=BLUE, width=1, dash="dot"),
                    ))
                fig.update_layout(
                    height=220, margin=dict(l=10, r=10, t=10, b=10),
                    xaxis_title="", yaxis_title="",
                    showlegend=True, legend=dict(orientation="h", y=-0.2),
                )
                st.plotly_chart(fig, use_container_width=True)

        # Open positions strip
        if not open_positions.empty:
            n_open = len(open_positions)
            n_symbols = open_positions["symbol"].nunique() if "symbol" in open_positions.columns else 0
            st.caption(f"🔴 {n_open} positions open across {n_symbols} symbols")

    # Data quality
    if not incomplete_df.empty:
        n_null_pnl = int(incomplete_df["pnl"].isna().sum()) if "pnl" in incomplete_df.columns else 0
        n_stale = int((incomplete_df["status"] == "stale").sum()) if "status" in incomplete_df.columns else 0
        if n_null_pnl or n_stale:
            st.warning(
                f"⚠️ **Data quality:** {n_null_pnl} trades missing PnL · {n_stale} stale trades. "
                "See Trade Analytics → Data Quality for details."
            )

    # ========================================================================
    # ROW 3 — BACKTEST COVERAGE MATRIX
    # ========================================================================
    st.markdown('<div class="sub-header">Backtest Coverage</div>', unsafe_allow_html=True)

    coverage = backtest_coverage()
    if coverage.empty:
        st.info("No backtest runs found in `backtest_reports/`.")
    else:
        # Toggle: show top N by sum_pnl or all
        n_strats = coverage["strategy"].nunique()
        n_symbols = coverage["symbol"].nunique()
        st.caption(f"📊 {len(coverage)} (strategy, symbol) combos · {n_strats} strategies · {n_symbols} symbols")

        display = coverage.copy()
        display["avg_win_rate"] = display["avg_win_rate"].round(2)
        display["avg_sharpe"] = display["avg_sharpe"].round(3)
        display["avg_pf"] = display["avg_pf"].round(3)
        display["sum_pnl"] = display["sum_pnl"].round(2)

        st.dataframe(
            display.rename(columns={
                "strategy": "Strategy",
                "symbol": "Symbol",
                "runs": "Runs",
                "total_trades": "Trades",
                "avg_win_rate": "Avg Win %",
                "avg_sharpe": "Avg Sharpe",
                "avg_pf": "Avg PF",
                "sum_pnl": "Sum PnL",
            }).sort_values("Sum PnL", ascending=False),
            use_container_width=True, hide_index=True, height=380,
            column_config={
                "Avg Win %": st.column_config.NumberColumn(format="%.2f"),
                "Avg Sharpe": st.column_config.NumberColumn(format="%.3f"),
                "Avg PF": st.column_config.NumberColumn(format="%.3f"),
                "Sum PnL": st.column_config.NumberColumn(format="%.2f"),
            },
        )

    # ========================================================================
    # ROW 4 — LIVE SESSION HISTORY
    # ========================================================================
    st.markdown('<div class="sub-header">Live Session History</div>', unsafe_allow_html=True)

    if not sessions:
        st.info("No live sessions found.")
    else:
        rows = []
        for s in sorted(sessions, key=lambda x: x["session_id"], reverse=True)[:10]:
            eq = s.get("equity_df", pd.DataFrame())
            te = s.get("trade_events", pd.DataFrame())
            n_trades = len(te) if not te.empty else 0

            if not eq.empty and "equity" in eq.columns:
                start_eq = eq["equity"].iloc[0]
                end_eq = eq["equity"].iloc[-1]
                pnl = end_eq - start_eq if pd.notna(start_eq) and pd.notna(end_eq) else None
                peak = eq["equity"].cummax().iloc[-1]
                dd = (end_eq - peak) / peak * 100 if peak else None
            else:
                pnl, dd = None, None

            rows.append({
                "Session": s["session_id"].replace("session_", ""),
                "Trades": n_trades,
                "Start Eq": round(start_eq, 2) if not eq.empty else None,
                "End Eq": round(end_eq, 2) if not eq.empty else None,
                "PnL": round(pnl, 2) if pnl is not None else None,
                "Max DD %": round(dd, 2) if dd is not None else None,
            })

        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True, height=300)

    # ========================================================================
    # ROW 5 — TOP OPTIMIZED STRATEGIES
    # ========================================================================
    st.markdown('<div class="sub-header">Top Optimized Strategies</div>', unsafe_allow_html=True)

    if bt_opt.empty:
        st.info("No `optimized_strategies/*_final.json` files found.")
    else:
        top = bt_opt.head(5).copy()
        top["sharpe_ratio"] = top["sharpe_ratio"].round(3)
        top["max_drawdown"] = top["max_drawdown"].round(2)
        top["total_pnl"] = top["total_pnl"].round(2)
        top["win_rate"] = top["win_rate"].round(2)
        top["best_fitness"] = top["best_fitness"].round(3)

        st.dataframe(
            top[["strategy", "symbol", "best_fitness", "sharpe_ratio", "win_rate", "max_drawdown", "total_pnl"]]
            .rename(columns={
                "strategy": "Strategy", "symbol": "Symbol",
                "best_fitness": "Fitness", "sharpe_ratio": "Sharpe",
                "win_rate": "Win %", "max_drawdown": "Max DD", "total_pnl": "PnL",
            }),
            use_container_width=True, hide_index=True, height=260,
        )

    # ========================================================================
    # ROW 6 — ROADMAP + QUICK LINKS
    # ========================================================================
    st.markdown('<div class="sub-header">Roadmap Status</div>', unsafe_allow_html=True)

    col1, col2, col3 = st.columns(3)
    with col1:
        st.markdown("""
        <div class="pillar-card" style="border-color:#00ff88">
            <div class="pillar-icon">✅</div>
            <div class="pillar-title">Phase 1 — Foundation</div>
            <div class="pillar-desc">DNA extraction · Backtester · GA optimization · Live engine</div>
        </div>
        """, unsafe_allow_html=True)
    with col2:
        st.markdown("""
        <div class="pillar-card" style="border-color:#ffaa00">
            <div class="pillar-icon">🔧</div>
            <div class="pillar-title">Phase 2 — Robustness</div>
            <div class="pillar-desc">Research DB · Auto-sync · Stale trades · Data versioning</div>
        </div>
        """, unsafe_allow_html=True)
    with col3:
        st.markdown("""
        <div class="pillar-card" style="border-color:#a855f7">
            <div class="pillar-icon">🧠</div>
            <div class="pillar-title">Phase 3 — Intelligence</div>
            <div class="pillar-desc">Per-symbol ML · Regime-aware selection · ML trade filter</div>
        </div>
        """, unsafe_allow_html=True)

    st.markdown("---")
    st.caption("💡 Use the sidebar to explore: **🧬 DNA Analysis** · **💳 Trade Analytics** · **🏛️ GenX Vision**")