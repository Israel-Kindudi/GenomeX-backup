#!/usr/bin/env bash

# Create directory tree
mkdir -p quant_bt/{data,core,execution,portfolio,engine,analysis,adapters}

# Create empty files
touch quant_bt/__init__.py
touch quant_bt/data/__init__.py quant_bt/data/mt5_loader.py quant_bt/data/file_scanner.py quant_bt/data/resampler.py quant_bt/data/validator.py
touch quant_bt/core/events.py quant_bt/core/position.py quant_bt/core/order.py quant_bt/core/clock.py
touch quant_bt/execution/simulator.py quant_bt/execution/costs.py quant_bt/execution/fills.py
touch quant_bt/portfolio/manager.py quant_bt/portfolio/risk.py quant_bt/portfolio/accounting.py
touch quant_bt/engine/base.py quant_bt/engine/vectorized.py quant_bt/engine/event_driven.py
touch quant_bt/analysis/metrics.py quant_bt/analysis/trades.py quant_bt/analysis/regime.py quant_bt/analysis/report.py
touch quant_bt/adapters/rule_strategy.py quant_bt/adapters/ml_ensemble.py
touch quant_bt/cli.py

echo "quant_bt structure created successfully!"