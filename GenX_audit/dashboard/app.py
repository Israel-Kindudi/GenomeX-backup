"""
GenX Quant Firm Research Dashboard.
Interactive progress tracker with time tracking, comments, and journal.
"""

import sys
import os
import json
from pathlib import Path
from datetime import datetime

import streamlit as st
import pandas as pd
import plotly.graph_objects as go

# Add project root
project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from dashboard.roadmap import LEVELS, KPI_TARGETS, PHASES
from dashboard.state import (
    load_progress, save_progress,
    start_item, complete_item, uncomplete_item,
    set_item_comment, get_item, item_duration,
    add_note, delete_note,
    format_duration, total_time_on_roadmap,
)

st.set_page_config(
    page_title="GenX Quant Firm Dashboard",
    page_icon="🧬",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown("""
<style>
    .main-header {
        font-size: 2.5rem;
        font-weight: 700;
        background: linear-gradient(90deg, #00ff88, #00ccff, #a855f7);
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
        background-clip: text;
    }
    .sub-header {
        font-size: 1.6rem;
        font-weight: 600;
        color: #00ccff;
        margin-top: 1.5rem;
        margin-bottom: 0.8rem;
        border-bottom: 2px solid #2d3748;
        padding-bottom: 0.3rem;
    }
    .metric-card {
        background: #1a1a2e;
        padding: 1.2rem;
        border-radius: 12px;
        border: 1px solid #2d3748;
        text-align: center;
    }
    .metric-value {
        font-size: 1.8rem;
        font-weight: 700;
        color: #00ff88;
    }
    .metric-label {
        font-size: 0.85rem;
        color: #a0aec0;
        margin-top: 0.2rem;
    }
    .level-card {
        background: #1a1a2e;
        padding: 1rem;
        border-radius: 12px;
        border-left: 4px solid;
        margin: 0.5rem 0;
    }
    .progress-text {
        font-size: 0.9rem;
        color: #a0aec0;
    }
</style>
""", unsafe_allow_html=True)

# ============================================================================
# STATE
# ============================================================================
progress = load_progress()


def is_done(item_id):
    return progress['items'].get(item_id, {}).get('done', False)


def get_kpi(key):
    return progress['kpis'].get(key, {}).get('current', None)


def set_kpi(key, value):
    if key not in progress['kpis']:
        progress['kpis'][key] = {}
    progress['kpis'][key]['current'] = value
    progress['kpis'][key]['updated'] = datetime.now().isoformat()
    save_progress(progress)


# ============================================================================
# HEADER
# ============================================================================
st.markdown('<div class="main-header">🧬 GenX Quant Firm – Research Dashboard</div>',
            unsafe_allow_html=True)
st.markdown(
    '<div class="progress-text">'
    'Role: <b>Chief Executive System & Intelligence Researcher</b> · '
    'Mission: Determine whether GenX works, why, and how to improve it.'
    '</div>',
    unsafe_allow_html=True
)

# ============================================================================
# KPI ROW
# ============================================================================
st.markdown('<div class="sub-header">📊 Key Performance Indicators</div>',
            unsafe_allow_html=True)

cols = st.columns(len(KPI_TARGETS))
for col, (key, kpi) in zip(cols, KPI_TARGETS.items()):
    current = get_kpi(key)
    target = kpi['target']
    inverse = kpi.get('inverse', False)
    with col:
        if current is not None:
            good = current <= target if inverse else current >= target
            color = "#00ff88" if good else "#ff4b4b"
            value_str = f"{current:.1f}{kpi['unit']}"
        else:
            color = "#a0aec0"
            value_str = "—"
        st.markdown(f"""
        <div class="metric-card">
            <div class="metric-value" style="color:{color}">{value_str}</div>
            <div class="metric-label">{kpi['label']}</div>
            <div class="metric-label" style="font-size:0.75rem">Target: {target}{kpi['unit']}</div>
        </div>
        """, unsafe_allow_html=True)

# ============================================================================
# TABS
# ============================================================================
tab_roadmap, tab_kpis, tab_time, tab_phases, tab_journal = st.tabs([
    "🗺️ Roadmap",
    "🎯 KPI Input",
    "⏱️ Time Tracker",
    "📅 Weekly Plan",
    "📝 Journal",
])

# ============================================================================
# TAB 1: ROADMAP
# ============================================================================
with tab_roadmap:
    st.markdown("### 📈 Overall Progress")

    level_progress = {}
    total_items = 0
    total_done = 0
    for level_num, level in LEVELS.items():
        items = level['items']
        done = sum(1 for i in items if is_done(i['id']))
        level_progress[level_num] = (done, len(items))
        total_items += len(items)
        total_done += done

    overall_pct = (total_done / total_items * 100) if total_items else 0
    st.progress(overall_pct / 100.0,
                text=f"**Overall: {total_done}/{total_items} items done ({overall_pct:.0f}%)**")

    level_labels = [f"L{l}" for l in level_progress.keys()]
    level_pct = [(d / t * 100) if t else 0 for (d, t) in level_progress.values()]

    fig = go.Figure(go.Bar(
        x=level_labels, y=level_pct,
        marker_color=[LEVELS[l]['color'] for l in level_progress.keys()],
        text=[f"{p:.0f}%" for p in level_pct], textposition='auto',
    ))
    fig.update_layout(
        title="Completion by Level",
        yaxis=dict(title="% Complete", range=[0, 100]),
        height=280,
        margin=dict(t=40, b=20, l=20, r=20),
        showlegend=False,
    )
    st.plotly_chart(fig, use_container_width=True)
    st.markdown("---")

    for level_num, level in LEVELS.items():
        done, total = level_progress[level_num]
        pct = (done / total * 100) if total else 0
        st.markdown(
            f"<div class='level-card' style='border-left-color:{level['color']}'>"
            f"<h3 style='margin:0'>{level['icon']} {level['name']}</h3>"
            f"<p style='margin:0.3rem 0; color:#a0aec0'>{level['description']}</p>"
            f"<p style='margin:0.3rem 0'><b>{done}/{total}</b> done ({pct:.0f}%)</p>"
            f"</div>",
            unsafe_allow_html=True
        )

        with st.expander(f"View items ({total})", expanded=False):
            for item in level['items']:
                item_state = get_item(progress, item['id'])
                is_item_done = item_state.get('done', False)
                is_started = bool(item_state.get('started_at')) and not is_item_done
                duration = item_duration(item_state)
                est_min = item.get('estimated_minutes', 60)

                st.markdown(f"**{item['title']}**")

                c1, c2, c3, c4 = st.columns([2, 1, 1, 1])

                with c1:
                    if is_item_done:
                        st.success(f"✅ Done — {format_duration(duration)}")
                    elif is_started:
                        st.info(f"⏱️ In progress — {format_duration(duration)}")
                    else:
                        st.caption(f"⬜ Not started — est. {est_min}m")

                with c2:
                    if not is_item_done and not is_started:
                        if st.button("▶ Start", key=f"start_{item['id']}"):
                            start_item(progress, item['id'])
                            save_progress(progress)
                            st.rerun()

                with c3:
                    if is_started:
                        if st.button("✅ Done", key=f"done_{item['id']}"):
                            complete_item(progress, item['id'])
                            save_progress(progress)
                            st.rerun()
                    elif is_item_done:
                        if st.button("↩ Undo", key=f"undo_{item['id']}"):
                            uncomplete_item(progress, item['id'])
                            save_progress(progress)
                            st.rerun()

                with c4:
                    if not is_item_done and not is_started:
                        if st.button("✅ Mark done", key=f"quick_{item['id']}"):
                            complete_item(progress, item['id'])
                            save_progress(progress)
                            st.rerun()

                st.caption(item['description'])
                st.caption(f"🎯 Metric: {item['metric']}")

                comment_key = f"comment_{item['id']}"
                existing_comment = item_state.get('comment', '')
                new_comment = st.text_area(
                    "📝 Personal notes",
                    value=existing_comment,
                    key=comment_key,
                    height=70,
                    label_visibility="visible",
                )
                if new_comment != existing_comment:
                    if st.button("💾 Save comment", key=f"savecomment_{item['id']}"):
                        set_item_comment(progress, item['id'], new_comment)
                        save_progress(progress)
                        st.success("Saved")
                        st.rerun()

                st.divider()

# ============================================================================
# TAB 2: KPI INPUT
# ============================================================================
with tab_kpis:
    st.markdown("### 🎯 Update KPIs")
    st.caption("Manually enter the current measured value for each KPI.")

    for key, kpi in KPI_TARGETS.items():
        c1, c2, c3 = st.columns([2, 1, 1])
        with c1:
            st.markdown(f"**{kpi['label']}**")
            st.caption(f"Target: {kpi['target']}{kpi['unit']}")
        with c2:
            current = get_kpi(key)
            value = st.number_input(
                "Value",
                value=float(current) if current is not None else 0.0,
                key=f"kpi_input_{key}",
                label_visibility="collapsed",
            )
        with c3:
            if st.button("Update", key=f"kpi_btn_{key}"):
                set_kpi(key, value)
                st.success(f"Updated {kpi['label']}")
                st.rerun()

    st.markdown("---")
    st.markdown("### 🧪 Auto-Measured KPIs (from research DB)")

    if st.button("🔄 Compute from research DB"):
        try:
            research_path = Path("research_data/trades.jsonl")
            if not research_path.exists():
                genx_root = progress.get('genx_root', '')
                if genx_root:
                    research_path = Path(genx_root) / "research_data" / "trades.jsonl"

            if research_path.exists():
                trades = []
                with open(research_path) as f:
                    for line in f:
                        try:
                            trades.append(json.loads(line))
                        except:
                            continue
                df = pd.DataFrame(trades)
                closed = df[df['pnl'].notna()] if 'pnl' in df.columns else pd.DataFrame()
                if not closed.empty:
                    set_kpi('live_win_rate', round((closed['pnl'] > 0).mean() * 100, 2))
                    set_kpi('closed_trades', len(closed))
                    set_kpi('symbols_covered', closed['symbol'].nunique())
                    st.success(f"Computed from {len(closed):,} closed trades")
                    st.rerun()
                else:
                    st.warning("No closed trades found")
            else:
                st.error(f"Research DB not found at {research_path}")
        except Exception as e:
            st.error(f"Error: {e}")

# ============================================================================
# TAB 3: TIME TRACKER
# ============================================================================
with tab_time:
    st.markdown("### ⏱️ Time Tracking")

    total_time = total_time_on_roadmap(progress)
    items_done = sum(1 for i in progress['items'].values() if i.get('done'))
    items_started = sum(1 for i in progress['items'].values()
                        if i.get('started_at') and not i.get('done'))

    total_est, total_actual = 0, 0
    for level in LEVELS.values():
        for item in level['items']:
            est = item.get('estimated_minutes', 0) * 60
            item_state = get_item(progress, item['id'])
            actual = item_state.get('duration_seconds', 0) or 0
            if item_state.get('done'):
                total_est += est
                total_actual += actual

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total time spent", format_duration(total_time))
    c2.metric("Items done", items_done)
    c3.metric("Items in progress", items_started)
    delta = (total_actual - total_est) if total_est else None
    c4.metric("Est. vs actual",
              f"{format_duration(total_actual)} / {format_duration(total_est)}",
              delta=f"{delta:+d}s" if delta is not None else None)

    st.markdown("---")

    rows = []
    for level_num, level in LEVELS.items():
        for item in level['items']:
            item_state = get_item(progress, item['id'])
            duration = item_state.get('duration_seconds')
            rows.append({
                "Level": f"L{level_num}",
                "Item": item['title'],
                "Status": "✅ Done" if item_state.get('done') else
                          ("⏱️ In progress" if item_state.get('started_at') else "⬜ Not started"),
                "Estimated": f"{item.get('estimated_minutes', 0)}m",
                "Actual": format_duration(duration),
                "Started": item_state.get('started_at', '')[:16] if item_state.get('started_at') else "",
                "Completed": item_state.get('completed_at', '')[:16] if item_state.get('completed_at') else "",
            })
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

# ============================================================================
# TAB 4: WEEKLY PLAN
# ============================================================================
with tab_phases:
    st.markdown("### 📅 4-Week Sprint Plan")
    for phase in PHASES:
        c1, c2 = st.columns([1, 3])
        with c1:
            st.markdown(f"**{phase['week']}**")
            st.markdown(f"### {phase['title']}")
        with c2:
            for task in phase['tasks']:
                st.markdown(f"- {task}")

# ============================================================================
# TAB 5: JOURNAL
# ============================================================================
with tab_journal:
    st.markdown("### 📝 Research Journal")
    st.caption("Record findings, hypotheses, results, and reflections.")

    category_filter = st.selectbox(
        "Filter by category",
        ["All", "general", "finding", "hypothesis", "result", "reflection", "todo"],
    )

    notes = progress.get('notes', {})
    filtered_notes = {
        ts: n for ts, n in notes.items()
        if category_filter == "All" or n.get('category', 'general') == category_filter
    }

    if not filtered_notes:
        st.info("No notes yet. Add your first one below.")
    else:
        for ts, note in sorted(filtered_notes.items(), reverse=True):
            with st.container(border=True):
                c1, c2 = st.columns([5, 1])
                with c1:
                    cat = note.get('category', 'general')
                    st.markdown(f"**[{ts[:16]}]** · *{cat}*")
                    st.markdown(note['text'])
                    if note.get('tags'):
                        st.caption("Tags: " + ", ".join(f"`{t}`" for t in note['tags']))
                with c2:
                    if st.button("🗑️", key=f"delnote_{ts}"):
                        delete_note(progress, ts)
                        save_progress(progress)
                        st.rerun()

    st.markdown("---")

    with st.form("add_note_form", clear_on_submit=True):
        st.markdown("#### ➕ Add Note")
        note_text = st.text_area("Note", height=100,
                                 placeholder="Write your observation, finding, or hypothesis here…")
        c1, c2 = st.columns(2)
        with c1:
            category = st.selectbox("Category",
                                    ["general", "finding", "hypothesis", "result", "reflection", "todo"])
        with c2:
            tags = st.text_input("Tags (comma-separated)",
                                 placeholder="risk, EURUSD, regime")

        submitted = st.form_submit_button("💾 Save Note")
        if submitted and note_text.strip():
            tag_list = [t.strip() for t in tags.split(",") if t.strip()]
            add_note(progress, note_text, tags=tag_list, category=category)
            save_progress(progress)
            st.success("Note saved")
            st.rerun()

# ============================================================================
# SIDEBAR
# ============================================================================
with st.sidebar:
    st.markdown("### 🧬 GenX Quant Firm")
    st.markdown("---")

    st.markdown("#### Progress")
    st.metric("Roadmap Items", f"{total_done}/{total_items}")
    st.metric("Overall", f"{overall_pct:.0f}%")

    # Time summary
    total_time = total_time_on_roadmap(progress)
    st.metric("Time Spent", format_duration(total_time))

    st.markdown("---")
    st.markdown("#### 🔧 Quick Actions")

    if st.button("📊 Dataset Overview"):
        st.info("Run in terminal:\n```\npython analysis/dataset_overview.py\n```")

    if st.button("🛡️ Run Audit"):
        st.info("Run in terminal:\n```\npython -m audit.cli --format tui\n```")

    st.markdown("---")

    if st.button("🔄 Reset Progress"):
        st.session_state.confirm_reset = True

    if st.session_state.get("confirm_reset", False):
        st.warning("⚠️ This deletes all progress. Are you sure?")
        c1, c2 = st.columns(2)
        with c1:
            if st.button("✅ Yes, reset", key="confirm_reset_yes"):
                from dashboard.state import _default_state
                save_progress(_default_state())
                st.session_state.confirm_reset = False
                st.success("Progress reset")
                st.rerun()
        with c2:
            if st.button("❌ Cancel", key="confirm_reset_no"):
                st.session_state.confirm_reset = False
                st.rerun()

    st.markdown("---")
    st.caption(f"Last saved: {datetime.now().strftime('%H:%M:%S')}")