# Architecture Decision Records

## ADR-001 — Side-car strategy architecture
**Date:** 2026-09-28
**Status:** Accepted
**Context:** Existing strategies work. Refactoring risks regression.
**Decision:** New strategies live in `strategies/new/` and research code in `strategies/research/`. Existing files untouched. Registration via `strategies/registry_addons.py`.
**Consequences:** Slight duplication of imports; no regression risk. Old and new can coexist.

## ADR-002 — Broker specs source
**Date:** 2026-09-28
**Status:** Accepted
**Context:** Need realistic simulation.
**Decision:** Use only public Weltrade contract specifications plus our own execution logs. No reverse-engineering of price generation.
**Consequences:** Simulation realistic but not predictive of broker internals. Legal and ToS safe.

## ADR-003 — Probabilistic layer
**Date:** 2026-09-28
**Status:** Accepted
**Context:** Deterministic signals ignore uncertainty.
**Decision:** Every new strategy is gated by a calibrated P(TP before SL) model. Trade only if EV > 0 after costs.
**Consequences:** Fewer trades, higher quality. Requires labeling + walk-forward.