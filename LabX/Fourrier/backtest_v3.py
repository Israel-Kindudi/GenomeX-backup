"""
backtest_v6_plain.py
Trade the labels directly. No ML. No features. No prediction.

Strategy per family:
  PainX/GainX:  Detect drop bar → enter trend direction → hold K bars
  BreakX:       Detect regime change → enter new regime direction → hold until next change
  FlipX:        Control (no labels → no trades)

Sweep parameters:
  N = confirmation bars (0 = enter next bar after label)
  K = hold duration in bars

Cross-window validation:
  Run on every parquet for each instrument
  Report per-window Sharpe + combined

Output:
  backtest_v6/results_TIMESTAMP.json
  backtest_v6/trades_TIMESTAMP.csv
  backtest_v6/dashboard.html
"""

import os, sys, json, time, warnings, webbrowser, argparse
from pathlib import Path
from datetime import datetime

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")


# ==================================================================
# CONFIG
# ==================================================================
DATASET_DIR  = r"C:\Users\PC\GenomeX\LabX\Fourrier\bar_datasets"
OUTPUT_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\backtest_v6"
BROKER_SPECS = r"C:\Users\PC\GenomeX\LabX\Fourrier\broker_specs_cache.json"
os.makedirs(OUTPUT_DIR, exist_ok=True)

SLIPPAGE = 0.5

# Parameter sweep
N_VALUES = [0, 1, 2, 3]                 # bars after label before entry
K_VALUES = [3, 5, 8, 10, 15, 20]        # hold duration

# Execution (from v3.1)
MIN_HOLD_BARS = 2
TAKE_PROFIT_UNITS = 40.0    # wide — let the labels drive exits
STOP_LOSS_UNITS   = 20.0

BASE_SIZE = 1.0


# ==================================================================
# ANSI
# ==================================================================
class C:
    RESET="\033[0m"; BOLD="\033[1m"; DIM="\033[2m"
    RED="\033[91m"; GREEN="\033[92m"; YELLOW="\033[93m"
    CYAN="\033[96m"; MAGENTA="\033[95m"


def clear():
    try: os.system("cls" if os.name == "nt" else "clear")
    except: pass


def typewriter(txt, delay=0.01, color=C.CYAN):
    try:
        for ch in txt:
            sys.stdout.write(color + ch + C.RESET); sys.stdout.flush()
            time.sleep(delay)
        sys.stdout.write("\n")
    except: pass


def splash():
    clear()
    banner = r"""
    ██████╗  █████╗  ██████╗██╗  ██╗████████╗███████╗███████╗████████╗   ██╗   ██╗ ██████╗
    ██╔══██╗██╔══██╗██╔════╝██║ ██╔╝╚══██╔══╝██╔════╝██╔════╝╚══██╔══╝   ██║   ██║██╔════╝
    ██████╔╝███████║██║     █████╔╝    ██║   █████╗  ███████╗   ██║      ██║   ██║███████╗
    ██╔══██╗██╔══██║██║     ██╔═██╗    ██║   ██╔══╝  ╚════██║   ██║      ╚██╗ ██╔╝╚════██║
    ██████╔╝██║  ██║╚██████╗██║  ██╗   ██║   ███████╗███████║   ██║       ╚████╔╝ ███████║
    ╚═════╝ ╚═╝  ╚═╝ ╚═════╝╚═╝  ╚═╝   ╚═╝   ╚══════╝╚══════╝   ╚═╝        ╚═══╝  ╚══════╝
    """
    print(C.CYAN + banner + C.RESET)
    print(f"{C.DIM}    Trade the labels. No ML.{C.RESET}\n")
    typewriter("  Loading pure-label strategy...", delay=0.012, color=C.MAGENTA)
    time.sleep(0.2)


# ==================================================================
# UTILS
# ==================================================================
def load_broker_specs():
    p = Path(BROKER_SPECS)
    return json.loads(p.read_text()) if p.exists() else {}


def get_spread(name, specs):
    """Get spread in price units."""
    # Try exact match
    if name in specs:
        return specs[name].get("spread_current", 100) * 0.01
    # Try with normalized name
    for key, spec in specs.items():
        # Match on family + param
        if key.replace(" ", "_") == name.replace(" ", "_"):
            return spec.get("spread_current", 100) * 0.01
    return 1.0   # default fallback


def parse_instrument(fname):
    """Extract family and param from parquet filename."""
    stem = Path(fname).stem
    body = stem.replace("Ticks_", "")
    idx = body.rfind("_to_")
    if idx >= 0:
        body = body[:idx]
    parts = body.split("_")
    if len(parts) >= 2:
        # Last part before timestamp segments is often the param
        # e.g. "BreakX_600_2026.01.01" → family=BreakX, param=600
        family = parts[0]
        param = parts[1] if parts[1].isdigit() else None
        return family, param
    return body, None


def load_instrument_parquets():
    """Group parquet files by instrument family + param."""
    files = sorted(Path(DATASET_DIR).glob("*.parquet"))
    groups = {}
    for f in files:
        family, param = parse_instrument(f.name)
        key = f"{family}_{param}" if param else family
        groups.setdefault(key, []).append(f)
    return groups


# ==================================================================
# LABEL-BASED POSITION GENERATOR
# ==================================================================
def generate_positions_from_labels(df, family, N, K):
    """
    Read labels from df, produce position array.

    PainX: enter long after is_drop_bar, hold K bars
    GainX: enter short after is_drop_bar, hold K bars
    BreakX: enter regime direction after regime_change, hold until next change
    """
    n = len(df)
    positions = np.zeros(n, dtype=int)

    family_upper = family.upper()

    # ---------- PainX / GainX ----------
    if family_upper in ("PAINX", "GAINX"):
        if "is_drop_bar" not in df.columns:
            return positions

        drop_bars = df["is_drop_bar"].values
        direction = 1 if family_upper == "PAINX" else -1

        # Find event indices
        event_idx = np.where(drop_bars == 1)[0]
        if len(event_idx) == 0:
            return positions

        for ev in event_idx:
            # Enter N bars after the drop
            entry = ev + N + 1
            if entry >= n:
                continue
            # Hold K bars
            exit_ = min(entry + K, n)
            positions[entry:exit_] = direction

    # ---------- BreakX family ----------
    elif family_upper in ("BREAKX", "SWITCHX", "TRENDX"):
        if "regime_change" not in df.columns or "regime" not in df.columns:
            return positions

        changes = df["regime_change"].values
        regimes = df["regime"].values

        # Find regime change events
        event_idx = np.where(changes == 1)[0]

        if len(event_idx) == 0:
            return positions

        # Between events, hold the regime direction
        for j, ev in enumerate(event_idx):
            entry = ev + N
            if entry >= n:
                continue
            next_ev = event_idx[j + 1] if j + 1 < len(event_idx) else n
            exit_ = min(entry + K, next_ev, n)
            # Regime direction at the change
            direction = int(regimes[ev]) if regimes[ev] != 0 else 0
            if direction != 0:
                positions[entry:exit_] = direction

    # ---------- FlipX ----------
    elif family_upper == "FLIPX":
        # No labels — control
        return positions

    return positions


# ==================================================================
# EXECUTION ENGINE (from v3.1, unchanged)
# ==================================================================
def _stats(trades, pnl_curve):
    total = float(pnl_curve[-1]) if len(pnl_curve) else 0.0
    n = len(trades)
    if n > 0:
        pnls = np.array([t["net"] for t in trades])
        win  = float(np.mean(pnls > 0))
        avg  = float(np.mean(pnls))
        std  = float(np.std(pnls))
        sharpe = float(avg / std) if std > 0 else 0.0
        hold = float(np.mean([t["bars_held"] for t in trades]))
    else:
        win = avg = std = sharpe = hold = 0.0

    rm = np.maximum.accumulate(pnl_curve) if len(pnl_curve) else np.array([0])
    dd = float(np.max(rm - pnl_curve)) if len(pnl_curve) else 0.0

    return {
        "total_pnl": float(total),
        "n_trades": int(n),
        "win_rate": win,
        "sharpe": sharpe,
        "max_dd": dd,
        "avg_bars_held": hold,
        "avg_trade": avg,
        "trades": trades,
        "pnl_curve": list(pnl_curve),
    }


def simulate_pnl_with_exits(df, positions, spread, slip,
                              tp=TAKE_PROFIT_UNITS, sl=STOP_LOSS_UNITS):
    """
    Execute positions with realistic costs and TP/SL.
    No lookahead: enter at next bar's open.
    """
    n = len(df)
    if n < 10:
        return _stats([], np.zeros(1))

    opens  = df["open"].values
    closes = df["close"].values
    times  = df["time"].values if "time" in df.columns else np.arange(n)

    # Enter at NEXT bar's open
    eff_pos = np.concatenate([[0], positions[:-1]])

    trades = []
    pnl_curve = np.zeros(n)

    cur_pos = 0
    entry_price = 0.0
    entry_idx = 0
    entry_time = None
    bars_held = 0

    def close_trade(idx, price, reason):
        nonlocal cur_pos, entry_price, entry_idx, entry_time, bars_held
        if cur_pos == 0:
            return
        gross = (price - entry_price) * cur_pos * BASE_SIZE
        cost = (spread / 2 + slip) * BASE_SIZE * 2
        net = gross - cost
        trades.append({
            "entry_time": str(entry_time),
            "exit_time": str(times[idx]),
            "entry_price": float(entry_price),
            "exit_price": float(price),
            "side": int(cur_pos),
            "size": BASE_SIZE,
            "bars_held": int(bars_held),
            "gross": float(gross),
            "cost": float(cost),
            "net": float(net),
            "exit_reason": reason,
        })
        pnl_curve[idx] = pnl_curve[idx-1] + net
        cur_pos = 0
        entry_price = 0.0
        bars_held = 0

    for i in range(1, n):
        desired = eff_pos[i]

        # Exits (only after MIN_HOLD_BARS)
        if cur_pos != 0:
            bars_held += 1
            if bars_held >= MIN_HOLD_BARS:
                exit_open = opens[i]
                unrealized = (exit_open - entry_price) * cur_pos * BASE_SIZE
                if unrealized >= tp:
                    close_trade(i, exit_open, "take_profit"); continue
                if unrealized <= -sl:
                    close_trade(i, exit_open, "stop_loss"); continue

        # Position flip
        if cur_pos != 0 and desired != cur_pos:
            close_trade(i, opens[i], "signal_flip")

        # New position
        if cur_pos == 0 and desired != 0:
            cur_pos = int(np.sign(desired))
            entry_price = opens[i]
            entry_idx = i
            entry_time = times[i]
            bars_held = 0

        # Mark-to-market
        if cur_pos != 0:
            pnl_curve[i] = pnl_curve[i-1] + (closes[i] - closes[i-1]) * cur_pos * BASE_SIZE
        else:
            pnl_curve[i] = pnl_curve[i-1] if i > 0 else 0

    if cur_pos != 0:
        close_trade(n-1, closes[-1], "end_of_data")

    return _stats(trades, pnl_curve)


# ==================================================================
# DASHBOARD
# ==================================================================
def build_dashboard(result, trades_flat, gen_time):
    R = json.dumps(result, default=str)
    T = json.dumps(trades_flat[:5000], default=str)
    G = gen_time

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>SyntX v6 · Trade the Labels</title>
<style>
* {{ box-sizing: border-box; }}
html, body {{ margin:0; background:#05070d; color:#e6eefc;
  font-family:'JetBrains Mono',Consolas,monospace; overflow-x:hidden; }}
body.light {{ background:#f5f7fb; color:#0a0e17; }}
#matrix, #particles {{ position:fixed; top:0; left:0;
  width:100%; height:100%; pointer-events:none; }}
#matrix {{ z-index:0; opacity:0.12; }} body.light #matrix {{ opacity:0.05; }}
#particles {{ z-index:1; opacity:0.5; }}
.container {{ position:relative; z-index:2; max-width:1700px;
  margin:0 auto; padding:30px 24px 80px; }}
h1 {{ text-align:center; font-size:2.8em; font-weight:900; letter-spacing:4px;
  background: linear-gradient(90deg,#00ffe1,#00b3ff,#ff00e5,#00ffe1);
  background-size:300% auto;
  -webkit-background-clip:text; -webkit-text-fill-color:transparent;
  animation:shine 6s linear infinite; margin:40px 0 10px; }}
@keyframes shine {{ to {{ background-position:300% center; }} }}
.sub {{ text-align:center; color:#6a8fb5; letter-spacing:2px;
  font-size:0.9em; margin-bottom:24px; }}
.pills {{ display:flex; justify-content:center; gap:14px;
  margin:20px 0 30px; flex-wrap:wrap; }}
.pill {{ padding:8px 16px; border-radius:20px; font-size:0.85em;
  border:1px solid rgba(0,255,225,0.3);
  background:rgba(0,255,225,0.05); color:#00ffe1;
  animation:pulse 3s ease-in-out infinite; }}
@keyframes pulse {{
  0%,100% {{ box-shadow:0 0 0 0 rgba(0,255,225,0.4); }}
  50% {{ box-shadow:0 0 0 8px rgba(0,255,225,0); }} }}
table {{ width:100%; border-collapse:collapse;
  background:rgba(10,18,30,0.5); border-radius:12px; overflow:hidden;
  border:1px solid rgba(0,179,255,0.2); font-size:0.82em; margin-top:16px; }}
body.light table {{ background:rgba(255,255,255,0.9); }}
th {{ background:rgba(0,179,255,0.15); padding:11px 10px;
  text-align:left; font-size:0.72em; text-transform:uppercase;
  letter-spacing:1.4px; color:#00b3ff; cursor:pointer;
  border-bottom:2px solid rgba(0,179,255,0.3); }}
th:hover {{ background:rgba(0,179,255,0.3); }}
td {{ padding:9px 10px; border-bottom:1px solid rgba(0,179,255,0.1);
  font-variant-numeric:tabular-nums; }}
tr:hover {{ background:rgba(0,255,225,0.05); }}
.pos {{ color:#00ff7f; font-weight:700; }}
.neg {{ color:#ff4560; font-weight:700; }}
.tag {{ padding:3px 8px; border-radius:10px;
  font-size:0.72em; font-weight:700; }}
.t-best {{ background:rgba(0,255,127,0.2); color:#00ff7f; }}
.t-ok {{ background:rgba(0,179,255,0.15); color:#00b3ff; }}
.t-bad {{ background:rgba(255,69,96,0.15); color:#ff4560; }}
.section {{ margin:50px 0 20px; }}
.section h2 {{ color:#00ffe1; letter-spacing:2px; font-size:1.3em;
  border-bottom:1px solid rgba(0,255,225,0.2);
  padding-bottom:8px; margin-bottom:16px; }}
.toggle {{ position:fixed; top:20px; right:20px; z-index:10;
  background:rgba(10,18,30,0.9);
  border:1px solid rgba(0,255,225,0.4);
  padding:10px 16px; border-radius:20px;
  color:#00ffe1; cursor:pointer; font-size:1.2em; }}
.toggle:hover {{ background:rgba(0,255,225,0.2); }}
footer {{ text-align:center; color:#4a6785; font-size:0.8em;
  margin-top:60px; padding:30px 0;
  border-top:1px solid rgba(0,179,255,0.15); }}
.heart {{ color:#ff4560; }}
.warn {{ background:rgba(255,215,0,0.1);
  border:1px solid rgba(255,215,0,0.3); border-radius:8px;
  padding:12px; margin:20px 0; color:#ffd700; font-size:0.85em; }}
</style></head>
<body>
<canvas id="matrix"></canvas>
<canvas id="particles"></canvas>
<div class="toggle" onclick="toggleTheme()">🌗</div>
<div class="container">
  <h1>SYNTX · v6 · TRADE THE LABELS</h1>
  <div class="sub">NO ML · NO FEATURES · JUST THE LABELS</div>
  <div class="pills">
    <div class="pill" id="p-runs">Runs: —</div>
    <div class="pill" id="p-trades">Trades: —</div>
    <div class="pill" id="p-best">Best Sharpe: —</div>
    <div class="pill" id="p-time">Generated: —</div>
  </div>

  <div class="warn">
    🎯 <b>Hypothesis:</b> trade the labels directly. If the generator's rule
    is real, entering on the label and holding K bars should show positive Sharpe.<br>
    <b>Control:</b> FlipX has no labels → should show ~0.
  </div>

  <div class="section"><h2>🏆 Leaderboard (sorted by Sharpe)</h2>
    <table><thead><tr>
      <th>Instrument</th><th>Window</th><th>N</th><th>K</th>
      <th>P&L</th><th>Sharpe</th><th>Win %</th><th>DD</th>
      <th>Trades</th><th>Bars</th>
    </tr></thead><tbody id="lb-body"></tbody></table>
  </div>

  <div class="section"><h2>📊 Per-Instrument Best</h2>
    <table><thead><tr>
      <th>Instrument</th><th>Windows</th><th>Best N</th><th>Best K</th>
      <th>Avg Sharpe</th><th>Consistent</th>
    </tr></thead><tbody id="inst-body"></tbody></table>
  </div>

  <div class="section"><h2>📋 Recent Trades</h2>
    <table><thead><tr>
      <th>Time</th><th>Instrument</th><th>Side</th><th>Bars</th>
      <th>Gross</th><th>Cost</th><th>Net</th><th>Reason</th>
    </tr></thead><tbody id="trade-body"></tbody></table>
  </div>

  <footer>Built with <span class="heart">♥</span> by GenX</footer>
</div>

<script>
const RESULT = {R};
const TRADES = {T};
const GENTIME = "{G}";

const runs = (RESULT.runs || []).slice();
runs.sort((a, b) => (b.sharpe || 0) - (a.sharpe || 0));

document.getElementById('p-runs').textContent = 'Runs: ' + runs.length;
document.getElementById('p-trades').textContent =
  'Trades: ' + TRADES.length.toLocaleString();

let best = 0, bestName = '';
runs.forEach(r => {{
  if ((r.sharpe || 0) > best) {{
    best = r.sharpe; bestName = r.instrument + ' N=' + r.N + ' K=' + r.K;
  }}
}});
document.getElementById('p-best').textContent =
  'Best Sharpe: ' + best.toFixed(3) + ' (' + bestName + ')';
document.getElementById('p-time').textContent = 'Generated: ' + GENTIME;

const lb = document.getElementById('lb-body');
runs.slice(0, 100).forEach(r => {{
  const pnl = r.total_pnl || 0;
  const sh = r.sharpe || 0;
  const tag = sh > 0.5 ? 't-best' : (sh > 0.15 ? 't-ok' : 't-bad');
  lb.innerHTML += `<tr>
    <td>${{r.instrument}}</td>
    <td style="font-size:0.7em;">${{(r.window || '').slice(0,20)}}</td>
    <td>${{r.N}}</td><td>${{r.K}}</td>
    <td class="${{pnl >= 0 ? 'pos' : 'neg'}}">${{pnl.toFixed(1)}}</td>
    <td><span class="tag ${{tag}}">${{sh.toFixed(3)}}</span></td>
    <td>${{((r.win_rate || 0) * 100).toFixed(1)}}</td>
    <td class="neg">${{(r.max_dd || 0).toFixed(0)}}</td>
    <td>${{r.n_trades || 0}}</td>
    <td>${{(r.avg_bars_held || 0).toFixed(1)}}</td>
  </tr>`;
}});

const instBody = document.getElementById('inst-body');
const perInst = {{}};
runs.forEach(r => {{
  if (!perInst[r.instrument]) perInst[r.instrument] = [];
  perInst[r.instrument].push(r);
}});
Object.entries(perInst).forEach(([name, rs]) => {{
  const bestRun = rs.reduce((a, b) => (a.sharpe > b.sharpe ? a : b));
  const shs = rs.map(x => x.sharpe).filter(x => x != null);
  const avgSh = shs.reduce((a, b) => a + b, 0) / shs.length;
  const allPos = rs.every(x => x.sharpe > 0);
  const tag = avgSh > 0.5 ? 't-best' : (avgSh > 0.15 ? 't-ok' : 't-bad');
  instBody.innerHTML += `<tr>
    <td>${{name}}</td>
    <td>${{rs.length}}</td>
    <td>${{bestRun.N}}</td>
    <td>${{bestRun.K}}</td>
    <td><span class="tag ${{tag}}">${{avgSh.toFixed(3)}}</span></td>
    <td>${{allPos ? '✅ YES' : '❌ NO'}}</td>
  </tr>`;
}});

const tradeBody = document.getElementById('trade-body');
TRADES.slice(0, 500).forEach(t => {{
  const net = t.net || 0;
  tradeBody.innerHTML += `<tr>
    <td>${{(t.entry_time || '').slice(0, 19)}}</td>
    <td>${{t.instrument || '-'}}</td>
    <td>${{t.side > 0 ? 'LONG' : 'SHORT'}}</td>
    <td>${{t.bars_held || 0}}</td>
    <td>${{(t.gross || 0).toFixed(2)}}</td>
    <td>${{(t.cost || 0).toFixed(2)}}</td>
    <td class="${{net >= 0 ? 'pos' : 'neg'}}">${{net.toFixed(2)}}</td>
    <td>${{t.exit_reason || '-'}}</td>
  </tr>`;
}});

function toggleTheme() {{
  document.body.classList.toggle('light');
  localStorage.setItem('theme',
    document.body.classList.contains('light') ? 'light' : 'dark');
}}
if (localStorage.getItem('theme') === 'light')
  document.body.classList.add('light');

const mc = document.getElementById('matrix'), mx = mc.getContext('2d');
function rzM() {{ mc.width = innerWidth; mc.height = innerHeight; }}
rzM(); addEventListener('resize', rzM);
const chars = '01·▓█▒░', cols = Math.floor(mc.width/16),
      drops = Array(cols).fill(1);
setInterval(() => {{
  mx.fillStyle = 'rgba(5,7,13,0.08)';
  mx.fillRect(0,0,mc.width,mc.height);
  mx.fillStyle = '#00ffe1'; mx.font = '14px JetBrains Mono';
  drops.forEach((y,i) => {{
    mx.fillText(chars[Math.floor(Math.random()*chars.length)], i*16, y*16);
    if (y*16 > mc.height && Math.random() > 0.975) drops[i] = 0;
    drops[i]++;
  }});
}}, 55);

const pc = document.getElementById('particles'), px = pc.getContext('2d');
function rzP() {{ pc.width = innerWidth; pc.height = innerHeight; }}
rzP(); addEventListener('resize', rzP);
const parts = Array.from({{length:50}}, () => ({{
  x: Math.random()*pc.width, y: Math.random()*pc.height,
  vx: (Math.random()-0.5)*0.5, vy: (Math.random()-0.5)*0.5,
  r: Math.random()*1.7+0.5
}}));
setInterval(() => {{
  px.clearRect(0,0,pc.width,pc.height);
  parts.forEach(p => {{
    p.x += p.vx; p.y += p.vy;
    if (p.x<0||p.x>pc.width) p.vx*=-1;
    if (p.y<0||p.y>pc.height) p.vy*=-1;
    px.beginPath(); px.arc(p.x,p.y,p.r,0,Math.PI*2);
    px.fillStyle = 'rgba(0,179,255,0.65)'; px.fill();
  }});
  for (let i=0; i<parts.length; i++)
    for (let j=i+1; j<parts.length; j++) {{
      const dx = parts[i].x-parts[j].x, dy = parts[i].y-parts[j].y;
      const d = Math.sqrt(dx*dx+dy*dy);
      if (d<120) {{
        px.beginPath();
        px.moveTo(parts[i].x,parts[i].y);
        px.lineTo(parts[j].x,parts[j].y);
        px.strokeStyle = `rgba(0,255,225,${{0.12*(1-d/120)}})`;
        px.lineWidth = 0.5; px.stroke();
      }}
    }}
}}, 40);
</script>
</body></html>"""


# ==================================================================
# MAIN
# ==================================================================
def run(fast=False):
    splash()
    specs = load_broker_specs()
    groups = load_instrument_parquets()

    print(f"  Found {sum(len(v) for v in groups.values())} parquets "
          f"across {len(groups)} instruments\n")

    all_runs = []
    all_trades_flat = []
    t0 = time.time()

    for key, files in sorted(groups.items()):
        # Parse family from key
        family = key.split("_")[0]
        family_upper = family.upper()

        # Skip untradeable families
        if family_upper in ("FX", "SFX"):
            continue

        # Which parameters to sweep
        if family_upper in ("PAINX", "GAINX"):
            param_grid = [(N, K) for N in N_VALUES for K in K_VALUES]
        elif family_upper in ("BREAKX", "SWITCHX", "TRENDX"):
            param_grid = [(N, K) for N in N_VALUES for K in K_VALUES]
        elif family_upper == "FLIPX":
            param_grid = [(0, 10)]   # control only
        else:
            param_grid = [(0, 10)]

        spread = get_spread(key, specs)

        for f in files:
            print(f"\n{C.BOLD}{C.CYAN}>>> {f.name}{C.RESET}")
            try:
                df = pd.read_parquet(f)
            except Exception as e:
                print(f"{C.RED}    Load error: {e}{C.RESET}")
                continue

            if fast and len(df) > 20000:
                df = df.head(20000)

            window = f.stem.replace("Ticks_", "").replace("_to_", " → ")
            print(f"    Bars: {len(df):,}  Spread: {spread:.2f}")

            for (N, K) in param_grid:
                positions = generate_positions_from_labels(
                    df, family, N, K
                )

                if positions.sum() == 0:
                    continue

                result = simulate_pnl_with_exits(
                    df, positions, spread, SLIPPAGE
                )

                # Tag trades
                for t in result["trades"]:
                    t["instrument"] = key
                    t["window"] = window
                    t["N"] = N
                    t["K"] = K
                    all_trades_flat.append(t)

                all_runs.append({
                    "instrument": key,
                    "family": family,
                    "window": window,
                    "N": N,
                    "K": K,
                    "total_pnl": result["total_pnl"],
                    "n_trades": result["n_trades"],
                    "win_rate": result["win_rate"],
                    "sharpe": result["sharpe"],
                    "max_dd": result["max_dd"],
                    "avg_bars_held": result["avg_bars_held"],
                })

            # Report best for this file
            file_runs = [r for r in all_runs if r["window"] == window]
            if file_runs:
                best = max(file_runs, key=lambda x: x["sharpe"])
                sh_col = C.GREEN if best["sharpe"] > 0.3 else (
                         C.YELLOW if best["sharpe"] > 0 else C.RED)
                print(f"    Best: N={best['N']} K={best['K']}  "
                      f"P&L={best['total_pnl']:+.1f}  "
                      f"{sh_col}Sharpe={best['sharpe']:+.3f}{C.RESET}  "
                      f"trades={best['n_trades']}")

    elapsed = time.time() - t0

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    result = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "elapsed": round(elapsed, 1),
        "runs": all_runs,
        "config": {
            "N_values": N_VALUES,
            "K_values": K_VALUES,
            "slippage": SLIPPAGE,
            "min_hold_bars": MIN_HOLD_BARS,
        },
    }

    json_path = Path(OUTPUT_DIR) / f"results_{ts}.json"
    json_path.write_text(json.dumps(result, indent=2, default=str))

    trades_csv = Path(OUTPUT_DIR) / f"trades_{ts}.csv"
    if all_trades_flat:
        pd.DataFrame(all_trades_flat).to_csv(trades_csv, index=False)

    html = build_dashboard(result, all_trades_flat,
                            datetime.now().strftime("%Y-%m-%d %H:%M"))
    dash_path = Path(OUTPUT_DIR) / "dashboard.html"
    dash_path.write_text(html, encoding="utf-8")

    # ================================================================
    # Console summary
    # ================================================================
    print(f"\n{C.CYAN}{'='*110}{C.RESET}")
    print(f"{C.BOLD}{C.GREEN}  v6-PLAIN COMPLETE{C.RESET}  ({elapsed:.1f}s)")
    print(f"{C.CYAN}{'='*110}{C.RESET}\n")

    # Top 20 by Sharpe
    runs_sorted = sorted(all_runs, key=lambda r: -(r.get("sharpe") or 0))

    print(f"  {C.BOLD}TOP 20 BY SHARPE{C.RESET}")
    print(f"  {'instrument':<20} {'window':<25} {'N':>3} {'K':>3} "
          f"{'P&L':>10} {'sharpe':>8} {'win%':>7} {'trades':>7}{C.RESET}")
    print(f"  {'-'*20} {'-'*25} {'-'*3} {'-'*3} "
          f"{'-'*10} {'-'*8} {'-'*7} {'-'*7}")

    for r in runs_sorted[:20]:
        pnl_col = C.GREEN if r["total_pnl"] > 0 else C.RED
        sh_col = C.GREEN if r["sharpe"] > 0.3 else (
                 C.YELLOW if r["sharpe"] > 0 else C.RED)
        print(f"  {r['instrument']:<20} {r['window'][:23]:<25} "
              f"{r['N']:>3} {r['K']:>3} "
              f"{pnl_col}{r['total_pnl']:>+10.1f}{C.RESET} "
              f"{sh_col}{r['sharpe']:>+8.3f}{C.RESET} "
              f"{r['win_rate']*100:>6.1f}% {r['n_trades']:>7}")

    # Per-instrument best
    print(f"\n  {C.BOLD}PER-INSTRUMENT BEST{C.RESET}")
    print(f"  {'instrument':<20} {'best window':<25} "
          f"{'N':>3} {'K':>3} {'sharpe':>8} {'consistent':>11}{C.RESET}")
    print(f"  {'-'*20} {'-'*25} {'-'*3} {'-'*3} "
          f"{'-'*8} {'-'*11}")

    per_inst = {}
    for r in all_runs:
        per_inst.setdefault(r["instrument"], []).append(r)

    for inst, rs in sorted(per_inst.items()):
        best = max(rs, key=lambda x: x["sharpe"])
        all_pos = all(x["sharpe"] > 0 for x in rs)
        cons = "✅ YES" if all_pos else "❌ NO"
        sh_col = C.GREEN if best["sharpe"] > 0.3 else (
                 C.YELLOW if best["sharpe"] > 0 else C.RED)
        print(f"  {inst:<20} {best['window'][:23]:<25} "
              f"{best['N']:>3} {best['K']:>3} "
              f"{sh_col}{best['sharpe']:>+8.3f}{C.RESET} {cons:>11}")

    print(f"\n  {C.BOLD}Files:{C.RESET}")
    print(f"    Report:    {json_path}")
    print(f"    Trades:    {trades_csv}")
    print(f"    Dashboard: {dash_path}")

    return dash_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fast", action="store_true")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()

    dash = run(fast=args.fast)

    if args.open:
        try:
            webbrowser.open(f"file:///{str(dash).replace(chr(92), '/')}")
        except Exception as e:
            print(f"{C.YELLOW}Browser: {e}{C.RESET}")

    print(f"\n{C.DIM}Press Enter to exit...{C.RESET}")
    try: input()
    except: pass


if __name__ == "__main__":
    main()