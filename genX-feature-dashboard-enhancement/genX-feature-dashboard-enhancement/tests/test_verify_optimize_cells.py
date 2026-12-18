import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from scripts.verify_optimize_cells import (
    _decision_matches_cell,
    _matching_quantx_decisions,
    build_parser,
    load_live_session_trades,
    merge_live_sessions,
    normalized_timestamp,
)


class VerifyOptimizeCellsTests(unittest.TestCase):
    def test_quant_model_is_an_alias_for_quantx_model_directory(self):
        args = build_parser().parse_args(["--quant-model", "models\\latest"])
        self.assertEqual(args.quantx_model_dir, Path("models\\latest"))

        legacy_args = build_parser().parse_args(
            ["--quantx-model-dir", "models\\legacy"],
        )
        self.assertEqual(legacy_args.quantx_model_dir, Path("models\\legacy"))

    def test_quantx_decision_must_match_selected_strategy_and_bar_cell(self):
        timestamp = pd.Timestamp("2026-11-16 12:00:00")
        lookup = {
            normalized_timestamp(timestamp): ("WEAK_TREND", "LONDON"),
        }
        candidate = {
            "strategy": "quantX: vwma_rsi_scalp",
            "regime": "WEAK_TREND",
            "session": "LONDON",
        }
        decision = pd.Series({
            "strategy": "vwma_rsi_scalp",
            "timestamp": timestamp,
        })

        self.assertTrue(_decision_matches_cell(decision, candidate, lookup))
        candidate["session"] = "ASIAN"
        self.assertFalse(_decision_matches_cell(decision, candidate, lookup))

    def test_inference_decisions_are_limited_to_selected_cells(self):
        timestamp = pd.Timestamp("2026-11-16 12:00:00")
        lookup = {
            normalized_timestamp(timestamp): ("WEAK_TREND", "LONDON"),
        }
        candidate = {
            "strategy": "quantX: vwma_rsi_scalp",
            "regime": "WEAK_TREND",
            "session": "LONDON",
        }
        decisions = pd.DataFrame([
            {
                "strategy": "vwma_rsi_scalp",
                "timestamp": timestamp,
                "take_trade": True,
            },
            {
                "strategy": "other_strategy",
                "timestamp": timestamp,
                "take_trade": True,
            },
            {
                "strategy": "vwma_rsi_scalp",
                "timestamp": timestamp + pd.Timedelta(minutes=5),
                "take_trade": True,
            },
        ])

        matched = _matching_quantx_decisions(decisions, candidate, lookup)

        self.assertEqual(len(matched), 1)
        self.assertEqual(matched.iloc[0]["strategy"], "vwma_rsi_scalp")

    def test_live_trade_ticket_identity_is_scoped_to_session(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for session, strategy in (
                ("session_one", "quantX: first"),
                ("session_two", "quantX: second"),
            ):
                session_dir = root / session
                session_dir.mkdir()
                (session_dir / "trades.json").write_text(
                    json.dumps([{
                        "ticket": 123,
                        "strategy": strategy,
                        "symbol": "EURUSD",
                        "regime_new": "WEAK_TREND",
                        "session": "LONDON",
                        "status": "closed",
                        "pnl": 5.0,
                    }]),
                    encoding="utf-8",
                )

            trades = load_live_session_trades(root)

        self.assertEqual(len(trades), 2)
        self.assertEqual(set(trades["strategy"]), {"quantX: first", "quantX: second"})

    def test_live_labels_repair_invalid_session_on_existing_coverage_ticket(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            session_dir = root / "session_one"
            session_dir.mkdir()
            (session_dir / "trades.json").write_text(
                json.dumps([{
                    "ticket": 123,
                    "strategy": "quantX: first",
                    "symbol": "EURUSD",
                    "regime_new": "WEAK_TREND",
                    "session": "LONDON",
                    "status": "closed",
                    "pnl": 5.0,
                }]),
                encoding="utf-8",
            )
            coverage = pd.DataFrame([{
                "ticket": 123,
                "session_id": "session_one",
                "strategy": "quantX: first",
                "symbol": "EURUSD",
                "regime_new": "WEAK_TREND",
                "session": "UNKNOWN",
                "pnl": 5.0,
            }])

            merged, live_count, added_count = merge_live_sessions(coverage, root)

        self.assertEqual(live_count, 1)
        self.assertEqual(added_count, 0)
        self.assertEqual(merged.loc[0, "regime_new"], "WEAK_TREND")
        self.assertEqual(merged.loc[0, "session"], "LONDON")


if __name__ == "__main__":
    unittest.main()
