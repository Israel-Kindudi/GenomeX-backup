"""
diagnose_events.py — Analyze events.jsonl to find why trades were opened.
"""
import json
from pathlib import Path


PROJECT_ROOT = Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement")


def main():
    sessions = sorted(
        PROJECT_ROOT.glob("live_results/session_*"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not sessions:
        print("No sessions")
        return
    
    session = sessions[0]
    events_file = session / "events.jsonl"
    if not events_file.exists():
        print(f"No events file in {session}")
        return
    
    print(f"Analyzing: {events_file}\n")
    
    trades = []
    blocks = []
    fourrier_blocks = []
    
    with open(events_file) as f:
        for line in f:
            try:
                evt = json.loads(line)
            except:
                continue
            typ = evt.get("type")
            if typ == "trade_open":
                trades.append(evt)
            elif typ == "trade_blocked":
                blocks.append(evt)
            elif typ == "fourrier_block":
                fourrier_blocks.append(evt)
    
    print(f"=== Counts ===")
    print(f"  Trades opened:    {len(trades)}")
    print(f"  Blocklist blocks: {len(blocks)}")
    print(f"  Fourrier blocks:  {len(fourrier_blocks)}")
    print()
    
    # Analyze matrix source per trade
    print(f"=== Matrix sources used ===")
    sources = {}
    for t in trades:
        src = t["data"].get("matrix_source", "unknown")
        sources[src] = sources.get(src, 0) + 1
    for src, count in sources.items():
        print(f"  {src:20s}  {count} trades")
    print()
    
    # If all "default" → router wasn't loaded
    if sources.get("default", 0) == len(trades) and len(trades) > 0:
        print("⚠ ALL trades used matrix_source='default'")
        print("  → Edge router was NOT loaded at open time")
        print("  → All permissions were silently granted")
        print()
    
    # If all "edge_schedule" → router WAS active
    if sources.get("edge_schedule", 0) == len(trades) and len(trades) > 0:
        print("✓ ALL trades used matrix_source='edge_schedule'")
        print("  → Edge router was active")
        print("  → Trades were authorized (or rejected)")
        print()
    
    # Show sample trades
    print(f"=== Sample trades (first 3) ===")
    for t in trades[:3]:
        d = t["data"]
        print(f"  {d.get('strategy')} on {d.get('symbol')}")
        print(f"    Regime: {d.get('regime')}")
        print(f"    Matrix: {d.get('matrix_source')}")
        print(f"    Mult: {d.get('size_multiplier')}")
        print()


if __name__ == "__main__":
    main()