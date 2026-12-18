import unittest
from types import SimpleNamespace
from datetime import datetime
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
import os

from live_trading.live_trading_edgefilter_alpha import (
    LiveTradingEdgeFilterAlphaEngine,
)
from live_trading.live_trading_ml_gate_v2 import LiveTradingEngine
from live_trading.edge_matrix_router import EdgeMatrixRouter


class EdgeFilterAlphaConsensusTests(unittest.TestCase):
    @staticmethod
    def make_engine(edge_router_ready=True):
        engine = LiveTradingEdgeFilterAlphaEngine.__new__(
            LiveTradingEdgeFilterAlphaEngine
        )
        engine.min_strategy_votes = 3
        engine._edge_router_requested = edge_router_ready
        engine._edge_router_enabled = edge_router_ready
        engine.edge_router = object() if edge_router_ready else None
        return engine

    def test_exact_tie_is_sent_to_edge_filter_when_router_is_ready(self):
        engine = self.make_engine()

        consensus, details = engine._strategy_consensus(
            "BUY", {"BUY": 4, "SELL": 4}
        )

        self.assertTrue(consensus)
        self.assertTrue(details["edgefilter_alpha_tie"])
        self.assertEqual(details["required_votes"], 4)

    def test_exact_tie_fails_closed_without_edge_router(self):
        engine = self.make_engine(edge_router_ready=False)

        consensus, details = engine._strategy_consensus(
            "BUY", {"BUY": 4, "SELL": 4}
        )

        self.assertFalse(consensus)
        self.assertEqual(details["required_votes"], 5)

    def test_existing_majority_consensus_is_unchanged(self):
        engine = self.make_engine(edge_router_ready=False)

        consensus, details = engine._strategy_consensus(
            "BUY", {"BUY": 5, "SELL": 3}
        )

        self.assertTrue(consensus)
        self.assertFalse(details.get("edgefilter_alpha_tie", False))

    def test_qualified_tie_size_is_capped(self):
        engine = self.make_engine()
        engine.edgefilter_tie_size_multiplier = 0.25
        engine._log = lambda *args, **kwargs: None
        details = {"edgefilter_alpha_tie": True}
        decision = SimpleNamespace(multiplier=1.5)

        with patch.object(
            LiveTradingEngine,
            "_authorize_entry",
            return_value=(True, decision, "qualified", details),
        ):
            authorized, _, _, result = engine._authorize_entry(
                "strategy", "symbol", "BUY", {"BUY": 4, "SELL": 4}
            )

        self.assertTrue(authorized)
        self.assertEqual(result["edge_multiplier"], 0.25)
        self.assertEqual(result["alpha_consensus_mode"], "edge_qualified_tie")

    def test_missing_regime_matrix_uses_pooled_any_cell(self):
        strategy = "quantX: ema_ribbon_trend"
        symbol = "FlipX 3"
        session = "LONDON"
        cell_key = f"{strategy}||{symbol}||ANY||{session}"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "pooled_prob.json").write_text(
                json.dumps({
                    "cells": {
                        cell_key: {
                            "win_rate": 0.72,
                            "n_historical": 25,
                            "expected_pnl": 12.5,
                            "multiplier": 0.5,
                        }
                    }
                }),
                encoding="utf-8",
            )
            (root / "pooled_allow.json").write_text(
                json.dumps({"cells": {cell_key: True}}),
                encoding="utf-8",
            )
            schedule_path = root / "rotation_schedule.json"
            schedule_path.write_text(
                json.dumps({
                    "routing": {
                        "quantX": {
                            "STRONG_TREND_DOWN": [],
                            "ANY": [],
                        }
                    },
                    "day_rotation": {
                        "Friday": ["strong"],
                    },
                    "matrices": {
                        "quantX__weak__ANY": {
                            "role": "any",
                            "prob_file": "pooled_prob.json",
                            "allow_file": "pooled_allow.json",
                        }
                    },
                }),
                encoding="utf-8",
            )

            router = EdgeMatrixRouter(
                rotation_path=str(schedule_path),
                matrix_dir=temp_dir,
                verbose=False,
            )
            self.assertTrue(router.load())
            decision = router.decide(
                strategy,
                symbol,
                "STRONG_TREND_DOWN",
                session,
                timestamp=datetime(2026, 11, 13, 14),
            )

        self.assertTrue(decision.allowed)
        self.assertEqual(decision.matrix_name, "quantX__weak__ANY")
        self.assertEqual(decision.win_rate, 0.72)
        self.assertEqual(decision.sample_count, 25)

    def test_missing_matrix_can_authorize_capped_high_consensus_probe(self):
        engine = LiveTradingEdgeFilterAlphaEngine.__new__(
            LiveTradingEdgeFilterAlphaEngine
        )
        engine.enable_edge_exploration = True
        engine.min_edge_samples = 10
        engine.min_edge_win_rate = 0.65
        engine.edgefilter_missing_matrix_min_votes = 4
        engine.edgefilter_missing_matrix_min_vote_share = 0.60
        engine.edgefilter_missing_matrix_size_multiplier = 0.25
        engine.max_exploration_open_per_cell = 1
        engine.current_regime = SimpleNamespace(name="STRONG_TREND_DOWN")
        engine.current_session = "LONDON"
        engine._edge_feedback_stats = lambda _: {
            "samples": 0,
            "win_rate": None,
            "average_pnl": None,
        }
        engine._exploration_cell_open_count = lambda _: 0
        engine._log = lambda *args, **kwargs: None
        decision = SimpleNamespace(
            allowed=False,
            reason="no_matrix_for (engine=quantX, regime=STRONG_TREND_DOWN)",
        )
        details = {"action_votes": 5, "vote_share": 1.0}

        with patch.object(
            LiveTradingEngine,
            "_authorize_entry",
            return_value=(
                False,
                decision,
                decision.reason,
                details,
            ),
        ):
            authorized, _, reason, result = engine._authorize_entry(
                "quantX: ema_ribbon_trend",
                "FlipX 3",
                "SELL",
                {"BUY": 0, "SELL": 5},
            )

        self.assertTrue(authorized)
        self.assertIn("exploration probe", reason)
        self.assertEqual(result["edge_multiplier"], 0.25)
        self.assertTrue(result["edge_exploration"])

    def test_missing_matrix_probe_still_requires_minimum_votes(self):
        engine = LiveTradingEdgeFilterAlphaEngine.__new__(
            LiveTradingEdgeFilterAlphaEngine
        )
        engine.enable_edge_exploration = True
        engine.edgefilter_missing_matrix_min_votes = 4
        engine.edgefilter_missing_matrix_min_vote_share = 0.60
        decision = SimpleNamespace(
            allowed=False,
            reason="no_matrix_for (engine=quantX, regime=STRONG_TREND_DOWN)",
        )
        details = {"action_votes": 3, "vote_share": 1.0}

        with patch.object(
            LiveTradingEngine,
            "_authorize_entry",
            return_value=(False, decision, decision.reason, details),
        ):
            authorized, _, reason, _ = engine._authorize_entry(
                "quantX: ema_ribbon_trend",
                "FlipX 3",
                "SELL",
                {"BUY": 0, "SELL": 3},
            )

        self.assertFalse(authorized)
        self.assertIn("requires 4 votes", reason)

    def test_undersampled_allowed_cell_uses_capped_probe(self):
        engine = LiveTradingEdgeFilterAlphaEngine.__new__(
            LiveTradingEdgeFilterAlphaEngine
        )
        engine.enable_edge_exploration = True
        engine.min_edge_samples = 10
        engine.min_edge_win_rate = 0.65
        engine.edgefilter_missing_matrix_min_votes = 4
        engine.edgefilter_missing_matrix_min_vote_share = 0.60
        engine.edgefilter_missing_matrix_size_multiplier = 0.25
        engine.max_exploration_open_per_cell = 1
        engine.current_regime = SimpleNamespace(name="WEAK_TREND")
        engine.current_session = "LONDON"
        engine._edge_feedback_stats = lambda _: {
            "samples": 0,
            "win_rate": None,
            "average_pnl": None,
        }
        engine._exploration_cell_open_count = lambda _: 0
        engine._log = lambda *args, **kwargs: None
        decision = SimpleNamespace(
            allowed=True,
            reason="",
        )
        details = {"action_votes": 5, "vote_share": 1.0}

        with patch.object(
            LiveTradingEngine,
            "_authorize_entry",
            return_value=(
                False,
                decision,
                "exact probability cell missing or undersampled",
                details,
            ),
        ):
            authorized, _, reason, result = engine._authorize_entry(
                "quantX: ema_ribbon_trend",
                "FlipX 3",
                "SELL",
                {"BUY": 0, "SELL": 5},
            )

        self.assertTrue(authorized)
        self.assertIn("undersampled-cell exploration probe", reason)
        self.assertEqual(result["edge_multiplier"], 0.25)
        self.assertEqual(
            result["alpha_consensus_mode"],
            "undersampled_cell_exploration",
        )


class EdgeMatrixWeekendTradingTests(unittest.TestCase):
    def _write_schedule(self, root, weekend_enabled=False, phases=None):
        prob_file = "weekend_prob.json"
        allow_file = "weekend_allow.json"
        (root / prob_file).write_text(
            json.dumps({"cells": {
                "quantX: ema_ribbon_trend||FlipX 3||ANY||LONDON": {
                    "win_rate": 0.70,
                    "n_historical": 20,
                    "multiplier": 0.25,
                }
            }}),
            encoding="utf-8",
        )
        (root / allow_file).write_text(
            json.dumps({"allow": [{
                "strategy": "quantX: ema_ribbon_trend",
                "symbol": "FlipX 3",
                "regime": "ANY",
                "session": "LONDON",
            }]}),
            encoding="utf-8",
        )
        schedule = {
            "weekend_trading": {"enabled": weekend_enabled},
            "routing": {
                "quantX": {"ANY": ["weekend_quantX"]},
                "legacy": {},
            },
            "day_rotation": {
                "Monday": ["strong"],
                "Saturday": phases or [],
                "Sunday": phases or [],
            },
            "matrices": {
                "weekend_quantX": {
                    "role": "primary",
                    "prob_file": prob_file,
                    "allow_file": allow_file,
                }
            },
        }
        schedule_path = root / "rotation_schedule.json"
        schedule_path.write_text(json.dumps(schedule), encoding="utf-8")
        return schedule_path

    def test_weekend_trading_is_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            schedule_path = self._write_schedule(root, weekend_enabled=False, phases=["strong"])
            router = EdgeMatrixRouter(
                rotation_path=str(schedule_path),
                matrix_dir=str(root),
                verbose=False,
            )
            self.assertTrue(router.load())
            decision = router.decide(
                "quantX: ema_ribbon_trend",
                "FlipX 3",
                "ANY",
                "LONDON",
                timestamp=datetime(2026, 11, 21, 12),
            )
        self.assertFalse(decision.allowed)
        self.assertIn("no_active_phase_today", decision.reason)

    def test_environment_can_explicitly_activate_weekends(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            schedule_path = self._write_schedule(root, weekend_enabled=False, phases=["strong"])
            with patch.dict(os.environ, {"GENX_WEEKEND_TRADING": "1"}):
                router = EdgeMatrixRouter(
                    rotation_path=str(schedule_path),
                    matrix_dir=str(root),
                    verbose=False,
                )
                self.assertTrue(router.load())
                decision = router.decide(
                    "quantX: ema_ribbon_trend",
                    "FlipX 3",
                    "ANY",
                    "LONDON",
                    timestamp=datetime(2026, 11, 21, 12),
                )
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.matrix_name, "weekend_quantX")


if __name__ == "__main__":
    unittest.main()
