import streamlit as st
import pandas as pd
import json
import os
import glob


# ============================================================================
# DNA RESULTS
# ============================================================================
@st.cache_data(ttl=60)
def load_dna_results():
    dna_files = glob.glob("dna_results/*_DNA.json")
    results = {}
    for file in dna_files:
        try:
            with open(file, 'r') as f:
                data = json.load(f)
            basename = os.path.basename(file)
            name = basename.replace('_DNA.json', '')
            if '_PERIOD_' in name:
                parts = name.split('_PERIOD_')
                symbol = parts[0].strip()
                rest = parts[1]
                if '_data_' in rest:
                    timeframe = rest.split('_data_')[0].strip()
                else:
                    timeframe = rest.strip()
            else:
                symbol = data.get('symbol', '')
                timeframe = data.get('timeframe', '')
            key = f"{symbol}_{timeframe}"
            results[key] = data
            data['_normalised_symbol'] = symbol
            data['_normalised_timeframe'] = timeframe
        except Exception:
            continue
    return results


# ============================================================================
# ALL TRADES
# ============================================================================
@st.cache_data(ttl=60)
def load_all_trades(include_incomplete: bool = False):
    """
    Merges backtest + live trades into one DataFrame.

    - Respects engine-written 'source' tag
    - Filters out 'status == open' rows
    - Filters out rows with NULL pnl (unless include_incomplete=True)
    - Adds derived: holding_minutes, hour, day_of_week, sl_distance_pct,
      tp_distance_pct, rr_ratio, pnl_per_lot, is_win
    """
    trades = []

    # -------- Backtest trades --------
    backtest_file = "research_data/trades.jsonl"
    if os.path.exists(backtest_file):
        with open(backtest_file, 'r') as f:
            for line in f:
                try:
                    trade = json.loads(line.strip())
                    if 'entry_time' in trade or 'entry_date' in trade:
                        if 'entry_time' not in trade and 'entry_date' in trade:
                            trade['entry_time'] = trade['entry_date']
                        trade.setdefault('source', 'backtest')
                        trades.append(trade)
                except Exception:
                    continue

    # -------- Live sessions --------
    live_dir = "live_results"
    if os.path.exists(live_dir):
        for session_folder in os.listdir(live_dir):
            if not session_folder.startswith("session_"):
                continue
            session_path = os.path.join(live_dir, session_folder)

            trades_file = os.path.join(session_path, "trades.json")
            if os.path.exists(trades_file):
                try:
                    with open(trades_file, 'r') as f:
                        data = json.load(f)
                    if isinstance(data, list):
                        for trade in data:
                            if 'entry_time' in trade:
                                trade.setdefault('source', 'live')
                                trade.setdefault('session_id', session_folder)
                                trades.append(trade)
                except Exception:
                    pass

            events_file = os.path.join(session_path, "events.jsonl")
            if os.path.exists(events_file):
                with open(events_file, 'r') as f:
                    for line in f:
                        try:
                            event = json.loads(line.strip())
                            if event.get('type') == 'trade_close':
                                data = event.get('data', {})
                                trade = {
                                    'symbol': data.get('symbol'),
                                    'direction': data.get('action', 'UNKNOWN'),
                                    'entry_price': data.get('entry_price'),
                                    'exit_price': data.get('exit_price'),
                                    'pnl': data.get('pnl'),
                                    'result': 'TP' if data.get('pnl', 0) > 0 else 'SL',
                                    'strategy': data.get('strategy'),
                                    'entry_time': data.get('entry_time'),
                                    'exit_time': event.get('timestamp'),
                                    'regime': data.get('regime'),
                                    'ticket': data.get('ticket'),
                                    'source': 'live',
                                    'session_id': session_folder,
                                }
                                if trade.get('entry_time'):
                                    trades.append(trade)
                        except Exception:
                            continue

    if not trades:
        return pd.DataFrame()

    df = pd.DataFrame(trades)

    if 'status' in df.columns:
        before = len(df)
        df = df[df['status'].fillna('closed').str.lower() != 'open'].copy()
        dropped = before - len(df)
        if dropped:
            import sys
            print(f"[load_all_trades] Excluded {dropped} open trades", file=sys.stderr)

    if not include_incomplete and 'pnl' in df.columns:
        before = len(df)
        df = df[df['pnl'].notna()].copy()
        dropped = before - len(df)
        if dropped:
            import sys
            print(f"[load_all_trades] Excluded {dropped} closed trades with null pnl", file=sys.stderr)

    for col in ['entry_time', 'exit_time']:
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors='coerce')

    if 'ticket' in df.columns:
        df = df.drop_duplicates(subset=['ticket', 'source'], keep='first')

    if 'entry_time' in df.columns and 'exit_time' in df.columns:
        df['holding_minutes'] = (
            (df['exit_time'] - df['entry_time']).dt.total_seconds() / 60
        )
    if 'entry_time' in df.columns:
        df['hour'] = df['entry_time'].dt.hour
        df['day_of_week'] = df['entry_time'].dt.day_name()
    if {'entry_price', 'sl'}.issubset(df.columns):
        df['sl_distance_pct'] = (
            (df['entry_price'] - df['sl']).abs() / df['entry_price'] * 100
        )
    if {'entry_price', 'tp'}.issubset(df.columns):
        df['tp_distance_pct'] = (
            (df['tp'] - df['entry_price']).abs() / df['entry_price'] * 100
        )
    if {'sl_distance_pct', 'tp_distance_pct'}.issubset(df.columns):
        df['rr_ratio'] = df['tp_distance_pct'] / df['sl_distance_pct'].replace(0, pd.NA)
    if {'pnl', 'lot'}.issubset(df.columns):
        df['pnl_per_lot'] = df['pnl'] / df['lot'].replace(0, pd.NA)
    if 'pnl' in df.columns:
        df['is_win'] = df['pnl'] > 0
    if 'direction' not in df.columns and 'action' in df.columns:
        df['direction'] = df['action']

    return df


# ============================================================================
# INCOMPLETE TRADES (data-quality banner)
# ============================================================================
@st.cache_data(ttl=60)
def load_incomplete_trades():
    """
    Returns trades that were dropped from analytics (status=open OR pnl IS NULL).
    """
    all_trades = load_all_trades(include_incomplete=True)
    if all_trades.empty:
        return pd.DataFrame()
    mask = pd.Series(False, index=all_trades.index)
    if 'status' in all_trades.columns:
        mask |= (all_trades['status'].fillna('').str.lower() == 'open')
    if 'pnl' in all_trades.columns:
        mask |= all_trades['pnl'].isna()
    return all_trades[mask].copy()


# ============================================================================
# OPTIMIZATION / INSIGHTS
# ============================================================================
@st.cache_data(ttl=60)
def load_optimization_results():
    opt_file = "optimization_results/optimization_results.json"
    if os.path.exists(opt_file):
        with open(opt_file, 'r') as f:
            return json.load(f)
    return []


@st.cache_data(ttl=60)
def load_insights():
    insights_file = "research_data/insights.json"
    if os.path.exists(insights_file):
        with open(insights_file, 'r') as f:
            return json.load(f)
    return {}


# ============================================================================
# LIVE SESSIONS
# ============================================================================
@st.cache_data(ttl=10)
def load_live_sessions():
    sessions = []
    base_dir = "live_results"
    if not os.path.exists(base_dir):
        return sessions
    for folder in os.listdir(base_dir):
        if not folder.startswith("session_"):
            continue
        session_path = os.path.join(base_dir, folder)
        events_file = os.path.join(session_path, "events.jsonl")
        if not os.path.exists(events_file):
            continue

        equity_data = []
        trade_events = []
        with open(events_file, 'r') as f:
            for line in f:
                try:
                    event = json.loads(line.strip())
                    if event.get('type') == 'equity':
                        data = event.get('data', {})
                        equity_data.append({
                            'timestamp': event.get('timestamp'),
                            'equity': data.get('equity'),
                            'balance': data.get('balance'),
                            'open_positions': data.get('open_positions'),
                            'cycle': data.get('cycle'),
                        })
                    elif event.get('type') in ['trade_open', 'trade_close']:
                        evt = event['data'].copy()
                        evt['event_time'] = event.get('timestamp')
                        evt['event_type'] = event.get('type')
                        trade_events.append(evt)
                except Exception:
                    continue

        if equity_data:
            df_equity = pd.DataFrame(equity_data)
            df_equity['timestamp'] = pd.to_datetime(df_equity['timestamp'])
            sessions.append({
                'session_id': folder,
                'path': session_path,
                'equity_df': df_equity,
                'trade_events': pd.DataFrame(trade_events) if trade_events else pd.DataFrame(),
            })
    return sessions


# ============================================================================
# OPEN POSITIONS — 3-tier fallback
# ============================================================================
@st.cache_data(ttl=10)
def load_open_positions(session_id: str = None):
    base_dir = "live_results"
    if not os.path.exists(base_dir):
        return pd.DataFrame()

    candidates = sorted(
        [f for f in os.listdir(base_dir) if f.startswith("session_")],
        reverse=True,
    )
    if session_id:
        candidates = [c for c in candidates if c == session_id]
    if not candidates:
        return pd.DataFrame()

    session_path = os.path.join(base_dir, candidates[0])

    snap_path = os.path.join(session_path, "open_positions.json")
    if os.path.exists(snap_path):
        try:
            with open(snap_path, 'r') as f:
                data = json.load(f)
            if isinstance(data, dict) and data:
                df = pd.DataFrame(list(data.values()))
                if 'entry_time' in df.columns:
                    df['entry_time'] = pd.to_datetime(df['entry_time'], errors='coerce')
                df['_source'] = 'open_positions.json'
                return df
        except Exception:
            pass

    trades_path = os.path.join(session_path, "trades.json")
    closed_tickets = set()
    open_rows = []
    if os.path.exists(trades_path):
        try:
            with open(trades_path, 'r') as f:
                data = json.load(f)
            if isinstance(data, list):
                for t in data:
                    status = str(t.get('status', '')).lower()
                    ticket = t.get('ticket')
                    if status == 'open':
                        open_rows.append(t)
                    elif ticket is not None:
                        closed_tickets.add(ticket)
        except Exception:
            pass

    if open_rows:
        df = pd.DataFrame(open_rows)
        if 'entry_time' in df.columns:
            df['entry_time'] = pd.to_datetime(df['entry_time'], errors='coerce')
        df['_source'] = 'trades.json (status=open)'
        return df

    events_path = os.path.join(session_path, "events.jsonl")
    if not os.path.exists(events_path):
        return pd.DataFrame()

    open_by_ticket = {}
    try:
        with open(events_path, 'r') as f:
            for line in f:
                try:
                    evt = json.loads(line.strip())
                except Exception:
                    continue
                etype = evt.get('type')
                data = evt.get('data', {}) or {}
                ticket = data.get('ticket')
                if ticket is None:
                    continue
                if etype == 'trade_open':
                    open_by_ticket[ticket] = {
                        'ticket': ticket,
                        'strategy': data.get('strategy'),
                        'symbol': data.get('symbol'),
                        'action': data.get('action'),
                        'entry_price': data.get('entry_price'),
                        'lot': data.get('lot'),
                        'sl': data.get('sl'),
                        'tp': data.get('tp'),
                        'regime': data.get('regime'),
                        'entry_time': evt.get('timestamp'),
                        'status': 'open',
                    }
                elif etype == 'trade_close':
                    open_by_ticket.pop(ticket, None)
    except Exception:
        return pd.DataFrame()

    for ticket in list(open_by_ticket.keys()):
        if ticket in closed_tickets:
            del open_by_ticket[ticket]

    if not open_by_ticket:
        return pd.DataFrame()

    df = pd.DataFrame(list(open_by_ticket.values()))
    if 'entry_time' in df.columns:
        df['entry_time'] = pd.to_datetime(df['entry_time'], errors='coerce')
    df['_source'] = 'events.jsonl (replay)'
    return df