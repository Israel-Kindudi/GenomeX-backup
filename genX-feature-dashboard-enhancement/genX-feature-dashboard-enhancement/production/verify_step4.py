"""
verify_step4.py — Step-4 verification harness. Self-contained.

Does NOT import any test_*.py file. Bypasses all pycache. Prints the
identity of every module it inspects (file path + git-ish mtime) so the
operator can see exactly what's being loaded. If a check fails, the
failure is localized to a named module + path.

Run:
    python production/verify_step4.py
Exit code 0 = all pass.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import inspect
import importlib
import os
import sys
import traceback
from pathlib import Path

# --------------------------------------------------------------------------- #
# Environment report (prints paths so wrong-file is diagnosable at a glance)
# --------------------------------------------------------------------------- #
HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent


def _stamp(p: Path) -> str:
    try:
        st = os.stat(p)
        return (f"{p}  mtime={_dt.datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M:%S}"
                f"  size={st.st_size}")
    except OSError:
        return f"{p}  (missing)"


print("\n=== STEP 4 · VERIFY (self-contained) ===\n")
print("[ENV] project:", PROJECT)
print("[ENV] run as :", Path(__file__).resolve())
print("[ENV] sys.path prefixes:")
for p in sys.path[:6]:
    print("       ", p)
print()

# Prepare sys.path. Prepend production/ and project root; make sure tier
# is importable as tier_production.* but NOT as a shadowing signal_bus.
for p in (str(HERE), str(PROJECT)):
    if p not in sys.path:
        sys.path.insert(0, p)

# Kill any stale 'signal_bus' cached in sys.modules so the tier one wins.
for name in list(sys.modules):
    if name == "signal_bus" or name.startswith("tier_production"):
        del sys.modules[name]


# --------------------------------------------------------------------------- #
# Checks
# --------------------------------------------------------------------------- #
def v1():
    import tier_production.signal_bus as tier_sb
    from tier_production.signal_bus import BUS

    print("       [V1] tier_sb.__file__ =", _stamp(Path(tier_sb.__file__)))
    print("       [V1] BUS type         =", type(BUS).__name__)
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
    gea = importlib.import_module("genx_engine_adapter")
    print("       [V2] genx_engine_adapter.__file__ =",
          _stamp(Path(gea.__file__)))
    # Provenance: which BUS does this module import?
    print("       [V2] gea.BUS type                =",
          type(getattr(gea, "BUS", None)).__name__)
    print("       [V2] gea.Order is tier Order     =",
          getattr(gea, "Order", None) is __import__(
              "tier_production.signal_bus", fromlist=["Order"]).Order)
    fn = getattr(gea, "patch_engine_orders", None)
    if fn is None:
        raise AssertionError(f"no patch_engine_orders; members="
                             f"{[m for m in dir(gea) if not m.startswith('_')]}")
    return f"patch_engine_orders sig={inspect.signature(fn)}"


def v3():
    mm = importlib.import_module("money_management_pro_v3")
    print("       [V3] money_management_pro_v3.__file__ =",
          _stamp(Path(mm.__file__)))
    # If this is the shim, it will expose __getattr__ passthrough to _alpha.
    # Probe a string only the shim docstring mentions.
    shim = getattr(mm, "__doc__", "") or ""
    looks_like_shim = "Compatibility shim" in shim
    print("       [V3] looks_like_shim =", looks_like_shim)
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
    try:
        _ = mm.CONFIG_SCHEMA
    except AttributeError as e:
        raise AssertionError(f"__getattr__ passthrough failed: {e}")
    return f"surface OK ({len(required)} attrs)  shim_doc={looks_like_shim}"


def v4():
    pe = importlib.import_module("protocol_engine")
    print("       [V4] protocol_engine.__file__ =",
          _stamp(Path(pe.__file__)))
    print("       [V4] pe.Order is tier Order  =",
          getattr(pe, "Order", None) is __import__(
              "tier_production.signal_bus", fromlist=["Order"]).Order)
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
    diff_pos = want_pos - pos_fields
    if diff_pos:
        raise AssertionError(
            f"EnginePosition missing: {sorted(diff_pos)}  "
            f"(has {sorted(pos_fields)})")
    acc_fields = {f.name for f in dataclasses.fields(pe.EngineAccountMsg)}
    want_acc = {
        "balance", "equity", "margin", "free_margin", "daily_pnl",
        "drawdown_pct", "currency", "captured_at",
    }
    diff_acc = want_acc - acc_fields
    if diff_acc:
        raise AssertionError(
            f"EngineAccountMsg missing: {sorted(diff_acc)}  "
            f"(has {sorted(acc_fields)})")
    return "all five shapes + EnginePosition/Account fields OK"


def v5():
    pe = importlib.import_module("protocol_engine")
    TierOrder = __import__("tier_production.signal_bus",
                           fromlist=["Order"]).Order
    sig = inspect.signature(pe.EngineOrderMsg)
    ann = pe.EngineOrderMsg.__annotations__.get("order", None)
    resolved = eval(ann, vars(pe)) if isinstance(ann, str) else ann
    if resolved is not TierOrder:
        raise AssertionError(
            f"EngineOrderMsg.order annotation is {ann!r}, "
            f"expected tier Order")
    return f"sig={sig}  order_annotation={ann}"


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #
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