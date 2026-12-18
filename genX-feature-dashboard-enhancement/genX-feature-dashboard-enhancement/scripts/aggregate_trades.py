import json, os, sys
from collections import defaultdict
import pandas as pd

SRC = "live_results/trades.json"
OUT_DIR = "dashboard/data"
RECENT_N = 5000
os.makedirs(OUT_DIR, exist_ok=True)

def stream_records(path):
    """Yield dicts from either JSONL or a JSON array without loading it all."""
    with open(path, "r", encoding="utf-8") as fh:
        first = fh.read(1)
        fh.seek(0)
        if first == "[":
            # array → stream element by element
            import ijson
            yield from ijson.items(fh, "item")
        else:
            # JSONL or concatenated objects
            for line in fh:
                line = line.strip().rstrip(",")
                if not line or line in "[]":
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue

# ---- 1. Pass: collect compact rows + rolling recent buffer ----
rows = []
recent = []
daily = defaultdict(lambda: {"trades": 0, "pnl": 0.0, "wins": 0, "losses": 0})

KEEP = {
    "trade_id", "symbol", "strategy", "side", "entry_time", "exit_time",
    "entry_price", "exit_price", "pnl", "return_pct", "duration_s", "regime"
}

for rec in stream_records(SRC):
    # normalize: pull only fields we care about
    row = {k: rec.get(k) for k in KEEP}
    rows.append(row)

    recent.append(row)
    if len(recent) > RECENT_N:
        recent.pop(0)

    # cheap daily rollup
    day = (row.get("exit_time") or row.get("entry_time") or "")[:10]
    if day:
        d = daily[day]
        d["trades"] += 1
        pnl = float(row.get("pnl") or 0)
        d["pnl"] += pnl
        if pnl > 0: d["wins"] += 1
        elif pnl < 0: d["losses"] += 1

# ---- 2. Write small artifacts ----
df = pd.DataFrame(rows)
df.to_parquet(f"{OUT_DIR}/trades_all.parquet", index=False, compression="zstd")
pd.DataFrame(recent).to_parquet(f"{OUT_DIR}/trades_recent.parquet", index=False)

pd.DataFrame([
    {"date": k, **v} for k, v in sorted(daily.items())
]).to_parquet(f"{OUT_DIR}/trades_daily.parquet", index=False)

print(f"rows={len(df)}  daily={len(daily)}  recent={len(recent)}")