# FILE: C:\Users\PC\GenomeX\genx\bridge\__init__.py
# --- BEGIN FILE ---
"""
genx.bridge — VPS-side package (bridge server, engine endpoint, bus consumer,
dashboards). Handoff §1, §11.

Every module under this package MUST NOT import MetaTrader5 or any operator-
only module (money_management_alpha, money_management_pro_v3,
live_trading_ml_gate_v2, genx.operator_pc.*). Enforced by tests/test_vps_guard.py
which runs against this directory. Do not weaken.
"""
# --- END FILE ---