# GenX Audit Tool

A standalone audit and integrity checker for the GenX (SYNTHX) trading platform.

## What it does

Reads GenX's outputs (backtests, optimization, live sessions, ML models, DNA)
and produces a comprehensive audit report covering:

- Data integrity (missing/malformed records)
- Trade consistency (PnL sanity, price anomalies, timing)
- Optimization quality (GA convergence, overfitting risk)
- Live vs backtest performance delta
- ML model metrics and drift
- Portfolio risk metrics

## Installation

```bash
git clone <this-repo> genx-audit
cd genx-audit
python -m venv venv
source venv/bin/activate  # or venv\Scripts\activate
pip install -r requirements.txt

# Full audit
python -m audit.cli

# Specific checks
python -m audit.cli --checks data_integrity,trade_consistency

# Export report
python -m audit.cli --output reports/audit_YYYYMMDD.html --format html
python -m audit.cli --output reports/audit.json --format json