"""
backtest_rl_agent.py
Load trained PPO agent, run through the strict v6 cost engine,
and compare to v6-plain baseline.

Output:
  backtest_rl/results_TIMESTAMP.json
  backtest_rl/trades_TIMESTAMP.csv
  backtest_rl/positions_TIMESTAMP.csv
  backtest_rl/dashboard.html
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
MODEL_DIR    = r"C:\Users\PC\GenomeX\LabX\Fourrier\rl_models_v2"
OUTPUT_DIR   = r"C:\Users\PC\GenomeX\LabX\Fourrier\backtest_rl"
BROKER_SPECS = r"C:\Users\PC\GenomeX\LabX\Fourrier\broker_specs_cache.json"
os.makedirs(OUTPUT_DIR, exist_ok=True)

SLIPPAGE = 0.5

# Which model + instruments to evaluate
EVAL_CONFIGS = [
    {
        "name": "BreakX 600 (train window)",
        "model": "ppo_v2_BreakX_600_final.zip",
        "parquet": "Ticks_BreakX_600_2026.01.01_to_2026.03.02.parquet",
        "spread": 1.30,
        "instrument_key": "BreakX_600",
    },
    {
        "name": "BreakX 600 (valid window)",
        "model": "ppo_v2_BreakX_600_final.zip",
        "parquet": "Ticks_BreakX_600_2026.01.11_to_2026.02.02.parquet",
        "spread": 1.30,
        "instrument_key": "BreakX_600",
    },
    {
        "name": "BreakX 600 (Feb-Apr OOS)",
        "model": "ppo_v2_BreakX_600_final.zip",
        "parquet": "Ticks_BreakX_600_2026.02.11_to_2026.04.02.parquet",
        "spread": 1.30,
        "instrument_key": "BreakX_600",
    },
]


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


def splash():
    clear()
    print(C.CYAN + """
    ██████╗  █████╗  ██████╗██╗  ██╗████████╗███████╗███████╗████████╗    ██████╗ ██╗
    ██╔══██╗██╔══██╗██╔════╝██║ ██╔╝╚══██╔══╝██╔════╝██╔════╝╚══██╔══╝    ██╔══██╗██║
    ██████╔╝███████║██║     █████╔╝    ██║   █████╗  ███████╗   ██║       ██████╔╝██║
    ██╔══██╗██╔══██║██║     ██╔═██╗    ██║   ██╔══╝  ╚════██║   ██║       ██╔══██╗██║
    ██████╔╝██║  ██║╚██████╗██║  ██╗   ██║   ███████╗███████║   ██║       ██║  ██║███████╗
    ╚═════╝ ╚═╝  ╚═╝ ╚═════╝╚═╝  ╚═╝   ╚═╝   ╚══════╝╚══════╝   ╚═╝       ╚═╝  ╚═╝╚══════╝
    """ + C.RESET)
    print(f"{C.DIM}    Strict Backtest of Trained RL Agent{C.RESET}\n")
    time.sleep(0.3)


# ==================================================================
# LOAD RL AGENT
# ==================================================================
def load_rl_agent(model_path):
    from stable_baselines3 import PPO
    return PPO.load(str(model_path))


def generate_positions_from_rl(model, parquet_path, instrument_key,
                                 spread, slippage, episode_length=None):
    """
    Run the trained agent over the full dataset.
    Returns per-bar positions array.
    """
    from rl_env_v2 import SyntXEnv

    df = pd.read_parquet(parquet_path)
    n = len(df)

    # Use full-dataset episode
    ep_len = episode_length or (n - 30)

    env = SyntXEnv(
        parquet_path,
        instrument_key=instrument_key,
        spread=spread,
        slippage=slippage,
        episode_length=ep_len,
        seed=42,
    )

    obs, _ = env.reset()
    # Force episode to start at the beginning
    env.current_step = 20
    env.episode_start = 20
    env.episode_end = min(20 + ep_len, n - 2)
    obs = env._get_observation()

    positions = np.zeros(n, dtype=int)
    positions[env.current_step] = 0

    for t in range(env.episode_end - env.current_step):
        action, _ = model.predict(obs, deterministic=True)
        obs, reward, done, trunc, info = env.step(action)
        idx = env.current_step
        if idx < n:
            positions[idx] = info["position"]
        if done:
            break

    return positions, df


# ==================================================================
# STRICT EXECUTION ENGINE (from v6-plain)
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
        "total_pnl": total,
        "n_trades": n,
        "win_rate": win,
        "sharpe": sharpe,
        "max_dd": dd,
        "avg_bars_held": hold,
        "avg_trade": avg,
        "trades": trades,
        "pnl_curve": list(pnl_curve),
    }


def simulate_pnl_strict(df, positions, spread, slippage,
                          tp=40.0, sl=20.0, min_hold=2, time_stop=100):
    """
    STRICT execution with FULL spread cost per round-trip.
    This is the v6-plain engine — the fair test.
    """
    n = len(df)
    if n < 10:
        return _stats([], np.zeros(1))

    opens  = df["open"].values
    closes = df["close"].values
    times  = df["time"].values if "time" in df.columns else np.arange(n)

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
        gross = (price - entry_price) * cur_pos
        cost = (spread / 2 + slippage) * 2   # both sides
        net = gross - cost
        trades.append({
            "entry_time": str(entry_time),
            "exit_time": str(times[idx]),
            "entry_price": float(entry_price),
            "exit_price": float(price),
            "side": int(cur_pos),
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

        if cur_pos != 0:
            bars_held += 1
            if bars_held >= min_hold:
                exit_open = opens[i]
                unrealized = (exit_open - entry_price) * cur_pos
                if unrealized >= tp:
                    close_trade(i, exit_open, "take_profit"); continue
                if unrealized <= -sl:
                    close_trade(i, exit_open, "stop_loss"); continue
            if bars_held >= time_stop:
                close_trade(i, opens[i], "time_stop"); continue

        if cur_pos != 0 and desired != cur_pos:
            close_trade(i, opens[i], "signal_flip")

        if cur_pos == 0 and desired != 0:
            cur_pos = int(np.sign(desired))
            entry_price = opens[i]
            entry_idx = i
            entry_time = times[i]
            bars_held = 0

        if cur_pos != 0:
            pnl_curve[i] = pnl_curve[i-1] + (closes[i] - closes[i-1]) * cur_pos
        else:
            pnl_curve[i] = pnl_curve[i-1] if i > 0 else 0

    if cur_pos != 0:
        close_trade(n-1, closes[-1], "end_of_data")

    return _stats(trades, pnl_curve)


# ==================================================================
# DASHBOARD
# ==================================================================
def build_dashboard(results, all_trades, gen_time):
    R = json.dumps(results, default=str)
    T = json.dumps(all_trades[:5000], default=str)
    G = gen_time

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>RL Backtest</title>
<style>
* {{ box-sizing: border-box; }}
html, body {{ margin:0; background:#05070d; color:#e6eefc;
  font-family:'JetBrains Mono',Consolas,monospace; }}
body.light {{ background:#f5f7fb; color:#0a0e17; }}
.container {{ max-width:1600px; margin:0 auto; padding:30px 24px 80px; }}
h1 {{ text-align:center; font-size:2.6em; letter-spacing:4px;
  background:linear-gradient(90deg,#00ffe1,#00b3ff,#ff00e5,#00ffe1);
  background-size:300% auto;
  -webkit-background-clip:text; -webkit-text-fill-color:transparent;
  animation:shine 6s linear infinite; margin:40px 0 10px; }}
@keyframes shine {{ to {{ background-position:300% center; }} }}
.sub {{ text-align:center; color:#6a8fb5; letter-spacing:2px;
  font-size:0.9em; margin-bottom:24px; }}
.warn {{ background:rgba(255,215,0,0.1);
  border:1px solid rgba(255,215,0,0.3); border-radius:8px;
  padding:12px; margin:20px 0; color:#ffd700; font-size:0.85em; }}
table {{ width:100%; border-collapse:collapse;
  background:rgba(10,18,30,0.6); border-radius:12px;
  overflow:hidden; border:1px solid rgba(0,179,255,0.2);
  font-size:0.82em; margin-top:16px; }}
body.light table {{ background:rgba(255,255,255,0.9); }}
th {{ background:rgba(0,179,255,0.15); padding:11px 10px;
  text-align:left; color:#00b3ff; text-transform:uppercase;
  font-size:0.72em; letter-spacing:1.4px; }}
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
.toggle {{ position:fixed; top:20px; right:20px; z-index:10;
  background:rgba(10,18,30,0.9);
  border:1px solid rgba(0,255,225,0.4);
  padding:10px 16px; border-radius:20px;
  color:#00ffe1; cursor:pointer; }}
</style></head>
<body>
<div class="toggle" onclick="toggleTheme()">🌗</div>
<div class="container">
  <h1>RL AGENT · STRICT BACKTEST</h1>
  <div class="sub">TRAINED ON JAN-MAR · TESTED ON OUT-OF-SAMPLE WINDOWS</div>

  <div class="warn">
    💡 Strict cost model: full spread paid on every round-trip.<br>
    This is the honest test of whether the RL agent learned a real edge.
  </div>

  <table><thead><tr>
    <th>Window</th><th>Bars</th><th>P&L</th><th>Sharpe</th>
    <th>Win %</th><th>Max DD</th><th>Trades</th><th>Bars held</th>
  </tr></thead><tbody id="lb"></tbody></table>

  <h2 style="color:#00ffe1; margin-top:40px;">Recent Trades</h2>
  <table><thead><tr>
    <th>Entry</th><th>Side</th><th>Bars</th><th>Gross</th>
    <th>Cost</th><th>Net</th><th>Reason</th>
  </tr></thead><tbody id="trades"></tbody></table>
</div>

<script>
const RES = {R};
const TRADES = {T};
const GENTIME = "{G}";

const lb = document.getElementById('lb');
RES.forEach(r => {{
  const pnl = r.total_pnl || 0;
  const sh = r.sharpe || 0;
  const tag = sh > 0.3 ? 't-best' : (sh > 0.1 ? 't-ok' : 't-bad');
  lb.innerHTML += `<tr>
    <td>${{r.name}}</td>
    <td>${{r.n_bars}}</td>
    <td class="${{pnl >= 0 ? 'pos' : 'neg'}}">${{pnl.toFixed(2)}}</td>
    <td><span class="tag ${{tag}}">${{sh.toFixed(3)}}</span></td>
    <td>${{(r.win_rate * 100).toFixed(1)}}%</td>
    <td class="neg">${{r.max_dd.toFixed(1)}}</td>
    <td>${{r.n_trades}}</td>
    <td>${{r.avg_bars_held.toFixed(1)}}</td>
  </tr>`;
}});

const tb = document.getElementById('trades');
TRADES.slice(0, 500).forEach(t => {{
  const net = t.net || 0;
  tb.innerHTML += `<tr>
    <td>${{(t.entry_time || '').slice(0, 19)}}</td>
    <td>${{t.side > 0 ? 'LONG' : 'SHORT'}}</td>
    <td>${{t.bars_held}}</td>
    <td>${{t.gross.toFixed(2)}}</td>
    <td>${{t.cost.toFixed(2)}}</td>
    <td class="${{net >= 0 ? 'pos' : 'neg'}}">${{net.toFixed(2)}}</td>
    <td>${{t.exit_reason}}</td>
  </tr>`;
}});

function toggleTheme() {{
  document.body.classList.toggle('light');
}}
if (localStorage.getItem('theme') === 'light')
  document.body.classList.add('light');
</script>
</body></html>"""


# ==================================================================
# MAIN
# ==================================================================
def run():
    splash()

    results = []
    all_trades = []
    t0 = time.time()

    for cfg in EVAL_CONFIGS:
        name = cfg["name"]
        model_path = Path(MODEL_DIR) / cfg["model"]
        parquet_path = Path(DATASET_DIR) / cfg["parquet"]

        print(f"\n{C.BOLD}{C.CYAN}>>> {name}{C.RESET}")

        if not model_path.exists():
            print(f"{C.RED}    Model missing: {model_path}{C.RESET}")
            continue
        if not parquet_path.exists():
            print(f"{C.RED}    Parquet missing: {parquet_path}{C.RESET}")
            continue

        print(f"    Model:   {model_path.name}")
        print(f"    Parquet: {parquet_path.name}")

        # Load agent + generate positions
        model = load_rl_agent(model_path)
        positions, df = generate_positions_from_rl(
            model, parquet_path, cfg["instrument_key"],
            cfg["spread"], SLIPPAGE,
        )

        n_long = int(np.sum(positions == 1))
        n_short = int(np.sum(positions == -1))
        n_flat = int(np.sum(positions == 0))
        print(f"    Positions: LONG={n_long}, SHORT={n_short}, FLAT={n_flat}")

        # Strict backtest
        spread = cfg["spread"]
        result = simulate_pnl_strict(df, positions, spread, SLIPPAGE)

        for t in result["trades"]:
            t["window"] = name
            all_trades.append(t)

        col = C.GREEN if result["total_pnl"] > 0 else C.RED
        sh_col = C.GREEN if result["sharpe"] > 0.3 else (
                 C.YELLOW if result["sharpe"] > 0 else C.RED)

        print(f"    {col}P&L:    {result['total_pnl']:+.2f}{C.RESET}")
        print(f"    {sh_col}Sharpe: {result['sharpe']:+.3f}{C.RESET}")
        print(f"    Win:    {result['win_rate']*100:.1f}%")
        print(f"    Trades: {result['n_trades']}")
        print(f"    Max DD: {result['max_dd']:.2f}")
        print(f"    Avg bars held: {result['avg_bars_held']:.1f}")

        results.append({
            "name": name,
            "n_bars": len(df),
            "total_pnl": result["total_pnl"],
            "sharpe": result["sharpe"],
            "win_rate": result["win_rate"],
            "max_dd": result["max_dd"],
            "n_trades": result["n_trades"],
            "avg_bars_held": result["avg_bars_held"],
            "long_bars": n_long,
            "short_bars": n_short,
            "flat_bars": n_flat,
        })

    elapsed = time.time() - t0

    # Save
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    json_path = Path(OUTPUT_DIR) / f"results_{ts}.json"
    json_path.write_text(json.dumps({
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "elapsed": round(elapsed, 1),
        "results": results,
    }, indent=2, default=str))

    trades_path = Path(OUTPUT_DIR) / f"trades_{ts}.csv"
    if all_trades:
        pd.DataFrame(all_trades).to_csv(trades_path, index=False)

    dash_path = Path(OUTPUT_DIR) / "dashboard.html"
    dash_path.write_text(build_dashboard(results, all_trades,
                                          datetime.now().strftime("%Y-%m-%d %H:%M")))

    # Summary
    print(f"\n{C.CYAN}{'='*110}{C.RESET}")
    print(f"{C.BOLD}{C.GREEN}  BACKTEST COMPLETE{C.RESET}  ({elapsed:.1f}s)")
    print(f"{C.CYAN}{'='*110}{C.RESET}\n")

    print(f"  {C.BOLD}{'window':<30} {'bars':>8} {'P&L':>10} "
          f"{'sharpe':>8} {'win%':>7} {'DD':>8} {'trades':>7} {C.RESET}")
    print(f"  {'-'*30} {'-'*8} {'-'*10} {'-'*8} {'-'*7} {'-'*8} {'-'*7}")

    for r in results:
        pnl_col = C.GREEN if r["total_pnl"] > 0 else C.RED
        sh_col = C.GREEN if r["sharpe"] > 0.3 else (
                 C.YELLOW if r["sharpe"] > 0 else C.RED)
        print(f"  {r['name']:<30} {r['n_bars']:>8} "
              f"{pnl_col}{r['total_pnl']:>+10.2f}{C.RESET} "
              f"{sh_col}{r['sharpe']:>+8.3f}{C.RESET} "
              f"{r['win_rate']*100:>6.1f}% {r['max_dd']:>8.2f} "
              f"{r['n_trades']:>7}")

    print(f"\n  Files:")
    print(f"    Report:    {json_path}")
    print(f"    Trades:    {trades_path}")
    print(f"    Dashboard: {dash_path}")

    return dash_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()

    dash = run()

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