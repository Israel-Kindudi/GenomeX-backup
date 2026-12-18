# GenX Strategies R&D Roadmap

Version: 0.1
Owner: Strategy/R&D
Status: Active
Last updated: 2026-09-28

## Scope

**In scope**
- Add new strategies as side-car modules (no edits to working strategies).
- Data mining on existing OHLC/tick data.
- Walk-forward parameter tuning.
- Event-driven simulation with realistic costs.
- Probabilistic models for P(TP before SL), EV, and sizing.
- Using public Weltrade contract specs (tick size, contract size, lot step, margin, swap, sessions, min stop distance).
- Inferring our own execution quality from our fill logs.

**Out of scope**
- Reverse-engineering Weltrade's price-generation algorithm.
- Exploiting, manipulating, or attacking broker infrastructure.
- Any ToS-violating data access.
- Guaranteed returns.

**Success definition**
Positive out-of-sample EV after costs, controlled drawdown, stable across regimes, reproducible.

## Phases

| Phase | Milestone | Target | Status |
|---|---|---|---|
| 0 | Baseline frozen | Week 1 | in progress |
| 1 | Side-car scaffolding | Week 1 | in progress |
| 2 | Feature store + DQ | Week 2-3 | pending |
| 3 | Labeling + validation | Week 3-4 | pending |
| 4 | First 2 new strategies | Week 4-6 | pending |
| 5 | Tuning + walk-forward | Week 6-8 | pending |
| 6 | Simulator + broker specs | Week 8-10 | pending |
| 7 | Probabilistic models | Week 10-12 | pending |
| 8 | Paper trading | Week 12-16 | pending |
| 9 | Shadow live | Week 16-20 | pending |
| 10 | Gradual live | Week 20+ | pending |

## Non-negotiables

1. Never edit a working strategy file.
2. Never break `BaseStrategy` contract.
3. Every new strategy returns a dict with keys: `action, entry, stop_loss, take_profit, confidence, signal_reason`.
4. Valid actions only: `BUY, SELL, CLOSE_LONG, CLOSE_SHORT, HOLD`.
5. SL/TP are ATR multiples, never hardcoded prices.
6. Insufficient data returns `HOLD`.
7. Every experiment logged in `docs/EXPERIMENTS.md`.
8. Every decision logged in `docs/DECISIONS.md`.