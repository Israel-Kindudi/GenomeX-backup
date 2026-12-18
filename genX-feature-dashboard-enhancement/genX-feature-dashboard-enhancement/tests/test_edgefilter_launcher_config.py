import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from feature.run_live_edgefilter_alpha import (  # noqa: E402
    DEFAULT_CONFIG,
    build_engine_kwargs,
    load_config,
)


def test_default_config_loads_all_configured_strategies():
    config = load_config(DEFAULT_CONFIG)
    kwargs = build_engine_kwargs(config)

    assert len(kwargs["strategy_list"]) == 73
    assert sum(name.startswith("quantX:") for name in kwargs["strategy_list"]) == 56
    assert kwargs["min_strategy_votes"] == 3
    assert kwargs["enable_edge_router"] is True
    assert kwargs["demo_mode"] is True


def test_live_mode_is_explicit_and_does_not_change_config_strategy_selection():
    config = load_config(DEFAULT_CONFIG)
    kwargs = build_engine_kwargs(config, live=True)

    assert kwargs["demo_mode"] is False
    assert kwargs["strategy_list"] == config["strategies"]
    assert kwargs["require_manual_confirm"] is True
