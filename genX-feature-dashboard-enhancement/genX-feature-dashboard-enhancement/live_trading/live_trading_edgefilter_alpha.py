"""Edge-filtered alpha variant of the live trading engine.

The router can use a configured pooled ANY matrix when a regime-specific
matrix is absent. If no matrix route exists, only high-consensus, capped
exploration probes may collect regime-specific outcomes.
"""

import math
import sys
from pathlib import Path
from typing import Optional

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_FEATURE_ROOT = _PROJECT_ROOT / "feature"
for _path in (_PROJECT_ROOT, _FEATURE_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

for _stream in (sys.stdout, sys.stderr):
    encoding = getattr(_stream, "encoding", None)
    if (
        hasattr(_stream, "reconfigure")
        and (encoding or "").lower() != "utf-8"
    ):
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")

from live_trading.live_trading_ml_gate_v2 import LiveTradingEngine


class LiveTradingEdgeFilterAlphaEngine(LiveTradingEngine):
    """Require a validated exact-cell edge to resolve balanced vote ties."""

    def __init__(
        self,
        *args,
        edgefilter_tie_size_multiplier: float = 0.25,
        edgefilter_missing_matrix_min_votes: int = 4,
        edgefilter_missing_matrix_min_vote_share: float = 0.60,
        edgefilter_missing_matrix_size_multiplier: float = 0.25,
        **kwargs,
    ):
        self.edgefilter_tie_size_multiplier = self._validate_size_multiplier(
            "edgefilter_tie_size_multiplier", edgefilter_tie_size_multiplier
        )
        if (
            isinstance(edgefilter_missing_matrix_min_votes, bool)
            or not isinstance(edgefilter_missing_matrix_min_votes, int)
            or edgefilter_missing_matrix_min_votes < 1
        ):
            raise ValueError("edgefilter_missing_matrix_min_votes must be >= 1")
        if (
            isinstance(edgefilter_missing_matrix_min_vote_share, bool)
            or not isinstance(edgefilter_missing_matrix_min_vote_share, (int, float))
            or not math.isfinite(edgefilter_missing_matrix_min_vote_share)
            or not 0.5 <= edgefilter_missing_matrix_min_vote_share <= 1
        ):
            raise ValueError(
                "edgefilter_missing_matrix_min_vote_share must be between 0.5 and 1"
            )
        self.edgefilter_missing_matrix_min_votes = edgefilter_missing_matrix_min_votes
        self.edgefilter_missing_matrix_min_vote_share = float(
            edgefilter_missing_matrix_min_vote_share
        )
        self.edgefilter_missing_matrix_size_multiplier = self._validate_size_multiplier(
            "edgefilter_missing_matrix_size_multiplier",
            edgefilter_missing_matrix_size_multiplier,
        )
        super().__init__(*args, **kwargs)

    @staticmethod
    def _validate_size_multiplier(name: str, value: float) -> float:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0.1 <= value <= 0.5
        ):
            raise ValueError(f"{name} must be between 0.1 and 0.5")
        return float(value)

    def _strategy_consensus(self, action, direction_votes):
        consensus, details = super()._strategy_consensus(action, direction_votes)
        if consensus:
            return consensus, details

        action_votes = details["action_votes"]
        opposing_votes = details["opposing_votes"]
        edge_filter_ready = (
            self._edge_router_requested
            and self._edge_router_enabled
            and self.edge_router is not None
        )
        if (
            action_votes == opposing_votes
            and action_votes >= self.min_strategy_votes
            and edge_filter_ready
        ):
            details["required_votes"] = action_votes
            details["edgefilter_alpha_tie"] = True
            return True, details

        return consensus, details

    def _authorize_entry(self, strategy_name, symbol, action, direction_votes):
        authorized, decision, reason, details = super()._authorize_entry(
            strategy_name, symbol, action, direction_votes
        )
        decision_reason = getattr(decision, "reason", "")
        if not authorized and (
            decision_reason.startswith("no_matrix_for")
            or (
                decision is not None
                and decision.allowed
                and reason == "exact probability cell missing or undersampled"
            )
        ):
            return self._authorize_missing_matrix_probe(
                strategy_name,
                symbol,
                action,
                decision,
                details,
                reason,
                missing_matrix=decision_reason.startswith("no_matrix_for"),
            )
        if not authorized or not details.get("edgefilter_alpha_tie"):
            return authorized, decision, reason, details

        edge_multiplier = details.get("edge_multiplier")
        if edge_multiplier is None:
            edge_multiplier = getattr(decision, "multiplier", None)
        if (
            isinstance(edge_multiplier, bool)
            or not isinstance(edge_multiplier, (int, float))
            or not math.isfinite(edge_multiplier)
            or edge_multiplier <= 0
        ):
            return (
                False,
                decision,
                "edge-qualified tie has no valid position-size multiplier",
                details,
            )

        applied_multiplier = min(
            float(edge_multiplier),
            self.edgefilter_tie_size_multiplier,
        )
        details["edge_multiplier"] = applied_multiplier
        details["alpha_consensus_mode"] = "edge_qualified_tie"
        details["alpha_tie_size_multiplier"] = applied_multiplier
        self._log(
            f"EDGEFILTER ALPHA: exact-cell edge qualified balanced votes for "
            f"{strategy_name} {action} on {symbol}; "
            f"size_factor={applied_multiplier:.2f}"
        )
        return (
            True,
            decision,
            "balanced votes qualified by exact-cell edge; reduced position size",
            details,
        )

    def _authorize_missing_matrix_probe(
        self,
        strategy_name,
        symbol,
        action,
        decision,
        vote_details,
        reason,
        *,
        missing_matrix: bool,
    ):
        action_votes = vote_details["action_votes"]
        vote_share = vote_details["vote_share"]
        if not self.enable_edge_exploration:
            return False, decision, reason, vote_details
        if (
            action_votes < self.edgefilter_missing_matrix_min_votes
            or vote_share < self.edgefilter_missing_matrix_min_vote_share
        ):
            return False, decision, (
                f"{reason}; missing-matrix probe requires "
                f"{self.edgefilter_missing_matrix_min_votes} votes and "
                f"{self.edgefilter_missing_matrix_min_vote_share:.0%} vote share"
            ), vote_details

        regime_name = self.current_regime.name if self.current_regime else "UNKNOWN"
        session_name = self.current_session or "UNKNOWN"
        edge_cell_key = self._edge_cell_key(
            strategy_name, symbol, regime_name, session_name
        )
        feedback = self._edge_feedback_stats(edge_cell_key)
        if feedback["samples"] >= self.min_edge_samples:
            if (
                feedback["win_rate"] < self.min_edge_win_rate
                or feedback["average_pnl"] <= 0
            ):
                return False, decision, (
                    f"missing-matrix live feedback below threshold: "
                    f"win_rate={feedback['win_rate']:.1%}, "
                    f"average_pnl={feedback['average_pnl']:+.2f}, "
                    f"samples={feedback['samples']}"
                ), vote_details
            vote_details.update({
                "edge_mode": "learned_feedback",
                "edge_exploration": False,
                "edge_cell_key": edge_cell_key,
                "edge_win_rate": feedback["win_rate"],
                "edge_sample_count": feedback["samples"],
                "edge_expected_pnl": feedback["average_pnl"],
                "edge_multiplier": self.edgefilter_missing_matrix_size_multiplier,
                "alpha_consensus_mode": "missing_matrix_learned_feedback",
            })
            return (
                True,
                decision,
                "missing-matrix cell qualified by live feedback; reduced position size",
                vote_details,
            )

        if (
            self._exploration_cell_open_count(edge_cell_key)
            >= self.max_exploration_open_per_cell
        ):
            return False, decision, (
                "edge exploration cell already has its open-position limit"
            ), vote_details

        probe_mode = (
            "missing_matrix_exploration"
            if missing_matrix
            else "undersampled_cell_exploration"
        )
        vote_details.update({
            "edge_mode": "exploration",
            "edge_exploration": True,
            "edge_cell_key": edge_cell_key,
            "edge_win_rate": feedback["win_rate"],
            "edge_sample_count": feedback["samples"],
            "edge_expected_pnl": feedback["average_pnl"],
            "edge_multiplier": self.edgefilter_missing_matrix_size_multiplier,
            "alpha_consensus_mode": probe_mode,
        })
        self._log(
            f"EDGEFILTER ALPHA EXPLORATION ({probe_mode}): {edge_cell_key}; "
            f"votes={action_votes} share={vote_share:.0%}; "
            f"size_factor={self.edgefilter_missing_matrix_size_multiplier:.2f}"
        )
        probe_reason = (
            "high-consensus missing-matrix exploration probe; reduced position size"
            if missing_matrix
            else "high-consensus undersampled-cell exploration probe; reduced position size"
        )
        return (
            True,
            decision,
            probe_reason,
            vote_details,
        )


__all__ = ["LiveTradingEdgeFilterAlphaEngine"]
