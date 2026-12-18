"""
dna_context.py
Load DNA JSON files, extract 31 normalized features, cache the results.

The DNA files are located in:
    C:\\Users\\PC\\GenomeX\\genX-feature-dashboard-enhancement\\genX-feature-dashboard-enhancement\\dna_results

Feature selection (31 total):
  Chromosome I  (Distribution): skewness, excess_kurtosis, cvar_95        [3]
  Chromosome II (Memory):       lag_1, lag_5, hurst, dfa, ljung_pvalue    [5]
  Chromosome III(Volatility):   realized_vol, rolling_vol_20,
                                ewma_vol, atr, vol_of_vol, persistence    [6]
  Chromosome IV (Jumps):        jump_intensity, waiting_cv, asym,
                                rate_3, rate_4, rate_5                    [6]
  Chromosome VI (Info):         shannon, perm_entropy, lz, predictability[4]
  Chromosome VII(Structure):    avg_trend, ou_theta, ou_half,
                                swing_mean, swing_std                    [5]
  Strategy affinity:            MR, TF, Scalp, MM, Mom, Breakout          [6]  -- normalized 0-1
  Overall:                      overall_score                             [1]
                                                                        ----
                                                                          36
  Truncated to 31 (dropping redundant rolling_vol_20, ewma, swing_mean)
"""

import json
import numpy as np
from pathlib import Path
from functools import lru_cache

DNA_DIR = Path(r"C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement\dna_results")

CONTEXT_DIM = 34


def _safe_get(d, *keys, default=0.0):
    """Nested dict get with default."""
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k, default)
    try:
        return float(d) if d is not None else default
    except (ValueError, TypeError):
        return default


def _normalize(value, lo, hi):
    """Clip and normalize value into [0, 1]."""
    if hi == lo:
        return 0.0
    return float(np.clip((value - lo) / (hi - lo), 0.0, 1.0))


def find_dna_file(instrument_key):
    """
    Find the DNA file for a given instrument key.
    instrument_key = 'BreakX_600' -> looks for 'BreakX 600_PERIOD_M1_data_M1_DNA.json'

    Returns path or None.
    """
    # Convert underscore to space
    instrument_name = instrument_key.replace("_", " ")

    # Search in DNA_DIR for a file starting with instrument_name
    candidates = list(DNA_DIR.glob(f"{instrument_name}*_DNA.json"))

    if not candidates:
        # Try family-only match (e.g. FiboX has no param)
        family = instrument_name.split(" ")[0]
        candidates = list(DNA_DIR.glob(f"{family}*_DNA.json"))

    if not candidates:
        return None

    # Prefer M1, then M5
    m1 = [c for c in candidates if "_M1_" in c.name]
    if m1:
        return m1[0]
    return candidates[0]


def extract_dna_features(dna_json):
    """
    Extract 31 numeric features from a DNA JSON dict.
    Returns normalized np.array of shape (31,).
    """
    dna = dna_json.get("dna", dna_json)
    scores = dna_json.get("scores", {})

    feats = []

    # --- Chromosome I: Distribution (3) ---
    c1 = dna.get("chromosome_i", {})
    feats.append(_normalize(_safe_get(c1, "skewness"), -3.0, 3.0))
    feats.append(_normalize(_safe_get(c1, "excess_kurtosis"), 0.0, 50.0))
    feats.append(_normalize(_safe_get(c1, "cvar_95"), -10.0, 0.0))

    # --- Chromosome II: Memory (5) ---
    c2 = dna.get("chromosome_ii", {})
    acf = c2.get("autocorrelation", {})
    feats.append(_normalize(_safe_get(acf, "lag_1"), -1.0, 1.0))
    feats.append(_normalize(_safe_get(acf, "lag_5"), -1.0, 1.0))
    feats.append(_normalize(_safe_get(c2, "hurst_exponent"), 0.0, 1.0))
    feats.append(_normalize(_safe_get(c2, "dfa_exponent"), 0.0, 1.0))
    feats.append(_normalize(_safe_get(c2, "ljung_box_pvalue"), 0.0, 1.0))

    # --- Chromosome III: Volatility (4 after dropping redundant) ---
    c3 = dna.get("chromosome_iii", {})
    feats.append(_normalize(_safe_get(c3, "realized_vol"), 0.0, 2.0))
    feats.append(_normalize(_safe_get(c3, "atr"), 0.0, 50.0))
    feats.append(_normalize(_safe_get(c3, "vol_of_vol"), 0.0, 1.0))
    feats.append(_normalize(_safe_get(c3, "vol_persistence"), 0.0, 1.0))

    # --- Chromosome IV: Jumps (6) ---
    c4 = dna.get("chromosome_iv", {})
    feats.append(_normalize(_safe_get(c4, "jump_intensity"), 0.0, 0.1))
    feats.append(_normalize(_safe_get(c4, "waiting_time_cv"), 0.0, 3.0))
    feats.append(_normalize(_safe_get(c4, "jump_asymmetry"), -1.0, 1.0))
    js = c4.get("jump_stats", {})
    feats.append(_normalize(_safe_get(js, "threshold_3", "rate"), 0.0, 20.0))
    feats.append(_normalize(_safe_get(js, "threshold_4", "rate"), 0.0, 20.0))
    feats.append(_normalize(_safe_get(js, "threshold_5", "rate"), 0.0, 20.0))

    # --- Chromosome VI: Information (4) ---
    c6 = dna.get("chromosome_vi", {})
    feats.append(_normalize(_safe_get(c6, "normalized_entropy"), 0.0, 1.0))
    feats.append(_normalize(_safe_get(c6, "permutation_entropy"), 0.0, 1.0))
    feats.append(_normalize(_safe_get(c6, "lz_complexity"), 0.0, 1.0))
    feats.append(_normalize(_safe_get(c6, "predictability"), 0.0, 100.0))

    # --- Chromosome VII: Structure (5) ---
    c7 = dna.get("chromosome_vii", {})
    feats.append(_normalize(_safe_get(c7, "avg_trend_length"), 0.0, 100.0))
    feats.append(_normalize(_safe_get(c7, "ou_theta"), 0.0, 0.01))
    feats.append(_normalize(_safe_get(c7, "ou_half_life"), 0.0, 20000.0))
    feats.append(_normalize(_safe_get(c7, "swing_mean"), 0.0, 50.0))
    feats.append(_normalize(_safe_get(c7, "swing_std"), 0.0, 50.0))

    # --- Strategy affinity (6) ---
    affinity = dna.get("strategy_affinity", {})
    feats.append(_normalize(_safe_get(affinity, "Mean Reversion"), 0.0, 100.0))
    feats.append(_normalize(_safe_get(affinity, "Trend Following"), 0.0, 100.0))
    feats.append(_normalize(_safe_get(affinity, "Scalping"), 0.0, 100.0))
    feats.append(_normalize(_safe_get(affinity, "Market Making"), 0.0, 100.0))
    feats.append(_normalize(_safe_get(affinity, "Momentum"), 0.0, 100.0))
    feats.append(_normalize(_safe_get(affinity, "Breakout"), 0.0, 100.0))

    # --- Overall score (1) ---
    feats.append(_normalize(_safe_get(dna, "overall_score"), 0.0, 100.0))

    arr = np.array(feats, dtype=np.float32)
    assert arr.shape[0] == CONTEXT_DIM, f"Expected {CONTEXT_DIM}, got {arr.shape[0]}"
    return arr


@lru_cache(maxsize=64)
def load_dna_context(instrument_key):
    """
    Load DNA context vector for an instrument.
    instrument_key: e.g. 'BreakX_600', 'GainX_999', 'FiboX'
    Returns np.array of shape (31,), zeros if DNA not found.
    """
    dna_path = find_dna_file(instrument_key)
    if dna_path is None:
        # Return zeros as neutral context
        return np.zeros(CONTEXT_DIM, dtype=np.float32)

    try:
        with open(dna_path, "r", encoding="utf-8") as fh:
            dna_json = json.load(fh)
        return extract_dna_features(dna_json)
    except Exception as e:
        print(f"Warning: failed to load DNA for {instrument_key}: {e}")
        return np.zeros(CONTEXT_DIM, dtype=np.float32)


def list_available_dna():
    """Return list of all DNA files available."""
    return sorted(DNA_DIR.glob("*_DNA.json"))


if __name__ == "__main__":
    # Test
    print(f"DNA directory: {DNA_DIR}")
    print(f"Found {len(list_available_dna())} DNA files\n")

    for key in ["BreakX_600", "BreakX_1200", "GainX_999", "FiboX", "FlipX_1"]:
        ctx = load_dna_context(key)
        nz = np.count_nonzero(ctx)
        print(f"{key:<15} → {nz} non-zero features / {CONTEXT_DIM}")