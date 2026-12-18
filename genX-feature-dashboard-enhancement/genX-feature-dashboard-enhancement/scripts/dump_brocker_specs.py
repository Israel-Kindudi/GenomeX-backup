# scripts/dump_broker_specs.py
import MetaTrader5 as mt5
import json
from pathlib import Path

from datetime import datetime, timezone
# inside the loop, per row:
def dump(symbols, out_path):
    mt5.initialize()
    rows = {}
    for sym in symbols:
        info = mt5.symbol_info(sym)
        if info is None:
            rows[sym] = {"error": "not found"}
            continue
        rows[sym] = {
            "symbol": sym,
            "tick_size": float(info.trade_tick_size),
            "contract_size": float(info.trade_contract_size),
            "min_lot": float(info.volume_min),
            "max_lot": float(info.volume_max),
            "lot_step": float(info.volume_step),
            "swap_long": float(getattr(info, "swap_long", 0.0)),
            "swap_short": float(getattr(info, "swap_short", 0.0)),
            "min_stop_distance_ticks": int(info.trade_stops_level),
            "freeze_level_ticks": int(info.trade_freeze_level),
            "digits": int(info.digits),
            "point": float(info.point),
            "spread_current": int(info.spread),
            "margin_initial": float(getattr(info, "margin_initial", 0.0)),
            "margin_maintenance": float(getattr(info, "margin_maintenance", 0.0)),
            "source": "mt5_symbol_info",
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        }
    mt5.shutdown()
    Path(out_path).write_text(json.dumps(rows, indent=2))
    for sym, r in rows.items():
        if "error" in r:
            print(f"{sym:25s}  NOT FOUND")
        else:
            print(f"{sym:25s}  digits={r['digits']:2d}  point={r['point']:.6f}  "
                  f"tick={r['tick_size']:.6f}  contract={r['contract_size']:.0f}  "
                  f"stops={r['min_stop_distance_ticks']}")


if __name__ == "__main__":
    symbols = [
        "BreakX 600", "BreakX 1200", "BreakX 1800",
        "GainX 400", "GainX 600", "GainX 800", "GainX 999", "GainX 1200",
        "MAX GainX 1000", "MAX GainX 2000",
        "MAX PainX 1000", "MAX PainX 2000",
        "PainX 400", "PainX 600", "PainX 800", "PainX 1200",
        "PlusX 1", "FiboX", "FlipX 1", "FlipX 2", "FlipX 3", "FlipX 4", "FlipX 5",
        "SFX Vol 20", "SFX Vol 40", "SFX Vol 60", "SFX Vol 80", "SFX Vol 99",
        "FX Vol 20", "FX Vol 40", "FX Vol 60", "FX Vol 80", "FX Vol 99",
        "SwitchX 600", "SwitchX 1200", "SwitchX 1800",
        "TrendX 600", "TrendX 1200", "TrendX 1800",
    ]
    symbol = [
        "EURUSD_i", "GBPUSD_i", "USDJPY_i", "AUDUSD_i", "NZDUSD_i",
        "USDCAD_i", "USDCHF_i", "EURGBP_i", "EURJPY_i", "GBPJPY_i",
        "AUDJPY_i", "EURAUD_i", "EURCHF_i", "GBPCHF_i",
        "XAUUSD_i", "XAGUSD_i", "XBRUSD_i", "XTIUSD_i",
        "XPDUSD_i", "XPTUSD_i",
    ]
    dump(symbols, "data/processed/broker_specs_cache.json")