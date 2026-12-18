import unittest

import pandas as pd

from quant_bt.evolution_optimizer import (
    _ensure_session_labels,
    evolve,
    optimize_strategy_contexts,
    robust_profit_factor_fitness,
)
from quant_strategies.strategies import STRATEGY_REGISTRY


class EvolutionOptimizerTests(unittest.TestCase):
    def test_ga_and_de_are_seeded_and_optimize_joint_parameters(self):
        strategy_class = STRATEGY_REGISTRY["adx_trend"]

        def objective(params):
            return -(
                (params["adx_period"] - 11) ** 2
                + (params["adx_threshold"] - 20) ** 2
            )

        for algorithm in ("ga", "de"):
            first = evolve(
                objective,
                strategy_class,
                algorithm,
                population_size=8,
                generations=5,
                seed=19,
            )
            second = evolve(
                objective,
                strategy_class,
                algorithm,
                population_size=8,
                generations=5,
                seed=19,
            )
            self.assertEqual(first.params, second.params)
            self.assertIn("adx_period", first.params)
            self.assertIn("adx_threshold", first.params)
            self.assertGreater(first.evaluations, 1)

    def test_de_requires_minimum_population(self):
        with self.assertRaisesRegex(ValueError, "population_size >= 4"):
            evolve(lambda params: 0.0, STRATEGY_REGISTRY["adx_trend"], "de",
                   population_size=3)

    def test_fitness_rejects_low_trade_counts(self):
        metrics = {
            "trades": 2,
            "profit_factor": 2.0,
            "max_drawdown_pct": -5.0,
        }
        self.assertEqual(
            robust_profit_factor_fitness(metrics, metrics, 3, 3),
            -1e9,
        )

    def test_missing_sessions_use_live_utc_boundaries(self):
        index = pd.to_datetime(
            [
                "2026-01-01 07:55",
                "2026-01-01 08:00",
                "2026-01-01 13:00",
                "2026-01-01 17:00",
                "2026-01-01 21:00",
            ]
        )
        frame = _ensure_session_labels(pd.DataFrame(index=index))

        self.assertEqual(
            frame["session"].tolist(),
            ["ASIAN", "LONDON", "NY_OVERLAP", "NY_AFTERNOON", "DEAD_ZONE"],
        )

    def test_existing_session_labels_are_preserved_and_nulls_filled(self):
        index = pd.to_datetime(["2026-01-01 10:00", "2026-01-01 14:00"])
        frame = pd.DataFrame({"session": ["custom_session", None]}, index=index)

        labeled = _ensure_session_labels(frame)

        self.assertEqual(
            labeled["session"].tolist(), ["custom_session", "NY_OVERLAP"]
        )

    def test_context_optimizer_derives_sessions_for_unlabeled_input(self):
        frame = pd.DataFrame(
            index=pd.date_range("2026-01-01", periods=99, freq="5min")
        )

        with self.assertRaisesRegex(ValueError, "at least 100 bars"):
            optimize_strategy_contexts(frame, "adx_trend", "TEST", "M5")


if __name__ == "__main__":
    unittest.main()
