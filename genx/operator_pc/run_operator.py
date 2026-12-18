# FILE: C:\Users\PC\GenomeX\genx\operator_pc\run_operator.py
# --- BEGIN FILE ---
"""
run_operator.py — entry point for the operator PC.

This is the ONLY module in the whole genx tree that imports MetaTrader5 and
money_management_alpha at module top. Per handoff §7.1, that is legal here
(the operator PC has MT5 installed) and illegal on the VPS (which never
imports this module). Enforced by tests/test_vps_guard.py (step 10).

Usage:
    python -m genx.operator_pc.run_operator
    python -m genx.operator_pc.run_operator --config utils/live_config_interactive.json
    python -m genx.operator_pc.run_operator --live
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

import MetaTrader5 as mt5

from genx.operator_pc import money_management_alpha as mm
from genx.operator_pc.engine_uploader import Uploader
from genx.operator_pc.genx_engine_runner import Runner
from genx.operator_pc.publisher_outbox import PublisherOutbox


log = logging.getLogger("genx.operator")


def _load_engine(
    config_path: Path | None = None,
    *,
    live: bool = False,
):
    """
    Load the EdgeFilter Alpha engine and its shared launcher configuration.
    """
    engine_path = Path(os.environ.get(
        "GENX_ENGINE_PATH",
        r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement"
        r"\genX-feature-dashboard-enhancement",
    )).resolve()
    if engine_path.name.lower() == "live_trading":
        engine_path = engine_path.parent
    if str(engine_path) not in sys.path:
        sys.path.insert(0, str(engine_path))
    live_trading_path = engine_path / "live_trading"
    if str(live_trading_path) not in sys.path:
        sys.path.insert(0, str(live_trading_path))

    from feature.run_live_edgefilter_alpha import create_engine, load_config

    selected_config = config_path or Path(
        os.environ.get(
            "GENX_LIVE_CONFIG",
            str(engine_path / "utils" / "live_config_interactive.json"),
        )
    )
    config = load_config(selected_config)

    terminal_path = config.get("terminal")
    if terminal_path:
        real_mm = mm._ensure_loaded()
        real_mm.MT5_TERMINAL_PATH = terminal_path

    return create_engine(config, live=live), config, selected_config


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the GenX operator engine.")
    parser.add_argument(
        "--config",
        type=Path,
        help="Live engine JSON config (default: GENX_LIVE_CONFIG or project config).",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help=(
            "Enable engine entries and automatic reverse entries. Existing "
            "position management continues without this flag."
        ),
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    if args.live:
        log.warning(
            "LIVE engine entries and automatic reverse entries are enabled "
            "for the MT5 terminal currently selected by the operator."
        )
        if input("Type 'CONFIRM' to continue in LIVE mode: ") != "CONFIRM":
            log.warning("Live mode not confirmed; operator startup cancelled.")
            return
    else:
        log.info(
            "Demo mode: new engine and reverse entries are disabled; "
            "existing position management remains active."
        )

    # Validate credentials and create durable storage before loading the engine.
    outbox = PublisherOutbox()
    try:
        uploader = Uploader(outbox=outbox)
        engine, config, selected_config = _load_engine(
            args.config,
            live=args.live,
        )
    except Exception:
        outbox.close()
        raise

    log.info(
        "loaded EdgeFilter Alpha config=%s strategies=%d symbols=%d mode=%s",
        selected_config,
        len(config["strategies"]),
        len(config["symbols"]),
        "live" if args.live else "demo",
    )

    runner = Runner(
        engine=engine,
        mm=mm,
        mt5=mt5,
        uploader=uploader,
        publisher_outbox=outbox,
        tier="*",
        live_mode=args.live,
        publisher_risk_pct=float(config["risk"]),
    )

    try:
        asyncio.run(runner.run())
    except KeyboardInterrupt:
        log.info("operator stopped by Ctrl+C")


if __name__ == "__main__":
    main()
# --- END FILE ---