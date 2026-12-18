import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from live_trading.edge_matrix_router import EdgeMatrixRouter
from scripts.build_quantx_any_matrix import (
    ALLOW_FILENAME,
    MATRIX_NAME,
    PROB_FILENAME,
    build_cells,
    collect_trades,
    install_matrix,
)


class QuantXAnyMatrixTests(unittest.TestCase):
    def test_build_cells_pools_regimes_and_filters_weak_cells(self):
        trades = [
            {
                "strategy": "quantX: ema_ribbon_trend",
                "symbol": "FlipX 3",
                "session": "LONDON",
                "pnl": pnl,
            }
            for pnl in [2.0] * 13 + [-1.0] * 7
        ]

        cells, qualified = build_cells(
            trades,
            min_samples=20,
            min_win_rate=0.65,
            min_expected_pnl=0.0,
            multiplier=0.25,
        )

        key = "quantX: ema_ribbon_trend||FlipX 3||ANY||LONDON"
        self.assertIn(key, cells)
        self.assertEqual(cells[key]["n_historical"], 20)
        self.assertEqual(cells[key]["win_rate"], 0.65)
        self.assertEqual(len(qualified), 1)

        _, rejected = build_cells(
            trades[:10],
            min_samples=20,
            min_win_rate=0.65,
            min_expected_pnl=0.0,
            multiplier=0.25,
        )
        self.assertEqual(rejected, [])

    def test_installed_any_matrix_routes_on_strong_only_day(self):
        strategy = "quantX: ema_ribbon_trend"
        symbol = "FlipX 3"
        session = "LONDON"
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            trade_log = root / "trades.jsonl"
            records = []
            for index in range(20):
                records.append({
                    "ticket": 1000 + index,
                    "strategy": strategy,
                    "symbol": symbol,
                    "session": session,
                    "regime_new": "WEAK_TREND" if index % 2 else "RANGING",
                    "status": "closed",
                    "pnl": 2.0 if index < 14 else -1.0,
                })
            trade_log.write_text(
                "\n".join(json.dumps(record) for record in records),
                encoding="utf-8",
            )
            trades = collect_trades(trade_log, root / "no-parquet")
            cells, qualified = build_cells(
                trades,
                min_samples=20,
                min_win_rate=0.65,
                min_expected_pnl=0,
                multiplier=0.25,
            )
            prob_payload = {
                "matrix_id": MATRIX_NAME,
                "cells": cells,
            }
            allow_payload = {
                "default_action": "block",
                "allow": [
                    {
                        "strategy": cell["strategy"],
                        "symbol": cell["symbol"],
                        "regime": "ANY",
                        "session": cell["session"],
                    }
                    for cell in qualified
                ],
            }
            schedule_path = root / "matrix_rotation.json"
            schedule_path.write_text(
                json.dumps({
                    "version": "test.v1",
                    "routing": {
                        "quantX": {"STRONG_TREND_DOWN": []},
                    },
                    "day_rotation": {"Friday": ["strong"]},
                    "matrices": {},
                }),
                encoding="utf-8",
            )
            output_dir = root / "matrices"

            install_matrix(
                schedule_path,
                output_dir,
                prob_payload,
                allow_payload,
                qualified,
            )

            self.assertTrue((output_dir / PROB_FILENAME).exists())
            self.assertTrue((output_dir / ALLOW_FILENAME).exists())
            router = EdgeMatrixRouter(
                rotation_path=str(schedule_path),
                matrix_dir=str(output_dir),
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
        self.assertEqual(decision.matrix_name, MATRIX_NAME)
        self.assertEqual(decision.sample_count, 20)
        self.assertAlmostEqual(decision.win_rate, 0.7)


if __name__ == "__main__":
    unittest.main()
