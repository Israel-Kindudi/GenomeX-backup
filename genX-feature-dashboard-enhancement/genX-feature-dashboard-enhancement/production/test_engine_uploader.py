"""
test_engine_protocol.py — Path-T smoke test. Full drop-in replacement.

Prints module paths so a wrong-file execution is visible in the output.

Run:  python production/test_engine_protocol.py
Exit 0 = all pass.
"""
from __future__ import annotations

import dataclasses
import inspect
import os
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in (str(HERE), str(HERE.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Ensure the tier signal_bus is the one Python resolves for `signal_bus`
# imports that the production modules rely on. We are NOT modifying the
# tier module; we are controlling sys.path so it wins.
if str(HERE / "tier_production") not in sys.path:
    sys.path.insert(0, str(HERE / "tier_production"))

print("\n=== STEP 4 · ENGINE PROTOCOL SMOKE TEST ===\n")
print("[ENV] test file :", Path(__file__).resolve())
print("[ENV] project   :", HERE.parent)
print("[ENV] sys.path[:6]:")
for _p in sys.path[:6]:
    print("       ", _p)
print()


def _report_module(mod, label):
    path = getattr(mod, "__file__", None)
    if path:
        try:
            st = os.stat(path)
            print(f"       [{label}] {path}  size={st.st_size}")
        except OSError:
            print(f"       [{label}] {path}  (stat failed)")
    else:
        print(f"       [{label}] {mod!r}  (no __file__)")


def v1():
    import tier_production.signal_bus as tier_sb
    from tier_production.signal_bus import BUS
    _report_module(tier_sb, "V1 module")
    push = getattr(BUS, "push", None)
    if push is None:
        raise AssertionError("tier BUS has no .push")
    is_coro = (inspect.iscoroutinefunction(push)
               or inspect.iscoroutinefunction(getattr(push, "__call__", None)))
    if not is_coro:
        raise AssertionError(f"tier BUS.push not coroutine: {push!r}")
    api = sorted(m for m in dir(BUS) if not m.startswith("_"))
    return f"sig={inspect.signature(push)}  api={api}"


def v2():
    import genx_engine_adapter as gea
    _report_module(gea, "V2 module")
    print("       [V2] BUS type     =", type(getattr(gea, "BUS", None)).__name__)
    from tier_production.signal_bus import Order as TierOrder
    print("       [V2] Order==tier  =", getattr(gea, "Order", None) is TierOrder)
    fn = getattr(gea, "patch_engine_orders", None)
    if fn is None:
        raise AssertionError(f"no patch_engine_orders; members="
                             f"{[m for m in dir(gea) if not m.startswith('_')]}")
    return f"patch_engine_orders sig={inspect.signature(fn)}"


def v3():
    import money_management_pro_v3 as mm
    _report_module(mm, "V3 module")
    doc = (getattr(mm, "__doc__", "") or "").strip().splitlines()
    print("       [V3] doc head     :", doc[0] if doc else "(empty)")
    required = (
        "mt5_init", "load_analytics", "update_state",
        "manage_all_positions_sl", "check_symbol_profit_locks",
        "check_and_reverse", "close_all_positions", "split_positions",
        "close_position", "open_reversed_position", "modify_position_sl",
        "close_symbol_positions", "ml_entry_snapshot", "detect_sl_tp_exits",
        "STATE", "CONFIG", "mt5",
    )
    missing = [n for n in required if not hasattr(mm, n)]
    if missing:
        raise AssertionError(f"shim missing attributes: {missing}")
    _ = mm.CONFIG_SCHEMA
    return f"surface OK ({len(required)} attrs)"


def v4():
    import protocol_engine as pe
    _report_module(pe, "V4 module")
    from tier_production.signal_bus import Order as TierOrder
    print("       [V4] Order==tier  =", getattr(pe, "Order", None) is TierOrder)
    required_classes = (
        "EngineHelloMsg", "EngineOrderMsg", "EngineAccountMsg",
        "EnginePositionsMsg", "EngineShutdownMsg", "EnginePosition",
    )
    missing = []
    for cls_name in required_classes:
        cls = getattr(pe, cls_name, None)
        if cls is None:
            missing.append(cls_name); continue
        if not hasattr(cls, "to_dict"):
            missing.append(f"{cls_name}.to_dict")
    if missing:
        raise AssertionError(f"missing: {missing}")
    pos_fields = {f.name for f in dataclasses.fields(pe.EnginePosition)}
    want_pos = {
        "ticket", "symbol", "side", "volume", "open_price", "current_price",
        "sl", "tp", "profit", "swap", "commission", "magic", "opened_at",
    }
    if want_pos - pos_fields:
        raise AssertionError(
            f"EnginePosition missing: {sorted(want_pos - pos_fields)}")
    acc_fields = {f.name for f in dataclasses.fields(pe.EngineAccountMsg)}
    want_acc = {
        "balance", "equity", "margin", "free_margin", "daily_pnl",
        "drawdown_pct", "currency", "captured_at",
    }
    if want_acc - acc_fields:
        raise AssertionError(
            f"EngineAccountMsg missing: {sorted(want_acc - acc_fields)}")
    return "all five shapes + EnginePosition/Account fields OK"


def v5():
    import protocol_engine as pe
    from tier_production.signal_bus import Order as TierOrder
    sig = inspect.signature(pe.EngineOrderMsg)
    ann = pe.EngineOrderMsg.__annotations__.get("order", None)
    resolved = eval(ann, vars(pe)) if isinstance(ann, str) else ann
    if resolved is not TierOrder:
        raise AssertionError(
            f"EngineOrderMsg.order annotation is {ann!r}, expected tier Order")
    return f"sig={sig}  order_annotation={ann}"


CHECKS = [
    ("V1 BUS.push", v1),
    ("V2 engine adapter", v2),
    ("V3 MM entry point", v3),
    ("V4 message shapes", v4),
    ("V5 EngineOrderMsg order type", v5),
]


def main() -> int:
    ok = True
    for name, fn in CHECKS:
        print(f"[RUN ] {name}")
        try:
            detail = fn()
            print(f"[PASS] {name}")
            print(f"       {detail}\n")
        except Exception as e:
            ok = False
            print(f"[FAIL] {name}")
            print(f"       {type(e).__name__}: {e}")
            tail = "\n       ".join(traceback.format_exc().splitlines()[-8:])
            print("       " + tail + "\n")
    print(f"\n{'ALL PASS' if ok else 'FAILURES PRESENT'}\n")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())