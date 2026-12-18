# export_mt5_incremental.py  — run on WINDOWS (MT5 terminal must be open + logged in)
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pandas as pd
import MetaTrader5 as mt5

# --- CONFIG ---
EXPORT = Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\live_results\_export")
EXPORT.mkdir(parents=True, exist_ok=True)

# Start from last export's max time (adjust if needed)
# You can hardcode it, or read from the existing parquet:
try:
    existing = pd.read_parquet(EXPORT / "mt5_deals.parquet")
    START = pd.to_datetime(existing["time_utc"]).max().to_pydatetime() - timedelta(hours=1)
    print(f"Resuming from: {START}")
except Exception as e:
    START = datetime(2026, 10, 21, 0, 0, tzinfo=timezone.utc)
    print(f"No existing export found, starting from {START}")

END = datetime.now(timezone.utc) + timedelta(hours=1)

# --- MT5 init ---
if not mt5.initialize():
    raise RuntimeError(f"MT5 init failed: {mt5.last_error()}")

# Broker offset (for parity with old exports)
tick = mt5.symbol_info_tick("GainX 400") or mt5.symbol_info_tick("EURUSD")
if tick:
    BROKER_OFFSET = datetime.fromtimestamp(tick.time, tz=timezone.utc) - datetime.now(timezone.utc)
else:
    BROKER_OFFSET = timedelta(hours=0)
print(f"Broker offset: {BROKER_OFFSET}")

# --- Chunked fetch ---
all_deals = []
cur = START
while cur < END:
    chunk_end = min(cur + timedelta(days=30), END)
    chunk = mt5.history_deals_get(cur, chunk_end)
    n = len(chunk) if chunk else 0
    print(f"  {cur.date()} → {chunk_end.date()}:  {n:>5} deals")
    if chunk:
        all_deals.extend(chunk)
    cur = chunk_end

# --- Convert to rows ---
rows = []
for d in all_deals:
    rows.append({
        "ticket":      d.ticket,
        "position_id": d.position_id,
        "order":       d.order,
        "symbol":      d.symbol,
        "type":        d.type,
        "entry":       d.entry,
        "volume":      d.volume,
        "price":       d.price,
        "profit":      d.profit,
        "swap":        d.swap,
        "commission":  d.commission,
        "time":        datetime.fromtimestamp(d.time, tz=timezone.utc),
        "comment":     d.comment,
        "magic":       d.magic,
    })

df = pd.DataFrame(rows).sort_values("time").reset_index(drop=True)
df["time_utc"]    = df["time"]
df["time_broker"] = df["time_utc"] + BROKER_OFFSET

# --- Dedupe by ticket ---
before = len(df)
df = df.drop_duplicates("ticket", keep="last").reset_index(drop=True)
print(f"\nDeduped: {before:,} → {len(df):,}")

# --- Write timestamped file ---
stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
out = EXPORT / f"mt5_deals_{stamp}.parquet"
df.to_parquet(out, index=False)

print(f"\n✅ Written: {out}")
print(f"   Size        : {out.stat().st_size / 1024:.1f} KB")
print(f"   Deals       : {len(df):,}")
print(f"   Date range  : {df['time_utc'].min()} → {df['time_utc'].max()}")
print(f"   DEAL_IN     : {(df['entry']==0).sum()}")
print(f"   DEAL_OUT    : {(df['entry']==1).sum()}")
print(f"   Positions   : {df['position_id'].nunique()}")

mt5.shutdown()