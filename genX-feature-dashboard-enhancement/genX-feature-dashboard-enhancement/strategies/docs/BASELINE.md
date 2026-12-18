# Baseline v1

**Tag:** baseline-v1
**Date:** 2026-09-28
**Purpose:** Frozen reference so we can detect regressions.

## How to reproduce

1. Checkout tag `baseline-v1`.
2. Activate env: `source .venv/bin/activate`
3. Run: `python -m backtest.run --all --report-dir backtest_reports/baseline`
4. Compare metrics in `backtest_reports/baseline/`.

## Metrics snapshot

Fill this table from the first successful baseline run.

| Strategy | Symbol | TF | Win rate | PF | Max DD % | Sharpe |
|---|---|---|---|---|---|---|
| Scalping DMI+MACD | EURUSD | M5 | | | | |
| Scalping RSI+VWMA | EURUSD | M5 | | | | |
| Trend VWMA+SOTT | EURUSD | H1 | | | | |

## Regression rule

Any new change that moves baseline metrics beyond 5% must be justified in `docs/DECISIONS.md`.