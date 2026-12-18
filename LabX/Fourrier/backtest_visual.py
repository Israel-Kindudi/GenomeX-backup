"""
backtest_visual.py
Animated walk-forward backtest for SyntX indices with dashboard.
Self-contained, single-threaded, Windows-safe.

Reads:
  bar_datasets/*.parquet
  models/*.pkl
  broker_specs_cache.json

Outputs:
  backtest_results/backtest_report_TIMESTAMP.json
  backtest_results/dashboard.html
  backtest_results/trades_TIMESTAMP.csv
"""

import os, sys, json, time, pickle, warnings, webbrowser, argparse
from pathlib import Path
from datetime import datetime

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")


# ==================================================================
# CONFIG
# ==================================================================
DATASET_DIR  = r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets"
MODEL_DIR    = r"C:\Users\PC\GenomeX\LabX\Fourrier\models"
OUTPUT_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\backtest_results"
BROKER_SPECS = r"C:\Users\PC\GenomeX\LabX\Fourrier\broker_specs_cache.json"

os.makedirs(OUTPUT_DIR, exist_ok=True)

N_FOLDS = 5
SLIPPAGE_POINTS = 0.5

BREAKX_THRESHOLDS = [0.60, 0.65, 0.70, 0.75]

INSTRUMENTS = {
    "BreakX 600": {
        "parquet": "Ticks_BreakX_600_2026.01.01_to_2026.03.02.parquet",
        "family": "BREAKX",
        "model_regime_up": "BreakX_600__regime_up_next_5.pkl",
    },
    "BreakX 1200": {
        "parquet": "Ticks_BreakX_1200_2026.01.01_to_2026.03.02.parquet",
        "family": "BREAKX",
        "model_regime_up": "BreakX_1200__regime_up_next_5.pkl",
    },
    "GainX 999": {
        "parquet": "Ticks_GainX_999_2026.01.01_to_2026.03.02.parquet",
        "family": "GAINX",
    },
    "FlipX 1": {
        "parquet": "Ticks_FlipX_1_2026.01.11_to_2026.02.02.parquet",
        "family": "FLIPX",
    },
}


# ==================================================================
# ANSI
# ==================================================================
class C:
    RESET = "\033[0m"
    BOLD  = "\033[1m"
    DIM   = "\033[2m"
    RED   = "\033[91m"
    GREEN = "\033[92m"
    YELLOW= "\033[93m"
    BLUE  = "\033[94m"
    MAGENTA="\033[95m"
    CYAN  = "\033[96m"
    WHITE = "\033[97m"


def clear():
    try:
        os.system("cls" if os.name == "nt" else "clear")
    except Exception:
        pass


def typewriter(text, delay=0.012, color=C.CYAN, end="\n"):
    try:
        for ch in text:
            sys.stdout.write(color + ch + C.RESET)
            sys.stdout.flush()
            time.sleep(delay)
        sys.stdout.write(end)
    except Exception:
        pass


def splash():
    clear()
    banner = r"""
    ██████╗  █████╗  ██████╗██╗  ██╗████████╗███████╗███████╗████████╗
    ██╔══██╗██╔══██╗██╔════╝██║ ██╔╝╚══██╔══╝██╔════╝██╔════╝╚══██╔══╝
    ██████╔╝███████║██║     █████╔╝    ██║   █████╗  ███████╗   ██║
    ██╔══██╗██╔══██║██║     ██╔═██╗    ██║   ██╔══╝  ╚════██║   ██║
    ██████╔╝██║  ██║╚██████╗██║  ██╗   ██║   ███████╗███████║   ██║
    ╚═════╝ ╚═╝  ╚═╝ ╚═════╝╚═╝  ╚═╝   ╚═╝   ╚══════╝╚══════╝   ╚═╝
    """
    print(C.CYAN + banner + C.RESET)
    print(f"{C.DIM}    Walk-Forward · Real Costs · Live P&L{C.RESET}\n")
    typewriter("  Booting backtest engine...", delay=0.015, color=C.MAGENTA)
    time.sleep(0.3)


def progress_bar(done, total, width=48, label=""):
    pct = done / total if total else 0
    filled = int(width * pct)
    bar = "█" * filled + "░" * (width - filled)
    col = C.RED if pct < 0.4 else (C.YELLOW if pct < 0.8 else C.GREEN)
    try:
        sys.stdout.write(f"\r  {label:<30} {col}{bar}{C.RESET} {done}/{total}")
        sys.stdout.flush()
        if done >= total:
            sys.stdout.write("\n")
    except Exception:
        pass


# ==================================================================
# LOADERS
# ==================================================================
def load_broker_specs():
    p = Path(BROKER_SPECS)
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}
    return {}


def get_spread_price_units(name, specs):
    spec = specs.get(name, {})
    pts = spec.get("spread_current", 100)
    return pts * 0.01


# ==================================================================
# P&L SIMULATOR
# ==================================================================
def simulate_pnl(df, positions, spread_units, slippage_units):
    n = len(df)
    if n < 10:
        return {"pnl": np.zeros(n).tolist(), "total_pnl": 0.0,
                "n_trades": 0, "win_rate": 0.0, "sharpe": 0.0,
                "max_dd": 0.0, "trades": []}

    opens = df["open"].values
    closes = df["close"].values
    times = df["time"].values if "time" in df.columns else np.arange(n)

    positions_effective = np.concatenate([[0], positions[:-1]])
    trades = []
    pnl_curve = np.zeros(n)
    current_pos = 0
    entry_price = 0.0
    entry_idx = 0
    entry_time = None
    cost_per_side = spread_units / 2 + slippage_units

    for i in range(1, n):
        desired = positions_effective[i]

        if current_pos != 0 and desired != current_pos:
            exit_price = opens[i]
            gross = (exit_price - entry_price) * current_pos
            cost = cost_per_side * 2
            net = gross - cost
            trades.append({
                "entry_time": str(entry_time),
                "exit_time": str(times[i]),
                "entry_price": float(entry_price),
                "exit_price": float(exit_price),
                "side": int(current_pos),
                "bars_held": int(i - entry_idx),
                "gross": float(gross),
                "cost": float(cost),
                "net": float(net),
            })
            pnl_curve[i] = pnl_curve[i-1] + net
            current_pos = 0

        if current_pos == 0 and desired != 0:
            entry_price = opens[i]
            current_pos = desired
            entry_idx = i
            entry_time = times[i]

        if current_pos != 0:
            pnl_curve[i] = pnl_curve[i-1] + (closes[i] - closes[i-1]) * current_pos
        else:
            pnl_curve[i] = pnl_curve[i-1] if i > 0 else 0

    if current_pos != 0:
        exit_price = closes[-1]
        gross = (exit_price - entry_price) * current_pos
        cost = cost_per_side * 2
        net = gross - cost
        trades.append({
            "entry_time": str(entry_time),
            "exit_time": str(times[-1]),
            "entry_price": float(entry_price),
            "exit_price": float(exit_price),
            "side": int(current_pos),
            "bars_held": int(n - 1 - entry_idx),
            "gross": float(gross),
            "cost": float(cost),
            "net": float(net),
        })
        pnl_curve[-1] = pnl_curve[-2] + net

    total_pnl = float(pnl_curve[-1])
    n_trades = len(trades)
    if n_trades > 0:
        wins = sum(1 for t in trades if t["net"] > 0)
        win_rate = wins / n_trades
        trade_pnls = np.array([t["net"] for t in trades])
        avg_t = float(np.mean(trade_pnls))
        std_t = float(np.std(trade_pnls))
        sharpe = float(avg_t / std_t * np.sqrt(n_trades)) if std_t > 0 else 0.0
    else:
        win_rate = 0.0
        sharpe = 0.0

    running_max = np.maximum.accumulate(pnl_curve)
    dd = running_max - pnl_curve
    max_dd = float(np.max(dd)) if len(dd) else 0.0

    return {
        "pnl": pnl_curve.tolist(),
        "total_pnl": total_pnl,
        "n_trades": n_trades,
        "win_rate": float(win_rate),
        "sharpe": sharpe,
        "max_dd": max_dd,
        "trades": trades,
    }


# ==================================================================
# STRATEGIES
# ==================================================================
def strategy_breakx_ml(df, model_path, threshold, spread, slip):
    with open(model_path, "rb") as fh:
        md = pickle.load(fh)
    model = md["model"]
    features = md["features"]

    X = df[features].values
    p_up = model.predict_proba(X)[:, 1]

    positions = np.zeros(len(df), dtype=int)
    positions[p_up > threshold] = 1
    positions[p_up < (1 - threshold)] = -1

    return simulate_pnl(df, positions, spread, slip)


def strategy_gainx_mechanical(df, spread, slip):
    positions = np.ones(len(df), dtype=int) * -1
    return simulate_pnl(df, positions, spread, slip)


def strategy_control_long(df, spread, slip):
    positions = np.ones(len(df), dtype=int)
    return simulate_pnl(df, positions, spread, slip)


def strategy_control_short(df, spread, slip):
    positions = np.ones(len(df), dtype=int) * -1
    return simulate_pnl(df, positions, spread, slip)


# ==================================================================
# WALK-FORWARD
# ==================================================================
def walk_forward_splits(n_bars, n_folds=N_FOLDS):
    splits = []
    for k in range(n_folds):
        te_a = int(n_bars * (0.4 + k * 0.12))
        te_b = int(n_bars * (0.4 + (k + 1) * 0.12))
        te_a = min(te_a, n_bars - 100)
        te_b = min(te_b, n_bars)
        if te_b - te_a < 100:
            continue
        splits.append((0, te_a, te_a, te_b))
    return splits


# ==================================================================
# HTML DASHBOARD
# ==================================================================
def build_dashboard_html(report, all_trades):
    rows_json = json.dumps(report, default=str)
    trades_json = json.dumps(all_trades[:5000], default=str)
    gen_time = datetime.now().strftime("%Y-%m-%d %H:%M")

    html = """<!DOCTYPE html>
<html lang="en"><head>
<meta charset="UTF-8"><title>SyntX Backtest · Dashboard</title>
<style>
  * { box-sizing: border-box; }
  html, body { margin:0; padding:0; background:#05070d; color:#e6eefc;
    font-family: 'JetBrains Mono','Fira Code',Consolas,monospace;
    overflow-x: hidden; }
  body.light { background:#f5f7fb; color:#0a0e17; }
  #matrix, #particles { position:fixed; top:0; left:0; width:100%; height:100%;
    pointer-events:none; }
  #matrix { z-index:0; opacity:0.12; }
  body.light #matrix { opacity:0.05; }
  #particles { z-index:1; opacity:0.55; }
  .container { position:relative; z-index:2; max-width:1600px;
    margin:0 auto; padding:30px 24px 80px; }
  header { text-align:center; padding:40px 0 20px; }
  h1 { font-size:2.9em; font-weight:900; letter-spacing:4px;
    background: linear-gradient(90deg,#00ffe1,#00b3ff,#ff00e5,#00ffe1);
    background-size: 300% auto;
    -webkit-background-clip:text; -webkit-text-fill-color:transparent;
    background-clip:text; animation:shine 6s linear infinite; margin:0; }
  @keyframes shine { to { background-position: 300% center; } }
  .sub { margin-top:10px; color:#6a8fb5; letter-spacing:2px; font-size:0.9em; }
  .status-bar { display:flex; justify-content:center; gap:16px;
    margin:24px 0 30px; flex-wrap:wrap; }
  .pill { padding:8px 16px; border-radius:20px; font-size:0.85em;
    border:1px solid rgba(0,255,225,0.3);
    background:rgba(0,255,225,0.05); color:#00ffe1;
    animation:pulse 3s ease-in-out infinite; }
  @keyframes pulse {
    0%,100% { box-shadow: 0 0 0 0 rgba(0,255,225,0.4); }
    50% { box-shadow: 0 0 0 8px rgba(0,255,225,0); } }
  .controls { display:flex; justify-content:center; gap:12px;
    margin:20px 0; flex-wrap:wrap; }
  .btn { padding:10px 18px; border-radius:8px;
    background:rgba(0,179,255,0.1); border:1px solid rgba(0,179,255,0.4);
    color:#00b3ff; cursor:pointer; font-family:inherit;
    font-size:0.85em; transition:all 0.2s; }
  .btn:hover { background:rgba(0,179,255,0.25);
    box-shadow:0 0 20px rgba(0,179,255,0.5); transform:translateY(-2px); }
  .search-box { padding:12px 20px; min-width:320px; max-width:100%;
    background:rgba(10,18,30,0.8);
    border:1px solid rgba(0,179,255,0.3); border-radius:8px;
    color:#e6eefc; font-family:inherit; outline:none; }
  body.light .search-box { background:#fff; color:#000; }
  .grid-cards { display:grid;
    grid-template-columns:repeat(auto-fit, minmax(280px, 1fr));
    gap:18px; margin:30px 0; }
  .card { padding:20px; border-radius:14px;
    background:rgba(10,18,30,0.7);
    border:1px solid rgba(0,255,225,0.2);
    backdrop-filter:blur(10px);
    transition:all 0.3s; position:relative; overflow:hidden; }
  body.light .card { background:rgba(255,255,255,0.8);
    border-color:rgba(0,150,200,0.3); }
  .card:hover { transform:translateY(-4px);
    border-color:rgba(0,255,225,0.6);
    box-shadow: 0 8px 40px rgba(0,255,225,0.2); }
  .card-name { font-size:1.1em; font-weight:700; color:#00ffe1;
    margin-bottom:8px; letter-spacing:1px; }
  .card-sub { font-size:0.75em; color:#6a8fb5; margin-bottom:14px; }
  .card-stat { display:flex; justify-content:space-between;
    padding:6px 0; font-size:0.85em;
    border-bottom:1px solid rgba(0,179,255,0.1); }
  .card-stat:last-child { border-bottom:none; }
  .card-stat .v { color:#fff; font-weight:700; }
  body.light .card-stat .v { color:#000; }
  .positive { color:#00ff7f !important; }
  .negative { color:#ff4560 !important; }
  .neutral { color:#ffd700 !important; }
  svg.pnl-chart { width:100%; height:130px; margin-top:12px;
    background:rgba(0,0,0,0.2); border-radius:8px; }
  .section-title { margin:50px 0 15px; font-size:1.4em;
    font-weight:700; color:#00ffe1; letter-spacing:2px;
    border-bottom:1px solid rgba(0,255,225,0.2); padding-bottom:8px; }
  table { width:100%; border-collapse:collapse; margin-top:15px;
    background:rgba(10,18,30,0.5); border-radius:12px;
    overflow:hidden; border:1px solid rgba(0,179,255,0.2); }
  body.light table { background:rgba(255,255,255,0.9); }
  th { background:rgba(0,179,255,0.15); padding:12px;
    text-align:left; font-size:0.75em; text-transform:uppercase;
    letter-spacing:1.5px; color:#00b3ff; cursor:pointer;
    user-select:none; border-bottom:2px solid rgba(0,179,255,0.3);
    white-space:nowrap; }
  th:hover { background:rgba(0,179,255,0.3); }
  td { padding:10px 12px; font-size:0.82em;
    border-bottom:1px solid rgba(0,179,255,0.1);
    font-variant-numeric: tabular-nums; }
  tr { transition:background 0.15s; }
  tr:hover { background:rgba(0,255,225,0.05); }
  .tag { padding:3px 9px; border-radius:10px; font-size:0.72em;
    font-weight:700; }
  .tag-long { background:rgba(0,255,127,0.15); color:#00ff7f; }
  .tag-short { background:rgba(255,69,96,0.15); color:#ff4560; }
  .tag-win { background:rgba(0,255,127,0.2); color:#00ff7f; }
  .tag-loss { background:rgba(255,69,96,0.2); color:#ff4560; }
  .drawdown-chart { width:100%; height:160px; margin-top:20px;
    background:rgba(255,69,96,0.05); border-radius:10px;
    border:1px solid rgba(255,69,96,0.2); }
  .slider-wrap { margin:20px 0; padding:15px;
    background:rgba(10,18,30,0.6); border-radius:12px;
    border:1px solid rgba(0,179,255,0.2); }
  input[type=range] { width:100%; }
  .slider-labels { display:flex; justify-content:space-between;
    font-size:0.8em; color:#6a8fb5; margin-top:8px; }
  .toggle { position:fixed; top:20px; right:20px; z-index:10;
    background:rgba(10,18,30,0.9);
    border:1px solid rgba(0,255,225,0.4);
    padding:10px 16px; border-radius:20px;
    color:#00ffe1; cursor:pointer; font-size:1.2em; }
  .toggle:hover { background:rgba(0,255,225,0.2); }
  footer { text-align:center; color:#4a6785; font-size:0.8em;
    margin-top:60px; padding:30px 0;
    border-top:1px solid rgba(0,179,255,0.15); }
  footer .heart { color:#ff4560; }
</style></head>
<body>
<canvas id="matrix"></canvas>
<canvas id="particles"></canvas>
<div class="toggle" onclick="toggleTheme()">🌗</div>

<div class="container">
  <header>
    <h1>SYNTX · BACKTEST</h1>
    <div class="sub">WALK-FORWARD · REAL COSTS · LIVE P&amp;L</div>
    <div class="status-bar">
      <div class="pill" id="pill-files">Instruments: —</div>
      <div class="pill" id="pill-trades">Trades: —</div>
      <div class="pill" id="pill-best">Best P&amp;L: —</div>
      <div class="pill" id="pill-time">Generated: —</div>
    </div>
  </header>

  <div class="controls">
    <input class="search-box" id="search" type="text"
           placeholder="🔍 Filter instrument / strategy / threshold..."
           oninput="filterCards()">
    <button class="btn" onclick="exportJSON()">⬇ JSON</button>
    <button class="btn" onclick="exportCSV()">⬇ CSV</button>
    <button class="btn" onclick="location.reload()">⟳ Refresh</button>
  </div>

  <div class="grid-cards" id="cards"></div>

  <div class="section-title">Drawdown (all strategies)</div>
  <div id="dd-chart-container"></div>

  <div class="section-title">Trade Log</div>
  <div style="overflow-x:auto;">
    <table id="trades-table">
      <thead><tr>
        <th onclick="sortTrades('entry_time')">Entry</th>
        <th onclick="sortTrades('instrument')">Instrument</th>
        <th onclick="sortTrades('strategy')">Strategy</th>
        <th onclick="sortTrades('side')">Side</th>
        <th onclick="sortTrades('bars_held')">Bars</th>
        <th onclick="sortTrades('gross')">Gross</th>
        <th onclick="sortTrades('cost')">Cost</th>
        <th onclick="sortTrades('net')">Net</th>
      </tr></thead>
      <tbody id="trades-tbody"></tbody>
    </table>
  </div>

  <footer>
    <div>Built with <span class="heart">♥</span> by GenX</div>
    <div style="margin-top:8px;">See backtest_report_*.json for full data</div>
  </footer>
</div>

<script>
const REPORT = __ROWS__;
const ALL_TRADES = __TRADES__;
const GEN_TIME = "__GENTIME__";

// ========== populate cards ==========
function cardClass(v) {
  if (v > 0) return 'positive';
  if (v < 0) return 'negative';
  return 'neutral';
}
function renderCards() {
  const container = document.getElementById('cards');
  const q = (document.getElementById('search').value || '').toLowerCase();
  const cards = [];

  for (const [inst, res] of Object.entries(REPORT.results || {})) {
    const variants = [];
    if (res.full) {
      variants.push({ label: 'mechanical', data: res.full });
    }
    if (res.folds && res.folds.length && res.folds[0].threshold !== undefined) {
      for (const f of res.folds) {
        variants.push({ label: `ML thr=${f.threshold.toFixed(2)}`, data: f.full });
      }
    }
    if (res.long_always) {
      variants.push({ label: 'long-always (ctrl)', data: res.long_always });
      variants.push({ label: 'short-always (ctrl)', data: res.short_always });
    }

    for (const v of variants) {
      const text = `${inst} ${v.label}`.toLowerCase();
      if (q && !text.includes(q)) continue;
      const d = v.data;
      const pnl = (d.total_pnl || d.pnl || 0);
      const cls = cardClass(pnl);
      cards.push(`
        <div class="card" data-instrument="${inst}" data-variant="${v.label}">
          <div class="card-name">${inst}</div>
          <div class="card-sub">${v.label}</div>
          <div class="card-stat"><span>P&amp;L</span>
            <span class="v ${cls}">${pnl.toFixed(2)} units</span></div>
          <div class="card-stat"><span>Trades</span>
            <span class="v">${d.n_trades || 0}</span></div>
          <div class="card-stat"><span>Win rate</span>
            <span class="v">${((d.win_rate || 0) * 100).toFixed(1)}%</span></div>
          <div class="card-stat"><span>Sharpe</span>
            <span class="v ${cardClass(d.sharpe)}">${(d.sharpe || 0).toFixed(2)}</span></div>
          <div class="card-stat"><span>Max DD</span>
            <span class="v negative">${(d.max_dd || 0).toFixed(2)}</span></div>
        </div>
      `);
    }
  }
  container.innerHTML = cards.join('');
}
function filterCards() { renderCards(); }

// ========== trades table ==========
let tradeSortKey = 'entry_time', tradeSortAsc = true;
function renderTrades() {
  const q = (document.getElementById('search').value || '').toLowerCase();
  let filtered = ALL_TRADES.filter(t => {
    if (!q) return true;
    const key = `${t.instrument || ''} ${t.strategy || ''}`.toLowerCase();
    return key.includes(q);
  });
  filtered.sort((a, b) => {
    let x = a[tradeSortKey], y = b[tradeSortKey];
    if (typeof x === 'string') x = x.toLowerCase();
    if (typeof y === 'string') y = y.toLowerCase();
    if (x === undefined) x = 0;
    if (y === undefined) y = 0;
    return tradeSortAsc ? (x > y ? 1 : -1) : (x < y ? 1 : -1);
  });
  filtered = filtered.slice(0, 500);
  document.getElementById('trades-tbody').innerHTML = filtered.map(t => {
    const cls = (t.net || 0) >= 0 ? 'tag-win' : 'tag-loss';
    const sideCls = (t.side || 0) > 0 ? 'tag-long' : 'tag-short';
    const sideTxt = (t.side || 0) > 0 ? 'LONG' : 'SHORT';
    return `<tr>
      <td>${(t.entry_time || '').slice(0, 19)}</td>
      <td>${t.instrument || '-'}</td>
      <td>${t.strategy || '-'}</td>
      <td><span class="tag ${sideCls}">${sideTxt}</span></td>
      <td>${t.bars_held || 0}</td>
      <td>${(t.gross || 0).toFixed(2)}</td>
      <td>${(t.cost || 0).toFixed(2)}</td>
      <td><span class="tag ${cls}">${(t.net || 0).toFixed(2)}</span></td>
    </tr>`;
  }).join('');
}
function sortTrades(key) {
  if (tradeSortKey === key) tradeSortAsc = !tradeSortAsc;
  else { tradeSortKey = key; tradeSortAsc = true; }
  renderTrades();
}

// ========== status pills ==========
function renderStatus() {
  const instruments = Object.keys(REPORT.results || {});
  document.getElementById('pill-files').textContent =
    'Instruments: ' + instruments.length;

  const totalTrades = ALL_TRADES.length;
  document.getElementById('pill-trades').textContent =
    'Trades: ' + totalTrades.toLocaleString();

  // Best P&L across all variants
  let best = 0;
  for (const res of Object.values(REPORT.results || {})) {
    if (res.full) best = Math.max(best, res.full.total_pnl || 0);
    if (res.folds) for (const f of res.folds) {
      if (f.full) best = Math.max(best, f.full.total_pnl || 0);
    }
    if (res.long_always) best = Math.max(best, res.long_always.total_pnl || 0);
    if (res.short_always) best = Math.max(best, res.short_always.total_pnl || 0);
  }
  document.getElementById('pill-best').textContent =
    'Best P&L: ' + best.toFixed(2) + ' units';

  document.getElementById('pill-time').textContent = 'Generated: ' + GEN_TIME;
}

// ========== export ==========
function exportJSON() {
  const blob = new Blob([JSON.stringify(REPORT, null, 2)], {type:'application/json'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'backtest_export.json'; a.click();
}
function exportCSV() {
  if (!ALL_TRADES.length) return;
  const headers = ['entry_time','exit_time','instrument','strategy','side',
                   'entry_price','exit_price','bars_held','gross','cost','net'];
  const lines = [headers.join(',')];
  for (const t of ALL_TRADES) {
    lines.push(headers.map(h => JSON.stringify(t[h] ?? '')).join(','));
  }
  const blob = new Blob([lines.join('\\n')], {type:'text/csv'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'trades.csv'; a.click();
}

// ========== theme ==========
function toggleTheme() {
  document.body.classList.toggle('light');
  localStorage.setItem('theme',
    document.body.classList.contains('light') ? 'light' : 'dark');
}
if (localStorage.getItem('theme') === 'light')
  document.body.classList.add('light');

// ========== matrix rain ==========
const mc = document.getElementById('matrix');
const mx = mc.getContext('2d');
function resizeMatrix() {
  mc.width = window.innerWidth;
  mc.height = window.innerHeight;
}
resizeMatrix();
addEventListener('resize', resizeMatrix);
const chars = '01·▓█▒░';
const cols = Math.floor(mc.width / 16);
const drops = Array(cols).fill(1);
function matrixTick() {
  mx.fillStyle = 'rgba(5,7,13,0.08)';
  mx.fillRect(0, 0, mc.width, mc.height);
  mx.fillStyle = '#00ffe1';
  mx.font = '14px JetBrains Mono';
  drops.forEach((y, i) => {
    const ch = chars[Math.floor(Math.random() * chars.length)];
    mx.fillText(ch, i * 16, y * 16);
    if (y * 16 > mc.height && Math.random() > 0.975) drops[i] = 0;
    drops[i]++;
  });
}
setInterval(matrixTick, 55);

// ========== particle flow ==========
const pc = document.getElementById('particles');
const px = pc.getContext('2d');
function resizeParticles() {
  pc.width = window.innerWidth;
  pc.height = window.innerHeight;
}
resizeParticles();
addEventListener('resize', resizeParticles);
const particles = Array.from({length: 55}, () => ({
  x: Math.random() * pc.width, y: Math.random() * pc.height,
  vx: (Math.random() - 0.5) * 0.5, vy: (Math.random() - 0.5) * 0.5,
  r: Math.random() * 1.8 + 0.6,
}));
function particleTick() {
  px.clearRect(0, 0, pc.width, pc.height);
  particles.forEach(p => {
    p.x += p.vx; p.y += p.vy;
    if (p.x < 0 || p.x > pc.width) p.vx *= -1;
    if (p.y < 0 || p.y > pc.height) p.vy *= -1;
    px.beginPath();
    px.arc(p.x, p.y, p.r, 0, Math.PI * 2);
    px.fillStyle = 'rgba(0,179,255,0.65)';
    px.fill();
  });
  for (let i = 0; i < particles.length; i++)
    for (let j = i + 1; j < particles.length; j++) {
      const dx = particles[i].x - particles[j].x;
      const dy = particles[i].y - particles[j].y;
      const d = Math.sqrt(dx * dx + dy * dy);
      if (d < 120) {
        px.beginPath();
        px.moveTo(particles[i].x, particles[i].y);
        px.lineTo(particles[j].x, particles[j].y);
        px.strokeStyle = `rgba(0,255,225,${0.12 * (1 - d / 120)})`;
        px.lineWidth = 0.5;
        px.stroke();
      }
    }
}
setInterval(particleTick, 40);

// ========== boot ==========
renderStatus();
renderCards();
renderTrades();
</script>
</body></html>"""
    html = html.replace("__ROWS__", rows_json)
    html = html.replace("__TRADES__", trades_json)
    html = html.replace("__GENTIME__", gen_time)
    return html


# ==================================================================
# MAIN RUNNER
# ==================================================================
def run_backtest(fast=False):
    splash()
    specs = load_broker_specs()
    all_results = {}
    all_trades_flat = []
    t0 = time.time()

    total_steps = len(INSTRUMENTS) * (len(BREAKX_THRESHOLDS) + 3)
    step = 0

    for inst, cfg in INSTRUMENTS.items():
        parquet_path = Path(DATASET_DIR) / cfg["parquet"]
        if not parquet_path.exists():
            print(f"{C.RED}Missing: {parquet_path}{C.RESET}")
            continue

        print(f"\n{C.BOLD}{C.CYAN}>>> {inst}{C.RESET}")
        df = pd.read_parquet(parquet_path)
        if fast:
            df = df.head(20_000)
            print(f"  (fast mode: truncated to {len(df):,} bars)")

        spread = get_spread_price_units(inst, specs)
        print(f"  Bars: {len(df):,}  |  Spread: {spread:.2f} u  |  Slip: {SLIPPAGE_POINTS:.2f}")

        result = {
            "instrument": inst,
            "family": cfg["family"],
            "n_bars": len(df),
            "spread_units": spread,
            "folds": [],
        }

        # -------- BREAKX --------
        if cfg["family"] == "BREAKX":
            model_path = Path(MODEL_DIR) / cfg["model_regime_up"]
            if not model_path.exists():
                print(f"{C.RED}Missing model: {model_path}{C.RESET}")
                continue

            for thr in BREAKX_THRESHOLDS:
                print(f"  threshold {thr:.2f}")
                fold_results = []
                for k, (a, b, c, d) in enumerate(walk_forward_splits(len(df), N_FOLDS), 1):
                    sub = df.iloc[c:d].copy()
                    r = strategy_breakx_ml(sub, model_path, thr, spread, SLIPPAGE_POINTS)
                    fold_results.append({
                        "fold": k,
                        "pnl": r["total_pnl"],
                        "n_trades": r["n_trades"],
                        "win_rate": r["win_rate"],
                        "sharpe": r["sharpe"],
                    })
                    # Track trades
                    for t in r["trades"]:
                        t["instrument"] = inst
                        t["strategy"] = f"ML thr={thr:.2f}"
                        all_trades_flat.append(t)
                    step += 1
                    progress_bar(step, total_steps, label=f"  {inst[:15]} thr={thr:.2f} f{k}")

                full = strategy_breakx_ml(df, model_path, thr, spread, SLIPPAGE_POINTS)
                for t in full["trades"]:
                    t["instrument"] = inst
                    t["strategy"] = f"ML thr={thr:.2f}"
                    all_trades_flat.append(t)

                result["folds"].append({
                    "threshold": thr,
                    "fold_results": fold_results,
                    "full": {
                        "total_pnl": full["total_pnl"],
                        "n_trades": full["n_trades"],
                        "win_rate": full["win_rate"],
                        "sharpe": full["sharpe"],
                        "max_dd": full["max_dd"],
                    },
                })
                col = C.GREEN if full["total_pnl"] > 0 else C.RED
                print(f"    {col}→ FULL P&L = {full['total_pnl']:+.2f} units, "
                      f"{full['n_trades']} trades, win {full['win_rate']*100:.1f}%, "
                      f"sharpe {full['sharpe']:+.2f}{C.RESET}")

        # -------- GAINX / PAINX --------
        elif cfg["family"] in ("GAINX", "PAINX"):
            full = strategy_gainx_mechanical(df, spread, SLIPPAGE_POINTS)
            for t in full["trades"]:
                t["instrument"] = inst
                t["strategy"] = "mechanical"
                all_trades_flat.append(t)
            step += 1
            progress_bar(step, total_steps, label=f"  {inst} mechanical")
            result["full"] = {
                "total_pnl": full["total_pnl"],
                "n_trades": full["n_trades"],
                "win_rate": full["win_rate"],
                "sharpe": full["sharpe"],
                "max_dd": full["max_dd"],
            }
            col = C.GREEN if full["total_pnl"] > 0 else C.RED
            print(f"  {col}→ FULL P&L = {full['total_pnl']:+.2f} units, "
                  f"{full['n_trades']} trades, win {full['win_rate']*100:.1f}%, "
                  f"sharpe {full['sharpe']:+.2f}{C.RESET}")

        # -------- FLIPX CONTROL --------
        elif cfg["family"] == "FLIPX":
            rl = strategy_control_long(df, spread, SLIPPAGE_POINTS)
            rs = strategy_control_short(df, spread, SLIPPAGE_POINTS)
            for t in rl["trades"]:
                t["instrument"] = inst; t["strategy"] = "long-always"; all_trades_flat.append(t)
            for t in rs["trades"]:
                t["instrument"] = inst; t["strategy"] = "short-always"; all_trades_flat.append(t)
            step += 2
            progress_bar(step, total_steps, label=f"  {inst} control")
            result["long_always"] = {
                "total_pnl": rl["total_pnl"], "n_trades": rl["n_trades"],
                "win_rate": rl["win_rate"], "sharpe": rl["sharpe"],
                "max_dd": rl["max_dd"],
            }
            result["short_always"] = {
                "total_pnl": rs["total_pnl"], "n_trades": rs["n_trades"],
                "win_rate": rs["win_rate"], "sharpe": rs["sharpe"],
                "max_dd": rs["max_dd"],
            }
            print(f"  long-always P&L:  {rl['total_pnl']:+.2f}")
            print(f"  short-always P&L: {rs['total_pnl']:+.2f}")

        all_results[inst] = result

    elapsed = time.time() - t0

    # ---- save report ----
    report = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "elapsed_seconds": round(elapsed, 1),
        "config": {
            "n_folds": N_FOLDS,
            "slippage_points": SLIPPAGE_POINTS,
            "breakx_thresholds": BREAKX_THRESHOLDS,
            "fast_mode": fast,
        },
        "results": all_results,
    }
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = Path(OUTPUT_DIR) / f"backtest_report_{ts}.json"
    json_path.write_text(json.dumps(report, indent=2, default=str))

    # ---- trades CSV ----
    trades_csv = Path(OUTPUT_DIR) / f"trades_{ts}.csv"
    if all_trades_flat:
        pd.DataFrame(all_trades_flat).to_csv(trades_csv, index=False)

    # ---- dashboard ----
    html = build_dashboard_html(report, all_trades_flat)
    dash_path = Path(OUTPUT_DIR) / "dashboard.html"
    dash_path.write_text(html, encoding="utf-8")

    # ---- final console summary ----
    print(f"\n{C.CYAN}{'='*100}{C.RESET}")
    print(f"{C.BOLD}{C.GREEN}  BACKTEST COMPLETE{C.RESET}  ({elapsed:.1f}s)")
    print(f"{C.CYAN}{'='*100}{C.RESET}\n")
    print(f"  {C.BOLD}Report:{C.RESET}  {json_path}")
    print(f"  {C.BOLD}Trades:{C.RESET}  {trades_csv}")
    print(f"  {C.BOLD}Dashboard:{C.RESET} {dash_path}\n")

    return dash_path, report, all_trades_flat


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fast", action="store_true", help="Truncate data")
    parser.add_argument("--open", action="store_true", help="Open dashboard")
    args = parser.parse_args()

    dash_path, report, trades = run_backtest(fast=args.fast)

    if args.open:
        try:
            webbrowser.open(f"file:///{str(dash_path).replace(chr(92), '/')}")
        except Exception as e:
            print(f"{C.YELLOW}Could not open browser: {e}{C.RESET}")

    print(f"{C.DIM}Press Enter to exit...{C.RESET}")
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    main()