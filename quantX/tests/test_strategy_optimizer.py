import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from quant_bt.strategy_optimizer import (
    _candidate_params,
    _has_negative_shift,
    _numeric_parameter_defaults,
    _static_skip_reason,
    _strategy_config_names,
)
from quant_bt.engine.vectorized import VectorizedBacktester
from quant_strategies.core.base import StrategyConfig
from quant_strategies.strategies import STRATEGY_REGISTRY


class StrategyOptimizerTests(unittest.TestCase):
    def test_reads_only_quantx_strategy_names(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "strategies": [
                            "quantX: adx_trend",
                            "Scalping (default)",
                            "quantX: zscore_reversion",
                        ]
                    }
                ),
                encoding="utf-8",
            )

            self.assertEqual(
                _strategy_config_names(config_path),
                ["adx_trend", "zscore_reversion"],
            )

    def test_builds_bounded_local_trials(self):
        strategy_class = STRATEGY_REGISTRY["adx_trend"]

        self.assertEqual(
            _numeric_parameter_defaults(strategy_class),
            [("adx_period", 14), ("adx_threshold", 25)],
        )
        self.assertEqual(
            _candidate_params(strategy_class, 1),
            [
                (None, None, {}),
                ("adx_period", 11, {"adx_period": 11}),
                ("adx_period", 17, {"adx_period": 17}),
            ],
        )

    def test_builds_sorted_ema_ribbon_candidates(self):
        trials = _candidate_params(STRATEGY_REGISTRY["ema_ribbon_trend"], 1)

        self.assertEqual(
            [trial[1] for trial in trials[1:]],
            [[6, 10, 17, 27, 44], [10, 16, 25, 41, 66]],
        )
        self.assertTrue(
            all(
                trial[2]["ema_periods"] == sorted(trial[2]["ema_periods"])
                for trial in trials[1:]
            )
        )

    def test_bayesian_vol_regime_generates_signals(self):
        index = pd.date_range("2026-01-01", periods=400, freq="5min")
        close = pd.Series(
            100 + (pd.Series(range(400), index=index) * 0.02)
            + (pd.Series(range(400), index=index) % 7) * 0.1,
            index=index,
        )
        frame = pd.DataFrame(
            {
                "open": close,
                "high": close + 0.2,
                "low": close - 0.2,
                "close": close,
            },
            index=index,
        )
        strategy = STRATEGY_REGISTRY["bayesian_vol_regime"](
            StrategyConfig(name="bayesian_vol_regime")
        )

        result = strategy.generate_signals(frame)

        self.assertEqual(len(result), len(frame))
        self.assertIn("signal", result)
        self.assertIn("confidence", result)

    def test_detects_future_shift(self):
        self.assertTrue(
            _has_negative_shift(STRATEGY_REGISTRY["variance_risk_premium_matrix"])
        )
        self.assertFalse(_has_negative_shift(STRATEGY_REGISTRY["adx_trend"]))

    def test_rejects_strategies_missing_volume(self):
        frame = pd.DataFrame(columns=["open", "high", "low", "close"])

        self.assertIn(
            "volume",
            _static_skip_reason(
                "vwma_rsi_scalp",
                STRATEGY_REGISTRY["vwma_rsi_scalp"],
                frame,
            ),
        )

    def test_vectorized_trade_extraction_keeps_expected_trade_values(self):
        index = pd.date_range("2026-01-01", periods=5, freq="5min")
        frame = pd.DataFrame({"close": [100.0, 101.0, 102.0, 101.0, 99.0]}, index=index)
        signals = pd.Series([1, 0, 2, -1, 0], index=index)

        result = VectorizedBacktester(
            commission_bps=5.0,
            slippage_bps=2.0,
            timeframe="M5",
        ).run(frame, signals)

        self.assertEqual(len(result.trades), 2)
        self.assertEqual(result.trades.iloc[0]["entry_time"], index[0])
        self.assertEqual(result.trades.iloc[0]["exit_time"], index[2])
        self.assertAlmostEqual(result.trades.iloc[0]["net_pnl_pct"], 1.86)
        self.assertEqual(result.trades.iloc[1]["entry_time"], index[3])
        self.assertEqual(result.trades.iloc[1]["exit_time"], index[4])
        self.assertAlmostEqual(
            result.trades.iloc[1]["net_pnl_pct"],
            (2 / 101 * 100) - 0.14,
        )


if __name__ == "__main__":
    unittest.main()
