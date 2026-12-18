#!/bin/bash

# Exit immediately if any command fails
set -e

echo "Creating quant_ml project structure..."

# 1. Create directory structure
mkdir -p quant_ml/data
mkdir -p quant_ml/models
mkdir -p quant_ml/ensemble
mkdir -p quant_ml/training
mkdir -p quant_ml/inference
mkdir -p quant_ml/monitoring

# 2. Create files with descriptive template comments

# Root
cat << 'EOF' > quant_ml/__init__.py
"""quant_ml package root."""
EOF

# Data module
cat << 'EOF' > quant_ml/data/dataset_builder.py
# Replay strategies → labeled dataset
EOF

cat << 'EOF' > quant_ml/data/feature_pipeline.py
# Feature engineering
EOF

cat << 'EOF' > quant_ml/data/splits.py
# Purged walk-forward
EOF

# Models module
cat << 'EOF' > quant_ml/models/base.py
# Abstract model interface
EOF

cat << 'EOF' > quant_ml/models/filter.py
# Model A: signal filtering
EOF

cat << 'EOF' > quant_ml/models/ranker.py
# Model B: signal ranking
EOF

cat << 'EOF' > quant_ml/models/regressor.py
# Model C: R-multiple regression
EOF

cat << 'EOF' > quant_ml/models/regime.py
# Model D: regime classifier
EOF

cat << 'EOF' > quant_ml/models/meta.py
# Model E: meta-labeling
EOF

# Ensemble module
cat << 'EOF' > quant_ml/ensemble/combiner.py
# Stacking + decision logic
EOF

cat << 'EOF' > quant_ml/ensemble/calibration.py
# Probability calibration
EOF

# Training module
cat << 'EOF' > quant_ml/training/trainer.py
# Walk-forward training orchestrator
EOF

cat << 'EOF' > quant_ml/training/objectives.py
# Custom losses / metrics
EOF

# Inference module
cat << 'EOF' > quant_ml/inference/engine.py
# Live inference API
EOF

# Monitoring module
cat << 'EOF' > quant_ml/monitoring/drift.py
# Feature drift detection
EOF

cat << 'EOF' > quant_ml/monitoring/performance.py
# Live performance tracking
EOF

echo "Successfully created quant_ml directory structure and files!"