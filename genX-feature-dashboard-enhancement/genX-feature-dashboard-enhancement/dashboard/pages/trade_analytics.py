"""
Trade Analytics — unified view over backtest + live trades.
4 tabs: Performance Overview | PnL Analysis | Regime Intelligence | Trade Explorer
"""

import streamlit as st
import pandas as pd
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
from dashboard.utils import load_all_trades, load_open_positions

# ---- palette (matches styling.py) ----
GREEN = "#00ff88"
BLUE = "#00ccff"
RED = "#ff4444"
AMBER = "#ffaa00"
PURPLE = "#a855f7"


# ============================================================================
# helpers
# ============================================================================
def _kpi(label: str, value: str, color: str = None):
    style = f'style="color:{color};-webkit-text-fill-color:{color};"' if color else ""
    st.markdown(f"""
    <div class="metric-card">
        <div class="metric-value" {style}>{value}</div>
        <div class="metric-label">{label}</div>
    </div>
    """, unsafe_allow_html=True)


def _apply_source_filter(df: pd.DataFrame) -> pd.DataFrame:
    src = st.session_state.get('source_filter', 'All')
    if df.empty or 'source' not in df.columns:
        return df
    if src == 'Backtest Only':
        return df[df['source'] == 'backtest']
    if src == 'Live Only':
        return df[df['source'] == 'live']
    return df


def _profit_factor(df: pd.DataFrame) -> float:
    if 'pnl' not in df.columns or df.empty:
        return 0.0
    wins = df.loc[df['pnl'] > 0, 'pnl'].sum()
    losses = -df.loc[df['pnl'] < 0, 'pnl'].sum()
    if losses == 0:
        return float('inf') if wins > 0 else 0.0
    return wins / losses


# ============================================================================
# main
# ============================================================================
def show():
    st.markdown('<div class="main-header">💳 Trade Analytics</div>', unsafe_allow_html=True)
    st.write("🔍 DEBUG: entered show()")           # ← add this

    df_all = load_all_trades()
    st.write(f"🔍 DEBUG: df_all.shape = {df_all.shape}")  # ← add this

    if df_all.empty:
        st.warning("No trades found. Run a backtest or a live session first.")
        st.info("Looking in: `research_data/trades.jsonl` and `live_results/session_*/trades.json`")
        st.stop()

    df = _apply_source_filter(df_all)
    st.write(f"🔍 DEBUG: after filter df.shape = {df.shape}")  # ← add this

    if df.empty:
        st.warning(f"No trades match the current source filter: **{st.session_state.get('source_filter')}**")
        st.stop()


    # ---- header strip ----
    src_label = st.session_state.get('source_filter', 'All')
    sources_present = ", ".join(sorted(df["source"].dropna().unique())) if "source" in df.columns else "unknown"
    st.markdown(
        f'<div class="info-box">Showing <b>{len(df):,}</b> trades &nbsp;•&nbsp; '
        f'Source filter: <b>{src_label}</b> &nbsp;•&nbsp; '
        f'Sources present: <b>{sources_present}</b></div>',
        unsafe_allow_html=True,
    )

    tab1, tab2, tab3, tab4 = st.tabs([
        "📊 Performance Overview",
        "💰 PnL Analysis",
        "🧠 Regime Intelligence",
        "🔍 Trade Explorer",
    ])

    # ========================================================================
    # TAB 1 — PERFORMANCE OVERVIEW
    # ========================================================================
    with tab1:
        total = len(df)
        wins = int(df['is_win'].sum()) if 'is_win' in df.columns else 0
        win_rate = (wins / total * 100) if total else 0
        total_pnl = df['pnl'].sum() if 'pnl' in df.columns else 0
        pf = _profit_factor(df)

        avg_win = df.loc[df['pnl'] > 0, 'pnl'].mean() if 'pnl' in df.columns else 0
        avg_loss = df.loc[df['pnl'] < 0, 'pnl'].mean() if 'pnl' in df.columns else 0
        avg_rr = df['rr_ratio'].mean() if 'rr_ratio' in df.columns else 0

        c1, c2, c3, c4 = st.columns(4)
        with c1: _kpi("Total Trades", f"{total:,}")
        with c2: _kpi("Win Rate", f"{win_rate:.1f}%", GREEN if win_rate >= 50 else RED)
        with c3: _kpi("Total PnL", f"{total_pnl:+.2f}", GREEN if total_pnl >= 0 else RED)
        with c4: _kpi("Profit Factor", f"{pf:.2f}" if pf != float('inf') else "∞",
                       GREEN if pf >= 1.5 else AMBER if pf >= 1 else RED)

        c5, c6, c7, c8 = st.columns(4)
        with c5: _kpi("Avg Win", f"{avg_win:+.2f}", GREEN if avg_win > 0 else None)
        with c6: _kpi("Avg Loss", f"{avg_loss:+.2f}", RED if avg_loss < 0 else None)
        with c7: _kpi("Avg R:R", f"{avg_rr:.2f}" if pd.notna(avg_rr) else "—")
        with c8:
            avg_dur = df['holding_minutes'].mean() if 'holding_minutes' in df.columns else None
            _kpi("Avg Hold (min)", f"{avg_dur:.1f}" if pd.notna(avg_dur) else "—")

        st.markdown('<div class="sub-header">Cumulative PnL</div>', unsafe_allow_html=True)
        if 'entry_time' in df.columns and 'pnl' in df.columns:
            plot_df = df.dropna(subset=['entry_time']).sort_values('entry_time').copy()
            plot_df['cum_pnl'] = plot_df['pnl'].cumsum()

            fig = go.Figure()
            if 'source' in plot_df.columns and plot_df['source'].nunique() > 1:
                for src, grp in plot_df.groupby('source'):
                    fig.add_trace(go.Scatter(
                        x=grp['entry_time'], y=grp['pnl'].cumsum(),
                        mode='lines', name=src.capitalize(),
                        line=dict(width=2),
                    ))
            else:
                fig.add_trace(go.Scatter(
                    x=plot_df['entry_time'], y=plot_df['cum_pnl'],
                    mode='lines', name='Cumulative PnL',
                    line=dict(color=GREEN, width=2),
                    fill='tozeroy', fillcolor='rgba(0,255,136,0.1)',
                ))
            fig.add_hline(y=0, line_dash="dash", line_color="#666")
            fig.update_layout(
                height=380, margin=dict(l=20, r=20, t=20, b=20),
                xaxis_title="Time", yaxis_title="Cumulative PnL",
                hovermode='x unified',
            )
            st.plotly_chart(fig, use_container_width=True)

        # Win / loss counts
        st.markdown('<div class="sub-header">Outcome Split</div>', unsafe_allow_html=True)
        if 'is_win' in df.columns:
            colA, colB = st.columns([1, 2])
            with colA:
                pie_df = pd.DataFrame({
                    'outcome': ['Wins', 'Losses'],
                    'count': [wins, total - wins],
                })
                fig = px.pie(pie_df, names='outcome', values='count',
                             color='outcome',
                             color_discrete_map={'Wins': GREEN, 'Losses': RED},
                             hole=0.55)
                fig.update_layout(height=300, margin=dict(l=10, r=10, t=10, b=10),
                                  showlegend=True)
                st.plotly_chart(fig, use_container_width=True)
            with colB:
                if 'close_reason' in df.columns and df['close_reason'].notna().any():
                    cr = df['close_reason'].value_counts().reset_index()
                    cr.columns = ['reason', 'count']
                    fig = px.bar(cr, x='count', y='reason', orientation='h',
                                 color='count', color_continuous_scale='Viridis')
                    fig.update_layout(height=300, margin=dict(l=10, r=10, t=10, b=10),
                                      yaxis_title="", xaxis_title="Trades",
                                      coloraxis_showscale=False)
                    st.plotly_chart(fig, use_container_width=True)
                else:
                    st.info("No `close_reason` data available yet.")

    # ========================================================================
    # TAB 2 — PnL ANALYSIS
    # ========================================================================
    with tab2:
        if 'pnl' not in df.columns:
            st.warning("No `pnl` column found.")
            st.stop()

        # Histogram
        st.markdown('<div class="sub-header">Per-Trade PnL Distribution</div>', unsafe_allow_html=True)
        colors = [GREEN if p > 0 else RED for p in df['pnl']]
        fig = go.Figure(go.Histogram(
            x=df['pnl'], marker_color=colors, nbinsx=40, opacity=0.85,
        ))
        fig.add_vline(x=0, line_dash="dash", line_color="#888")
        fig.update_layout(height=320, margin=dict(l=20, r=20, t=20, b=20),
                          xaxis_title="PnL", yaxis_title="Count", bargap=0.05)
        st.plotly_chart(fig, use_container_width=True)

        # Group bars
        colA, colB = st.columns(2)
        with colA:
            st.markdown('<div class="sub-header">PnL by Symbol</div>', unsafe_allow_html=True)
            if 'symbol' in df.columns:
                by_sym = df.groupby('symbol')['pnl'].agg(['sum', 'count']).reset_index()
                by_sym = by_sym.sort_values('sum', ascending=True)
                colors = [GREEN if s > 0 else RED for s in by_sym['sum']]
                fig = go.Figure(go.Bar(
                    x=by_sym['sum'], y=by_sym['symbol'], orientation='h',
                    marker_color=colors,
                    text=[f"{s:+.1f} (n={n})" for s, n in zip(by_sym['sum'], by_sym['count'])],
                    textposition='auto',
                ))
                fig.update_layout(height=400, margin=dict(l=10, r=10, t=10, b=10),
                                  xaxis_title="Total PnL", yaxis_title="", showlegend=False)
                st.plotly_chart(fig, use_container_width=True)

        with colB:
            st.markdown('<div class="sub-header">PnL by Strategy</div>', unsafe_allow_html=True)
            if 'strategy' in df.columns:
                by_strat = df.groupby('strategy')['pnl'].agg(['sum', 'count']).reset_index()
                by_strat = by_strat.sort_values('sum', ascending=True)
                colors = [GREEN if s > 0 else RED for s in by_strat['sum']]
                fig = go.Figure(go.Bar(
                    x=by_strat['sum'], y=by_strat['strategy'], orientation='h',
                    marker_color=colors,
                    text=[f"{s:+.1f} (n={n})" for s, n in zip(by_strat['sum'], by_strat['count'])],
                    textposition='auto',
                ))
                fig.update_layout(height=400, margin=dict(l=10, r=10, t=10, b=10),
                                  xaxis_title="Total PnL", yaxis_title="", showlegend=False)
                st.plotly_chart(fig, use_container_width=True)

        # PnL by hour
        st.markdown('<div class="sub-header">PnL by Hour of Day</div>', unsafe_allow_html=True)
        if 'hour' in df.columns and df['hour'].notna().any():
            by_hour = df.groupby('hour')['pnl'].agg(['sum', 'count', 'mean']).reset_index()
            colors = [GREEN if s > 0 else RED for s in by_hour['sum']]
            fig = go.Figure(go.Bar(
                x=by_hour['hour'], y=by_hour['sum'],
                marker_color=colors,
                text=[f"n={n}" for n in by_hour['count']],
                textposition='outside',
            ))
            fig.update_layout(height=300, margin=dict(l=10, r=10, t=20, b=10),
                              xaxis_title="Hour (entry)", yaxis_title="Total PnL",
                              xaxis=dict(dtick=1))
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("No entry_time data available for hour-of-day analysis.")

    # ========================================================================
    # TAB 3 — REGIME INTELLIGENCE
    # ========================================================================
    with tab3:
        if 'regime' not in df.columns or df['regime'].isna().all():
            st.warning("No `regime` data available. Backtest trades may not carry regime labels.")
            st.info("Regime analysis requires trades where `regime` was logged at entry (live trades do this).")
            st.stop()

        reg_df = df.dropna(subset=['regime']).copy()
        if reg_df.empty:
            st.warning("All trades have null regime values.")
            st.stop()

        st.markdown(
            f'<div class="info-box">Analyzing <b>{len(reg_df)}</b> trades with regime labels across '
            f'<b>{reg_df["regime"].nunique()}</b> regimes.</div>',
            unsafe_allow_html=True,
        )

        # Win-rate matrix
        st.markdown('<div class="sub-header">Win Rate: Strategy × Regime</div>', unsafe_allow_html=True)
        if 'strategy' in reg_df.columns and 'is_win' in reg_df.columns:
            wr = reg_df.pivot_table(
                index='strategy', columns='regime',
                values='is_win', aggfunc='mean',
            ) * 100
            counts = reg_df.pivot_table(
                index='strategy', columns='regime',
                values='is_win', aggfunc='count',
            )
            if not wr.empty:
                text = np.where(
                    counts.fillna(0).values >= 5,
                    np.round(wr.values, 0).astype(str) + "%",
                    "n<5",
                )
                fig = go.Figure(go.Heatmap(
                    z=wr.values, x=wr.columns, y=wr.index,
                    colorscale='RdYlGn', zmid=50, zmin=0, zmax=100,
                    text=text, texttemplate="%{text}", textfont={"size": 11},
                    colorbar=dict(title="Win %"),
                ))
                fig.update_layout(height=max(300, len(wr.index) * 40),
                                  margin=dict(l=10, r=10, t=20, b=10),
                                  xaxis_title="Regime", yaxis_title="Strategy")
                st.plotly_chart(fig, use_container_width=True)

        # PnL matrix
        st.markdown('<div class="sub-header">Total PnL: Strategy × Regime</div>', unsafe_allow_html=True)
        if 'strategy' in reg_df.columns and 'pnl' in reg_df.columns:
            pnl_m = reg_df.pivot_table(
                index='strategy', columns='regime',
                values='pnl', aggfunc='sum',
            )
            if not pnl_m.empty:
                fig = go.Figure(go.Heatmap(
                    z=pnl_m.values, x=pnl_m.columns, y=pnl_m.index,
                    colorscale='RdYlGn', zmid=0,
                    text=np.round(pnl_m.values, 1),
                    texttemplate="%{text}", textfont={"size": 11},
                    colorbar=dict(title="PnL"),
                ))
                fig.update_layout(height=max(300, len(pnl_m.index) * 40),
                                  margin=dict(l=10, r=10, t=20, b=10),
                                  xaxis_title="Regime", yaxis_title="Strategy")
                st.plotly_chart(fig, use_container_width=True)

        # Actionable flags
        st.markdown('<div class="sub-header">⚠️ Underperforming Combos (n ≥ 5, win rate < 45%)</div>', unsafe_allow_html=True)
        if 'strategy' in reg_df.columns and 'is_win' in reg_df.columns:
            grouped = reg_df.groupby(['strategy', 'regime']).agg(
                n=('is_win', 'count'),
                win_rate=('is_win', 'mean'),
                total_pnl=('pnl', 'sum') if 'pnl' in reg_df.columns else ('is_win', 'sum'),
            ).reset_index()
            flagged = grouped[(grouped['n'] >= 5) & (grouped['win_rate'] < 0.45)].sort_values('win_rate')
            if flagged.empty:
                st.success("No underperforming combos detected at current sample size.")
            else:
                flagged_display = flagged.copy()
                flagged_display['win_rate'] = (flagged_display['win_rate'] * 100).round(1).astype(str) + "%"
                st.dataframe(
                    flagged_display[['strategy', 'regime', 'n', 'win_rate', 'total_pnl']],
                    use_container_width=True, hide_index=True,
                )
                st.caption("➡️ These are prime candidates for `use_ml_filter` gating in the live engine.")

    # ========================================================================
    # TAB 4 — TRADE EXPLORER
    # ========================================================================
    with tab4:
        st.markdown('<div class="sub-header">Closed Trades</div>', unsafe_allow_html=True)

        # Filters
        c1, c2, c3 = st.columns(3)
        with c1:
            sym_filter = st.multiselect(
                "Symbol", sorted(df['symbol'].dropna().unique()) if 'symbol' in df.columns else []
            )
        with c2:
            strat_filter = st.multiselect(
                "Strategy", sorted(df['strategy'].dropna().unique()) if 'strategy' in df.columns else []
            )
        with c3:
            regime_filter = st.multiselect(
                "Regime", sorted(df['regime'].dropna().unique()) if 'regime' in df.columns else []
            )

        view = df.copy()
        if sym_filter and 'symbol' in view.columns:
            view = view[view['symbol'].isin(sym_filter)]
        if strat_filter and 'strategy' in view.columns:
            view = view[view['strategy'].isin(strat_filter)]
        if regime_filter and 'regime' in view.columns:
            view = view[view['regime'].isin(regime_filter)]

        # Column picker
        preferred_cols = [
            'entry_time', 'exit_time', 'symbol', 'strategy', 'direction', 'regime',
            'entry_price', 'exit_price', 'lot', 'sl', 'tp',
            'pnl', 'pnl_per_lot', 'holding_minutes', 'rr_ratio',
            'close_reason', 'status', 'source', 'ticket',
        ]
        cols = [c for c in preferred_cols if c in view.columns]
        st.dataframe(
            view[cols].sort_values('entry_time', ascending=False) if 'entry_time' in cols else view[cols],
            use_container_width=True, hide_index=True,
            column_config={
                'entry_time': st.column_config.DatetimeColumn("Entry", format="YYYY-MM-DD HH:mm"),
                'exit_time': st.column_config.DatetimeColumn("Exit", format="YYYY-MM-DD HH:mm"),
                'pnl': st.column_config.NumberColumn("PnL", format="%.2f"),
                'pnl_per_lot': st.column_config.NumberColumn("PnL/Lot", format="%.2f"),
                'holding_minutes': st.column_config.NumberColumn("Hold (min)", format="%.1f"),
                'rr_ratio': st.column_config.NumberColumn("R:R", format="%.2f"),
                'lot': st.column_config.NumberColumn("Lot", format="%.2f"),
            },
        )

        # CSV download
        csv = view[cols].to_csv(index=False).encode('utf-8')
        st.download_button(
            "⬇️ Download filtered trades (CSV)",
            data=csv,
            file_name=f"trades_{pd.Timestamp.now().strftime('%Y%m%d_%H%M')}.csv",
            mime='text/csv',
        )

        # ---- Live open positions overlay ----
        st.markdown('<div class="sub-header">🔴 Live Open Positions</div>', unsafe_allow_html=True)
        open_df = load_open_positions()
        if open_df.empty:
            st.info("No open positions snapshot found (`live_results/session_*/open_positions.json`).")
        else:
            display_cols = [c for c in [
                'ticket', 'strategy', 'symbol', 'action', 'regime',
                'entry_price', 'sl', 'initial_sl', 'tp', 'lot', 'entry_time', 'status',
            ] if c in open_df.columns]
            st.dataframe(
                open_df[display_cols], use_container_width=True, hide_index=True,
                column_config={
                    'entry_time': st.column_config.DatetimeColumn("Opened", format="YYYY-MM-DD HH:mm"),
                    'entry_price': st.column_config.NumberColumn("Entry", format="%.4f"),
                    'sl': st.column_config.NumberColumn("SL", format="%.4f"),
                    'initial_sl': st.column_config.NumberColumn("Initial SL", format="%.4f"),
                    'tp': st.column_config.NumberColumn("TP", format="%.4f"),
                    'lot': st.column_config.NumberColumn("Lot", format="%.2f"),
                },
            )
            n_symbols = open_df['symbol'].nunique() if 'symbol' in open_df.columns else '?'
            st.caption(f"📊 {len(open_df)} positions currently open across {n_symbols} symbols.")