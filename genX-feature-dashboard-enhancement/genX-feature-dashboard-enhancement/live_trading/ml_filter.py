"""
Drop-in ML filter for the live trading engine.
Loads per-symbol predictors and returns a win probability for a trade.
"""

import os
import sys
import pickle
import json
import numpy as np
import time

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)


class MLFilter:
    def __init__(self, models_dir="trade_models/per_symbol", threshold=0.55, verbose=False):
        self.models_dir = models_dir
        self.threshold = threshold
        self.verbose = verbose
        self.models = {}       # {symbol: (model, scaler, feature_cols, accuracy)}
        self.stats = {
            'accepted': 0,
            'rejected': 0,
            'missing': 0,
            'errors': 0,
        }
        self.latencies = []    # rolling latency (ms)

    def _log(self, msg):
        if self.verbose:
            print(msg)

    def _load_symbol(self, symbol):
        safe = symbol.replace(' ', '_').replace('/', '_')
        m_file = os.path.join(self.models_dir, f"{safe}_model.pkl")
        s_file = os.path.join(self.models_dir, f"{safe}_scaler.pkl")
        meta_file = os.path.join(self.models_dir, f"{safe}_meta.json")

        if not (os.path.exists(m_file) and os.path.exists(s_file) and os.path.exists(meta_file)):
            return None

        try:
            with open(m_file, 'rb') as f:
                model = pickle.load(f)
            with open(s_file, 'rb') as f:
                scaler = pickle.load(f)
            with open(meta_file, 'r') as f:
                meta = json.load(f)
            return (model, scaler, meta['feature_cols'], meta.get('accuracy', 0.0))
        except Exception as e:
            self._log(f"Error loading model for {symbol}: {e}")
            return None

    def predict(self, symbol, trade_features):
        """Return win probability, or None if no model exists for this symbol."""
        t0 = time.time()
        if symbol not in self.models:
            loaded = self._load_symbol(symbol)
            if loaded is None:
                self.stats['missing'] += 1
                return None
            self.models[symbol] = loaded

        model, scaler, cols, _ = self.models[symbol]
        try:
            x = np.array([trade_features.get(c, 0) or 0 for c in cols]).reshape(1, -1)
            x = scaler.transform(x)
            prob = float(model.predict_proba(x)[0, 1])
            self.latencies.append((time.time() - t0) * 1000)
            if len(self.latencies) > 100:
                self.latencies = self.latencies[-100:]
            return prob
        except Exception as e:
            self.stats['errors'] += 1
            self._log(f"Prediction error for {symbol}: {e}")
            return None

    def accept(self, symbol, trade_features):
        """Return True if trade passes the filter (or no model exists)."""
        prob = self.predict(symbol, trade_features)
        if prob is None:
            return True  # fail open: no model → allow
        if prob >= self.threshold:
            self.stats['accepted'] += 1
            self._log(f"🧠 ACCEPT {symbol}: prob={prob:.3f}")
            return True
        self.stats['rejected'] += 1
        self._log(f"🧠 REJECT {symbol}: prob={prob:.3f} < {self.threshold}")
        return False

    def summary(self):
        """Return a small summary dict for logging."""
        total = self.stats['accepted'] + self.stats['rejected']
        accept_rate = (self.stats['accepted'] / total * 100) if total > 0 else 0
        avg_latency = (sum(self.latencies) / len(self.latencies)) if self.latencies else 0
        return {
            **self.stats,
            'accept_rate': accept_rate,
            'avg_latency_ms': avg_latency,
        }

    def print_summary(self):
        s = self.summary()
        print(f"\n[ML Filter Summary]")
        print(f"  Accepted: {s['accepted']}")
        print(f"  Rejected: {s['rejected']}")
        print(f"  Missing models: {s['missing']}")
        print(f"  Errors: {s['errors']}")
        print(f"  Accept rate: {s['accept_rate']:.1f}%")
        print(f"  Avg latency: {s['avg_latency_ms']:.2f} ms")