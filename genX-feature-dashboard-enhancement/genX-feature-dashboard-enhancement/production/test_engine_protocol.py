# production/_step3_verify.py — run once, delete after
import inspect, sys, traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

results = []

def check(name, fn):
    try:
        detail = fn()
        results.append((name, True, detail))
    except Exception as e:
        results.append((name, False, f"{type(e).__name__}: {e}"))

# ---- V1: BUS.push wrap-safety ------------------------------------------------
def v1():
    from signal_bus import BUS
    push = getattr(BUS, "push", None)
    if push is None:
        raise AssertionError("BUS has no .push")
    if not (inspect.iscoroutinefunction(push) or inspect.iscoroutinefunction(getattr(push, "__call__", None))):
        raise AssertionError(f"BUS.push is not a coroutine: {push!r}")
    sig = inspect.signature(push)
    src = ""
    try:
        src = inspect.getsource(push)
    except (OSError, TypeError):
        src = ""
    returns_used = "return " in src and not src.rstrip().endswith("return")  # heuristic
    # Consumers of BUS: walk signal_bus for .pop/.get/subscribe
    import signal_bus
    api = sorted(m for m in dir(BUS) if not m.startswith("_"))
    return f"sig={sig}  api={api}  src_returns_value={returns_used}"

# ---- V2: engine adapter ------------------------------------------------------
def v2():
    try:
        import genx_engine_adapter as gea
    except ImportError as e:
        raise AssertionError(f"genx_engine_adapter not importable: {e}")
    fn = getattr(gea, "patch_engine_orders", None)
    if fn is None:
        raise AssertionError(f"no patch_engine_orders; members={[m for m in dir(gea) if not m.startswith('_')]}")
    return f"patch_engine_orders sig={inspect.signature(fn)}"

# ---- V3: MM entry point ------------------------------------------------------
def v3():
    import money_management_pro_v3 as mm
    for name in ("run_cycle", "main_loop", "main", "run"):
        fn = getattr(mm, name, None)
        if fn is not None:
            kind = "async" if inspect.iscoroutinefunction(fn) else "sync"
            return f"{name} ({kind}) sig={inspect.signature(fn)}"
    raise AssertionError(f"no known entry point; members={[m for m in dir(mm) if not m.startswith('_')][:40]}")

# ---- V4: Step-1 message shapes ----------------------------------------------
def v4():
    import protocol_engine as pe
    missing = []
    for cls_name in ("EngineHelloMsg", "EngineOrderMsg", "EngineAccountMsg",
                     "EnginePositionsMsg", "EngineShutdownMsg",
                     "EnginePosition"):
        cls = getattr(pe, cls_name, None)
        if cls is None:
            missing.append(cls_name); continue
        if not hasattr(cls, "to_dict"):
            missing.append(f"{cls_name}.to_dict")
    if missing:
        raise AssertionError(f"missing: {missing}")
    # field-name check against what uploader _read_positions builds
    pos_fields = set(getattr(pe.EnginePosition, "__dataclass_fields__",
                             getattr(pe.EnginePosition, "model_fields", {})))
    want = {"ticket","symbol","side","volume","open_price","current_price",
            "sl","tp","profit","swap","commission","magic","opened_at"}
    diff = want - pos_fields
    if diff:
        raise AssertionError(f"EnginePosition missing fields: {sorted(diff)}  (has: {sorted(pos_fields)})")
    acc_fields = set(getattr(pe.EngineAccountMsg, "__dataclass_fields__",
                             getattr(pe.EngineAccountMsg, "model_fields", {})))
    want_acc = {"balance","equity","margin","free_margin","daily_pnl",
                "drawdown_pct","currency","captured_at"}
    diff_acc = want_acc - acc_fields
    if diff_acc:
        raise AssertionError(f"EngineAccountMsg missing fields: {sorted(diff_acc)}  (has: {sorted(acc_fields)})")
    return "all five message shapes + EnginePosition fields OK"

# ---- V5: EngineOrderMsg accepts an Order object ------------------------------
def v5():
    import protocol_engine as pe
    from signal_bus import Order
    sig = inspect.signature(pe.EngineOrderMsg)
    src = ""
    try:
        src = inspect.getsource(pe.EngineOrderMsg)
    except (OSError, TypeError):
        src = ""
    # Try constructing with the Order annotation type, no real instance.
    # If the class requires a dict, this will surface in the annotation.
    ann = pe.EngineOrderMsg.__annotations__.get("order", None)
    return f"EngineOrderMsg sig={sig}  order_annotation={ann}  src_head={src.splitlines()[:3]}"

check("V1 BUS.push", v1)
check("V2 engine adapter", v2)
check("V3 MM entry point", v3)
check("V4 message shapes", v4)
check("V5 EngineOrderMsg order type", v5)

print("\n=== STEP 3 VERIFICATION ===\n")
ok = True
for name, passed, detail in results:
    print(f"[{'PASS' if passed else 'FAIL'}] {name}")
    print(f"       {detail}")
    ok &= passed
print(f"\n{'ALL PASS' if ok else 'FAILURES PRESENT — see decision tree'}\n")
sys.exit(0 if ok else 1)