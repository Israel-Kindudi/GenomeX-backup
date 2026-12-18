"""
conflict_resolver.py — Symbol-level conflict arbitration for live engine.

When multiple strategies open opposing positions on the same symbol,
this module decides which to keep and which to close.

Rules (highest priority first):
  1. Unauthorized positions → CLOSE immediately
  2. Losing positions beyond -1R → CLOSE
  3. Conflicting directions → keep highest-scored, close others
  4. Ties → keep older / larger / trend-aligned

API:
    resolver = ConflictResolver(config)
    plan = resolver.resolve(positions, regime, now)
    for ticket in plan.close_tickets:
        engine.close_position_by_ticket(ticket, reason="conflict")
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------
@dataclass
class ResolverConfig:
    """Tunable behavior for conflict resolution."""

    # Score weights (higher = more important)
    weight_multiplier: float = 1.0
    weight_age: float = 0.5
    weight_profit: float = 1.0
    weight_reliability: float = 1.0

    # Cut losses at this R-multiple regardless of score
    hard_stop_r: float = -1.0

    # If a position is profitable beyond this, protect it (close conflicts)
    protect_profit_r: float = 0.5

    # Keep the oldest position when scores are within this %
    tie_score_ratio: float = 0.05

    # If not authorized by edge router, close immediately
    enforce_edge_auth: bool = True

    # If true, log but don't act (paper-safe mode)
    dry_run: bool = False

    # Require explicit confirmation evidence before resolving conflicts.
    confirmation_only: bool = True

    # Regime → preferred direction (for tie-breaker)
    regime_direction: Dict[str, int] = field(default_factory=lambda: {
        "STRONG_TREND_UP": 1,      # prefer BUY
        "STRONG_TREND_DOWN": -1,   # prefer SELL
        "RANGING": 0,              # neutral
        "WEAK_TREND": 0,           # neutral
        "HIGH_VOL": 0,
        "LOW_VOL": 0,
    })

    # Optional: strategy → reliability score (from backtest Sharpe, -1 to +1)
    strategy_reliability: Dict[str, float] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# RESULT
# ---------------------------------------------------------------------------
@dataclass
class PositionScore:
    """Score assigned to one position."""
    ticket: int
    strategy: str
    symbol: str
    direction: str
    lot: float
    profit: float
    r_multiple: float
    age_minutes: float
    multiplier: float
    reliability: float
    authorized: bool
    final_score: float
    reasons: List[str] = field(default_factory=list)
    confirmation_state: str = "unavailable"
    confirmation_support: int = 0
    confirmation_opposition: int = 0
    confirmation_votes: List[dict] = field(default_factory=list)


@dataclass
class ResolutionPlan:
    """What to do with each position on a symbol."""
    symbol: str
    keep: List[PositionScore]
    close: List[PositionScore]
    reason: str
    dry_run: bool = False

    @property
    def close_tickets(self) -> List[int]:
        return [p.ticket for p in self.close]

    @property
    def keep_tickets(self) -> List[int]:
        return [p.ticket for p in self.keep]


# ---------------------------------------------------------------------------
# RESOLVER
# ---------------------------------------------------------------------------
class ConflictResolver:
    """Resolves opposing positions on the same symbol."""

    def __init__(self, config: Optional[ResolverConfig] = None):
        self.config = config or ResolverConfig()

    def resolve(
        self,
        positions: List[dict],
        regime: str = "UNKNOWN",
        edge_router=None,
        now: Optional[datetime] = None,
    ) -> List[ResolutionPlan]:
        """
        Resolve conflicts across all symbols.

        Args:
            positions: list of position dicts with keys:
                ticket, symbol, direction, lot, entry_price, profit,
                strategy, entry_time, size_multiplier, matrix_source
            regime: current market regime (for tie-break)
            edge_router: optional EdgeMatrixRouter for authorization check
            now: current timestamp (defaults to datetime.now())

        Returns:
            List of ResolutionPlan, one per symbol with conflicts.
            Empty list if no conflicts.
        """
        now = now or datetime.now()
        cfg = self.config

        # Group by symbol
        by_symbol: Dict[str, List[dict]] = {}
        for pos in positions:
            sym = pos.get("symbol", "UNKNOWN")
            by_symbol.setdefault(sym, []).append(pos)

        plans: List[ResolutionPlan] = []

        for symbol, symbol_positions in by_symbol.items():
            # Only resolve if there are opposing directions
            directions = set(p.get("direction", "").upper() for p in symbol_positions)
            if len(directions) <= 1:
                continue

            # Score all positions
            scores = [
                self._score_position(p, regime, edge_router, now)
                for p in symbol_positions
            ]

            # Apply resolution rules
            plan = self._decide(symbol, scores, regime)
            if plan.close:
                plans.append(plan)

        return plans

    # ----------------------------------------------------------------------
    # SCORING
    # ----------------------------------------------------------------------
    def _score_position(
        self, pos: dict, regime: str, edge_router, now: datetime
    ) -> PositionScore:
        cfg = self.config
        reasons = []

        ticket = pos.get("ticket", 0)
        symbol = pos.get("symbol", "UNKNOWN")
        direction = (pos.get("direction") or "").upper()
        lot = float(pos.get("lot", 0.1))
        entry = float(pos.get("entry_price", 0))
        profit = float(pos.get("profit", 0))
        strategy = pos.get("strategy", "unknown")
        confirmation_state = pos.get("confirmation_state", "unavailable")
        confirmation_support = int(pos.get("confirmation_support", 0))
        confirmation_opposition = int(pos.get("confirmation_opposition", 0))
        confirmation_votes = list(pos.get("confirmation_votes", []))
        if confirmation_state == "weak":
            reasons.append(
                f"weak confirmation ({confirmation_opposition} opposing, "
                f"{confirmation_support} supporting)"
            )

        # --- R-multiple
        # Use SL distance if available, else assume 1% of entry
        sl = pos.get("sl")
        if sl and entry:
            risk_per_unit = abs(entry - float(sl))
            r_per_unit = (profit / lot) / risk_per_unit if risk_per_unit > 0 else 0.0
        else:
            # Fallback: 1% of entry
            risk_per_unit = entry * 0.01
            r_per_unit = (profit / lot) / risk_per_unit if risk_per_unit > 0 else 0.0

        # --- Age in minutes
        entry_time = pos.get("entry_time")
        if isinstance(entry_time, str):
            try:
                entry_time = datetime.fromisoformat(entry_time)
            except ValueError:
                entry_time = now
        elif entry_time is None:
            entry_time = now
        age_minutes = (now - entry_time).total_seconds() / 60.0

        # --- Edge multiplier
        multiplier = float(pos.get("size_multiplier", 1.0))
        if multiplier < 1.0:
            multiplier = 1.0

        # --- Authorization
        authorized = True  # assume yes if no router
        if edge_router is not None and cfg.enforce_edge_auth:
            decision = edge_router.decide(
                strategy=strategy,
                symbol=symbol,
                regime=regime,
                session=pos.get("session", "UNKNOWN"),
                timestamp=now,
            )
            authorized = decision.allowed
            if not authorized:
                reasons.append(f"unauthorized: {decision.reason}")

        # --- Reliability
        reliability = cfg.strategy_reliability.get(strategy, 0.5)

        # --- Composite score
        age_score = self._age_score(age_minutes)
        profit_score = self._profit_score(r_per_unit)
        mult_score = self._mult_score(multiplier)
        rel_score = reliability

        final = (
            cfg.weight_multiplier * mult_score +
            cfg.weight_age * age_score +
            cfg.weight_profit * profit_score +
            cfg.weight_reliability * rel_score
        )

        # Penalty for unauthorized
        if not authorized:
            final -= 100.0  # force to bottom

        return PositionScore(
            ticket=ticket,
            strategy=strategy,
            symbol=symbol,
            direction=direction,
            lot=lot,
            profit=profit,
            r_multiple=r_per_unit,
            age_minutes=age_minutes,
            multiplier=multiplier,
            reliability=reliability,
            authorized=authorized,
            final_score=final,
            reasons=reasons,
            confirmation_state=confirmation_state,
            confirmation_support=confirmation_support,
            confirmation_opposition=confirmation_opposition,
            confirmation_votes=confirmation_votes,
        )

    # ----------------------------------------------------------------------
    # SCORE COMPONENTS (each in [0, 1])
    # ----------------------------------------------------------------------
    def _age_score(self, age_minutes: float) -> float:
        """Older positions = higher score (max at 60+ minutes)."""
        return min(age_minutes / 60.0, 1.0)

    def _profit_score(self, r_multiple: float) -> float:
        """Map R-multiple to [0, 1]. Winners high, losers low."""
        # R = -2 → 0, R = 0 → 0.5, R = +2 → 1.0
        return max(0.0, min(1.0, (r_multiple + 2.0) / 4.0))

    def _mult_score(self, multiplier: float) -> float:
        """Higher multiplier = higher score (cap at 2.0)."""
        return min(multiplier / 2.0, 1.0)

    # ----------------------------------------------------------------------
    # DECISION
    # ----------------------------------------------------------------------
    def _decide(
        self, symbol: str, scores: List[PositionScore], regime: str
    ) -> ResolutionPlan:
        cfg = self.config

        if cfg.confirmation_only:
            weak = [
                score for score in scores
                if score.confirmation_state == "weak"
                and score.confirmation_opposition > score.confirmation_support
            ]
            close = [
                weak_score for weak_score in weak
                if any(
                    score.confirmation_state == "confirmed"
                    and score.direction != weak_score.direction
                    for score in scores
                )
            ]
            if not close:
                return ResolutionPlan(
                    symbol=symbol,
                    keep=scores,
                    close=[],
                    reason="no weakly confirmed position opposed by a confirmed position",
                    dry_run=cfg.dry_run,
                )
            return ResolutionPlan(
                symbol=symbol,
                keep=[score for score in scores if score not in close],
                close=close,
                reason="close only positions with weak confirmation",
                dry_run=cfg.dry_run,
            )

        # --- Rule 1: hard stop loss
        forced_close = [
            s for s in scores
            if s.r_multiple <= cfg.hard_stop_r or not s.authorized
        ]

        # Remaining candidates
        candidates = [s for s in scores if s not in forced_close]

        if not candidates:
            # All forced close
            return ResolutionPlan(
                symbol=symbol,
                keep=[],
                close=forced_close,
                reason=f"all positions violate rules (unauthorized or R<{cfg.hard_stop_r})",
                dry_run=cfg.dry_run,
            )

        # --- Rule 2: if any candidate is profitable > protect_profit_r,
        #             close all conflicting directions
        winners = [s for s in candidates if s.r_multiple >= cfg.protect_profit_r]

        if winners:
            # Keep only winners, close everything else on the symbol
            keep = winners
            close = [s for s in candidates if s not in winners] + forced_close
            return ResolutionPlan(
                symbol=symbol,
                keep=keep,
                close=close,
                reason=f"protected winners (R>={cfg.protect_profit_r}), cut losers",
                dry_run=cfg.dry_run,
            )

        # --- Rule 3: score-based winner takes all
        candidates.sort(key=lambda s: s.final_score, reverse=True)
        best = candidates[0]

        # Tie-break: if second-best score is within tie_score_ratio
        if len(candidates) > 1:
            second = candidates[1]
            ratio = (best.final_score - second.final_score) / max(abs(best.final_score), 1e-6)
            if ratio < cfg.tie_score_ratio:
                # Tie-break: prefer older
                if second.age_minutes > best.age_minutes:
                    best = second
                # Then prefer larger size
                elif abs(second.age_minutes - best.age_minutes) < 1.0 and second.lot > best.lot:
                    best = second
                # Then prefer regime-aligned direction
                else:
                    preferred = cfg.regime_direction.get(regime, 0)
                    if preferred == 1 and best.direction != "BUY" and second.direction == "BUY":
                        best = second
                    elif preferred == -1 and best.direction != "SELL" and second.direction == "SELL":
                        best = second

        keep = [best]
        close = [s for s in candidates if s is not best] + forced_close

        return ResolutionPlan(
            symbol=symbol,
            keep=keep,
            close=close,
            reason=f"score-based winner (score={best.final_score:.2f}, "
                   f"{best.direction} {best.strategy})",
            dry_run=cfg.dry_run,
        )


# ---------------------------------------------------------------------------
# CONVENIENCE — quick render
# ---------------------------------------------------------------------------
def format_plan(plan: ResolutionPlan) -> str:
    """Human-readable single-line summary of a resolution plan."""
    prefix = "[DRY RUN]" if plan.dry_run else "[EXECUTE]"
    keep_str = ", ".join(
        f"{p.direction} {p.ticket}" for p in plan.keep
    ) if plan.keep else "NONE"
    close_str = ", ".join(
        f"{p.direction} {p.ticket}" for p in plan.close
    ) if plan.close else "NONE"

    lines = [
        f"{prefix} {plan.symbol}",
        f"  Reason: {plan.reason}",
        f"  KEEP:   {keep_str}",
        f"  CLOSE:  {close_str}",
    ]
    return "\n".join(lines)