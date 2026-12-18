#!/usr/bin/env python3
"""
pre_deploy_check.py — Single-file pre-deployment verification.

Usage:
    python pre_deploy_check.py
    python pre_deploy_check.py --skip-ml --skip-backtest --skip-api
    python pre_deploy_check.py --json > report.json
    python pre_deploy_check.py --quiet
"""
import sys
import os
import time
import argparse
import importlib
import traceback
import tempfile
from dataclasses import dataclass, field
from typing import Callable, List, Dict, Optional, Tuple
from enum import Enum
from pathlib import Path


# =============================================================================
# CORE HARNESS
# =============================================================================

class Status(Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    SKIP = "SKIP"
    WARN = "WARN"


@dataclass
class CheckResult:
    name: str
    status: Status
    duration_s: float
    message: str = ""
    details: dict = field(default_factory=dict)


class CheckRunner:
    def __init__(self, verbose: bool = True):
        self.verbose = verbose
        self.results: List[CheckResult] = []

    def run(self, name: str, fn: Callable, *args, **kwargs) -> CheckResult:
        print(f"\n{'─' * 72}")
        print(f"[CHECK] {name}")
        start = time.time()
        try:
            result = fn(*args, **kwargs)
            duration = time.time() - start

            if result is None:
                result = {'status': Status.PASS, 'message': 'OK'}
            elif isinstance(result, str):
                result = {'status': Status.PASS, 'message': result}
            elif isinstance(result, tuple):
                status, message = result
                result = {'status': status, 'message': message}

            status = result.get('status', Status.PASS)
            message = result.get('message', '')
            details = result.get('details', {})

            cr = CheckResult(name, status, duration, message, details)
            icon = {'PASS': '✓', 'FAIL': '✗', 'SKIP': '○', 'WARN': '⚠'}[status.value]
            print(f"  {icon} {status.value} ({duration:.2f}s): {message}")
        except Exception as e:
            duration = time.time() - start
            tb = traceback.format_exc()
            cr = CheckResult(name, Status.FAIL, duration,
                             f"{type(e).__name__}: {e}",
                             {'traceback': tb})
            print(f"  ✗ FAIL ({duration:.2f}s): {cr.message}")
            if self.verbose:
                print(tb)

        self.results.append(cr)
        return cr

    def summary(self) -> dict:
        counts = {s: 0 for s in Status}
        for r in self.results:
            counts[r.status] += 1

        total = len(self.results)
        passed = counts[Status.PASS]
        failed = counts[Status.FAIL]

        print(f"\n{'═' * 72}")
        print(f"SUMMARY: {passed}/{total} passed | "
              f"{failed} failed | {counts[Status.SKIP]} skipped | "
              f"{counts[Status.WARN]} warnings")
        print(f"Total time: {sum(r.duration_s for r in self.results):.2f}s")
        print(f"{'═' * 72}")

        if failed > 0:
            print("\n✗ FAILED CHECKS:")
            for r in self.results:
                if r.status == Status.FAIL:
                    print(f"    {r.name}")
                    print(f"      → {r.message}")
            print("\n⚠  DEPLOYMENT BLOCKED — fix failures above first.")
            return {'ready': False, 'counts': counts, 'results': self.results}

        if counts[Status.WARN] > 0:
            print(f"\n⚠  {counts[Status.WARN]} warnings — review before deploy:")
            for r in self.results:
                if r.status == Status.WARN:
                    print(f"    {r.name}: {r.message}")

        print("\n✓ ALL CHECKS PASSED — safe to deploy.")
        return {'ready': True, 'counts': counts, 'results': self.results}


# =============================================================================
# TEST DATA GENERATORS
# =============================================================================

def make_test_ohlcv(n: int = 500) -> "pd.DataFrame":
    import numpy as np
    import pandas as pd
    np.random.seed(42)
    close = 100 * np.exp(np.cumsum(np.random.randn(n) * 0.01))
    return pd.DataFrame({
        'open': close * (1 + np.random.randn(n) * 0.001),
        'high': close * (1 + np.abs(np.random.randn(n)) * 0.005),
        'low': close * (1 - np.abs(np.random.randn(n)) * 0.005),
        'close': close,
        'volume': np.random.randint(1000, 10000, n).astype(float),
    }, index=pd.date_range('2024-01-01', periods=n, freq='5min'))


def make_regime_data(n: int = 2000) -> "pd.DataFrame":
    import numpy as np
    import pandas as pd
    np.random.seed(7)
    regimes = np.repeat([0.001, -0.001, 0.0, 0.002], n // 4)[:n]
    returns = regimes + np.random.randn(n) * 0.008
    close = 100 * np.exp(np.cumsum(returns))
    return pd.DataFrame({
        'open': close * (1 + np.random.randn(n) * 0.0005),
        'high': close * (1 + np.abs(np.random.randn(n)) * 0.002),
        'low': close * (1 - np.abs(np.random.randn(n)) * 0.002),
        'close': close,
        'volume': np.random.randint(1000, 10000, n).astype(float),
    }, index=pd.date_range('2024-01-01', periods=n, freq='5min'))


# =============================================================================
# PHASE 1: ENVIRONMENT
# =============================================================================

REQUIRED_PACKAGES = {
    'pandas': '2.0.0',
    'numpy': '1.24.0',
    'scipy': '1.10.0',
    'sklearn': '1.3.0',
    'lightgbm': '4.0.0',
    'joblib': '1.3.0',
    'pyarrow': '12.0.0',
}

OPTIONAL_PACKAGES = {
    'fastapi': '0.100.0',
    'uvicorn': '0.20.0',
    'pydantic': '2.0.0',
    'celery': '5.3.0',
    'redis': '4.0.0',
    'sqlalchemy': '2.0.0',
    'asyncpg': '0.28.0',
    'jose': '3.0.0',
    'websockets': '11.0.0',
    'requests': '2.28.0',
}

DIST_NAME_MAP = {'sklearn': 'scikit-learn', 'jose': 'python-jose'}


def _parse_version(v: str) -> tuple:
    parts = []
    for p in v.split('.')[:3]:
        num = ''.join(c for c in p if c.isdigit())
        parts.append(int(num) if num else 0)
    return tuple(parts)


def check_python_version():
    v = sys.version_info
    if v.major < 3 or (v.major == 3 and v.minor < 10):
        return ('FAIL',
                f"Python {v.major}.{v.minor} < 3.10 required")
    return f"Python {v.major}.{v.minor}.{v.micro}"


def check_required_packages():
    import importlib.metadata as meta
    failures = []
    for pkg, min_ver in REQUIRED_PACKAGES.items():
        dist = DIST_NAME_MAP.get(pkg, pkg)
        try:
            installed = meta.version(dist)
            if _parse_version(installed) < _parse_version(min_ver):
                failures.append(f"{pkg} {installed} < {min_ver}")
        except meta.PackageNotFoundError:
            try:
                __import__(pkg)
            except ImportError:
                failures.append(f"{pkg} not installed")
    if failures:
        return ('FAIL', f"Missing/outdated: {', '.join(failures)}")
    return f"All {len(REQUIRED_PACKAGES)} required packages OK"


def check_optional_packages():
    import importlib.metadata as meta
    missing = []
    for pkg in OPTIONAL_PACKAGES:
        dist = DIST_NAME_MAP.get(pkg, pkg)
        try:
            meta.version(dist)
        except meta.PackageNotFoundError:
            try:
                __import__(pkg)
            except ImportError:
                missing.append(pkg)
    if missing:
        return ('WARN', f"Missing optional: {', '.join(missing)}")
    return f"All {len(OPTIONAL_PACKAGES)} optional packages present"


def check_writable_dirs():
    dirs = [
        os.getenv('MODEL_DIR', '/tmp/quant_models'),
        os.getenv('BACKTEST_DIR', '/tmp/quant_backtests'),
        os.getenv('DATASET_DIR', '/tmp/quant_datasets'),
    ]
    failures = []
    for d in dirs:
        try:
            Path(d).mkdir(parents=True, exist_ok=True)
            test = Path(d) / '.write_test'
            test.write_text('ok')
            test.unlink()
        except Exception as e:
            failures.append(f"{d}: {e}")
    if failures:
        return ('FAIL', f"Cannot write: {'; '.join(failures)}")
    return f"{len(dirs)} writable directories"


# =============================================================================
# PHASE 2: IMPORTS
# =============================================================================

IMPORT_GROUPS = {
    'Core': [
        'quant_strategies.core.base',
        'quant_strategies.core.regime',
        'quant_strategies.core.risk',
    ],
    'Indicators': [
        'quant_strategies.indicators.trend',
        'quant_strategies.indicators.momentum',
        'quant_strategies.indicators.volatility',
        'quant_strategies.indicators.vol_matrix',
    ],
    'Strategies': [
        'quant_strategies.strategies',
        'quant_strategies.strategies.mean_reversion',
        'quant_strategies.strategies.mean_reversion_ext',
        'quant_strategies.strategies.scalping',
        'quant_strategies.strategies.trend',
        'quant_strategies.strategies.trend_ext',
        'quant_strategies.strategies.momentum_breakout',
        'quant_strategies.strategies.volatility',
        'quant_strategies.strategies.volume',
        'quant_strategies.strategies.statistical',
        'quant_strategies.strategies.hybrid',
        'quant_strategies.strategies.vol_markov',
        'quant_strategies.strategies.vol_vrp',
        'quant_strategies.strategies.vol_carry',
        'quant_strategies.strategies.vol_cascade',
        'quant_strategies.strategies.vol_bayesian',
        'quant_strategies.strategies.vol_contagion',
        'quant_strategies.strategies.vol_jump',
        'quant_strategies.strategies.weltrade_ou',
        'quant_strategies.strategies.weltrade_rv_gap',
        'quant_strategies.strategies.weltrade_moments',
        'quant_strategies.strategies.weltrade_hurst',
        'quant_strategies.strategies.weltrade_cross',
        'quant_strategies.strategies.weltrade_kelly',
        'quant_strategies.strategies.weltrade_microstructure',
    ],
    'ML': [
        'quant_ml.data.dataset_builder',
        'quant_ml.data.triple_barrier',
        'quant_ml.data.feature_pipeline',
        'quant_ml.data.splits',
        'quant_ml.models.filter',
        'quant_ml.models.ranker',
        'quant_ml.models.regressor',
        'quant_ml.models.regime',
        'quant_ml.models.meta',
        'quant_ml.models.svm_filter',
        'quant_ml.models.svm_regime',
        'quant_ml.ensemble.combiner',
        'quant_ml.ensemble.heterogeneous_combiner',
        'quant_ml.training.trainer',
        'quant_ml.inference.engine',
    ],
    'Backtest': [
        'quant_bt.core.events',
        'quant_bt.core.position',
        'quant_bt.execution.simulator',
        'quant_bt.execution.costs',
        'quant_bt.portfolio.manager',
        'quant_bt.engine.vectorized',
        'quant_bt.engine.event_driven',
        'quant_bt.analysis.metrics',
        'quant_bt.analysis.regime',
        'quant_bt.adapters.rule_strategy',
    ],
}


def check_import_group(group_name: str):
    modules = IMPORT_GROUPS[group_name]
    failures = []
    for mod in modules:
        try:
            importlib.import_module(mod)
        except Exception as e:
            failures.append(f"{mod} → {type(e).__name__}: {e}")
    if failures:
        return {'status': Status.FAIL,
                'message': f"{len(failures)}/{len(modules)} failed",
                'details': {'failures': failures}}
    return {'status': Status.PASS,
            'message': f"{len(modules)} modules imported"}


# =============================================================================
# PHASE 3: INDICATORS
# =============================================================================

def check_indicators():
    import numpy as np
    import pandas as pd
    from quant_strategies.indicators import trend, momentum, volatility

    df = make_test_ohlcv(500)
    c, h, l, v = df['close'], df['high'], df['low'], df['volume']
    failures = []

    def _check(name, fn, valid_range=None):
        try:
            result = fn()
            if isinstance(result, tuple):
                result = result[0]
            if not isinstance(result, pd.Series):
                failures.append(f"{name}: returned {type(result).__name__}")
                return
            last_valid = result.dropna().iloc[-1] if len(result.dropna()) else None
            if last_valid is None or np.isnan(last_valid):
                failures.append(f"{name}: all NaN")
                return
            if valid_range:
                lo, hi = valid_range
                if not (lo <= last_valid <= hi):
                    failures.append(f"{name}: {last_valid:.4f} not in [{lo}, {hi}]")
        except Exception as e:
            failures.append(f"{name}: {type(e).__name__}: {e}")

    _check("sma", lambda: trend.sma(c, 20), (0, 1e6))
    _check("ema", lambda: trend.ema(c, 20), (0, 1e6))
    _check("smma", lambda: trend.smma(c, 20), (0, 1e6))
    _check("hma", lambda: trend.hma(c, 20), (0, 1e6))
    _check("vwma", lambda: trend.vwma(c, v, 20), (0, 1e6))
    _check("aroon_up", lambda: trend.aroon(h, l, 14)[0], (0, 100))
    _check("rsi", lambda: momentum.rsi(c, 14), (0, 100))
    _check("macd", lambda: momentum.macd(c)[0], (-1e3, 1e3))
    _check("stoch_k", lambda: momentum.stochastic(h, l, c)[0], (0, 100))
    _check("cci", lambda: momentum.cci(h, l, c, 20), (-500, 500))
    _check("atr", lambda: volatility.atr(h, l, c, 14), (0, 1e3))
    _check("bb_upper", lambda: volatility.bollinger_bands(c, 20, 2.0)[0], (0, 1e6))

    if failures:
        return {'status': Status.FAIL,
                'message': f"{len(failures)} indicator failures",
                'details': {'failures': failures}}
    return "All indicators valid"


# =============================================================================
# PHASE 4: STRATEGIES
# =============================================================================

def check_strategy_registry():
    from quant_strategies.strategies import STRATEGY_REGISTRY, get_strategy
    from quant_strategies.core.base import StrategyConfig

    failures = []
    for name in STRATEGY_REGISTRY:
        try:
            strat = get_strategy(name, StrategyConfig(name=name))
            if not hasattr(strat, 'generate_signals'):
                failures.append(f"{name}: no generate_signals")
        except Exception as e:
            failures.append(f"{name}: {type(e).__name__}: {e}")

    if failures:
        return {'status': Status.FAIL,
                'message': f"{len(failures)}/{len(STRATEGY_REGISTRY)} failed",
                'details': {'failures': failures}}
    return f"{len(STRATEGY_REGISTRY)} strategies load"


def check_all_strategies_execute():
    from quant_strategies.strategies import STRATEGY_REGISTRY, get_strategy
    from quant_strategies.core.base import StrategyConfig, SignalType

    df = make_regime_data(1500)
    failures, warnings = [], []
    results = {}

    for name in STRATEGY_REGISTRY:
        try:
            strat = get_strategy(name, StrategyConfig(name=name))
            signals_df = strat.generate_signals(df.copy())

            if 'signal' not in signals_df.columns:
                failures.append(f"{name}: no 'signal' column")
                continue
            if len(signals_df) != len(df):
                failures.append(f"{name}: length {len(signals_df)} != {len(df)}")
                continue

            n_long = int((signals_df['signal'] == SignalType.LONG_ENTRY.value).sum())
            n_short = int((signals_df['signal'] == SignalType.SHORT_ENTRY.value).sum())
            if n_long + n_short == 0:
                warnings.append(f"{name}: zero signals")
            results[name] = {'long': n_long, 'short': n_short}
        except Exception as e:
            failures.append(f"{name}: {type(e).__name__}: {e}")

    if failures:
        return {'status': Status.FAIL,
                'message': f"{len(failures)}/{len(STRATEGY_REGISTRY)} failed",
                'details': {'failures': failures, 'results': results}}
    if warnings:
        return {'status': Status.WARN,
                'message': f"{len(warnings)} warnings",
                'details': {'warnings': warnings, 'results': results}}
    return {'status': Status.PASS,
            'message': f"All {len(STRATEGY_REGISTRY)} strategies execute cleanly",
            'details': {'results': results}}


def check_symmetric_thresholds():
    from quant_strategies.strategies import STRATEGY_REGISTRY
    from quant_strategies.core.base import StrategyConfig

    failures = []
    for name in STRATEGY_REGISTRY:
        try:
            cfg = StrategyConfig(name=name)
            if not hasattr(cfg, 'long_entry_threshold'):
                failures.append(f"{name}: missing long_entry_threshold")
            if not hasattr(cfg, 'short_entry_threshold'):
                failures.append(f"{name}: missing short_entry_threshold")
            if cfg.long_entry_threshold == cfg.short_entry_threshold:
                failures.append(f"{name}: symmetric violated")
        except Exception as e:
            failures.append(f"{name}: {e}")

    if failures:
        return {'status': Status.FAIL,
                'message': f"{len(failures)} issues",
                'details': {'failures': failures}}
    return "All strategies have symmetric thresholds"


# =============================================================================
# PHASE 5: DATA PIPELINE
# =============================================================================

def check_triple_barrier():
    import numpy as np
    import pandas as pd
    from quant_ml.data.triple_barrier import TripleBarrierLabeler, BarrierConfig

    df = pd.DataFrame({
        'open':   [100, 100, 105, 110, 108],
        'high':   [100, 106, 110, 112, 109],
        'low':    [100, 99,  104, 107, 105],
        'close':  [100, 104, 108, 110, 107],
        'volume': [1000] * 5,
    }, index=pd.date_range('2024-01-01', periods=5, freq='5min'))

    labeler = TripleBarrierLabeler(BarrierConfig(
        barrier_type='fixed_pct',
        fixed_sl_pct=2.0,
        fixed_tp_pct=3.0,
        horizon_bars=3,
        apply_time_decay=False,
    ))

    result = labeler.label(df, entry_idx=0, direction=1, entry_price=100)
    if result is None:
        return ('FAIL', "Labeler returned None")
    if result['barrier_name'] != 'upper':
        return ('FAIL', f"Expected upper, got {result['barrier_name']}")
    if abs(result['r_multiple'] - 1.5) > 0.01:
        return ('FAIL', f"R=1.5 expected, got {result['r_multiple']:.3f}")

    # Timeout test
    df2 = df.copy()
    df2['high'] = [100, 101, 101, 101, 101]
    df2['low'] = [100, 99.5, 99.5, 99.5, 99.5]
    df2['close'] = [100, 100.5, 100.5, 100.5, 100.5]
    result2 = labeler.label(df2, entry_idx=0, direction=1, entry_price=100)
    if result2['barrier_name'] != 'vertical':
        return ('FAIL', f"Expected vertical, got {result2['barrier_name']}")

    return "Triple-barrier labeling correct"


def check_dataset_builder():
    from quant_ml.data.dataset_builder import DatasetBuilder, LabelingConfig
    from quant_ml.data.triple_barrier import BarrierConfig

    df = make_regime_data(2000)
    builder = DatasetBuilder(LabelingConfig(
        barrier=BarrierConfig(barrier_type='atr', horizon_bars=20),
    ))
    dataset = builder.build(df, ['pmax_nsm_trend', 'rsi_bollinger_reversion'])

    if len(dataset) < 10:
        return ('WARN', f"Only {len(dataset)} events")

    required = ['strategy', 'timestamp', 'direction', 'entry_price',
                'r_multiple', 'bars_held', 'barrier_hit', 'sample_weight']
    missing = [c for c in required if c not in dataset.columns]
    if missing:
        return ('FAIL', f"Missing columns: {missing}")

    if not dataset['barrier_hit'].isin([-1, 0, 1]).all():
        return ('FAIL', "barrier_hit out of [-1,0,1]")

    if not ((dataset['sample_weight'] > 0) &
            (dataset['sample_weight'] <= 1.0)).all():
        return ('FAIL', "sample_weight out of (0,1]")

    return {'status': Status.PASS,
            'message': f"{len(dataset)} labeled events",
            'details': {'barrier_dist':
                        dataset['barrier_name'].value_counts().to_dict()}}


def check_feature_pipeline():
    import numpy as np
    from quant_ml.data.feature_pipeline import FeaturePipeline

    df = make_regime_data(1000)
    fp = FeaturePipeline(df)
    ts = df.index[500]
    features = fp.extract(ts, 'pmax_nsm_trend', direction=1)

    if not features:
        return ('FAIL', "Empty feature dict")

    expected = ['rsi_14', 'ema_20', 'atr_pct', 'hour_sin', 'ret_5']
    missing = [f for f in expected if f not in features]
    if missing:
        return ('FAIL', f"Missing features: {missing}")

    nans = [k for k, v in features.items()
            if isinstance(v, (int, float)) and np.isnan(v)]
    if nans:
        return ('WARN', f"NaN features: {nans[:5]}")

    return f"{len(features)} features extracted"


def check_splitter():
    import numpy as np
    import pandas as pd
    from quant_ml.data.splits import PurgedWalkForwardSplitter

    n = 1000
    dataset = pd.DataFrame({
        'timestamp': pd.date_range('2024-01-01', periods=n, freq='1h'),
        'r_multiple': np.random.randn(n),
    })

    splitter = PurgedWalkForwardSplitter(
        n_splits=3, embargo_bars=10, horizon_bars=20,
    )
    fold_count = 0
    for train_idx, test_idx in splitter.split(dataset):
        fold_count += 1
        if len(set(train_idx) & set(test_idx)) > 0:
            return ('FAIL', f"Fold {fold_count}: train/test overlap")
        if len(train_idx) > 0 and len(test_idx) > 0:
            gap = test_idx[0] - train_idx[-1]
            if gap < splitter.embargo_bars:
                return ('FAIL', f"Fold {fold_count}: gap {gap} < embargo")
    if fold_count != 3:
        return ('FAIL', f"Expected 3 folds, got {fold_count}")
    return "3 walk-forward folds clean"


# =============================================================================
# PHASE 6: ML
# =============================================================================

def _make_ml_data(n=800):
    import numpy as np
    import pandas as pd
    np.random.seed(42)
    X = pd.DataFrame({f'f{i}': np.random.randn(n) for i in range(10)})
    logits = 2 * X['f0'] + 1.5 * X['f1'] + np.random.randn(n) * 0.5
    y_pnl = logits + 0.5
    y_r = logits
    # Direction that sometimes disagrees with y_r sign — mimics real primary model
    direction = np.where(np.random.rand(n) < 0.5,
                         np.sign(y_r).astype(int),
                         -np.sign(y_r).astype(int))
    direction = direction + (direction == 0)  # avoid zeros
    y_regime = np.where(logits > 1, 'trend_up',
               np.where(logits < -1, 'trend_down', 'range'))
    return X, y_pnl, y_r, y_regime


def check_lgbm_filter():
    from quant_ml.models.filter import SignalFilter
    X, y_pnl, _, _ = _make_ml_data(800)
    train_idx = slice(0, 600)
    test_idx = slice(600, 800)
    m = SignalFilter()
    m.fit(X.iloc[train_idx], y_pnl[train_idx],
          valid_X=X.iloc[test_idx], valid_y_pnl=y_pnl[test_idx])
    score = m.score(X.iloc[test_idx], y_pnl[test_idx])
    auc = score.metrics.get('auc', 0)
    if auc < 0.55:
        return ('WARN', f"LGBM AUC={auc:.3f} (expected >0.55 on synthetic)")
    return f"LGBM filter fitted, AUC={auc:.3f}"


def check_svm_filter():
    from quant_ml.models.svm_filter import SVMSignalFilter
    X, y_pnl, _, _ = _make_ml_data(600)
    m = SVMSignalFilter()
    m.fit(X.iloc[:450], y_pnl[:450], valid_X=X.iloc[450:], valid_y_pnl=y_pnl[450:])
    score = m.score(X.iloc[450:], y_pnl[450:])
    auc = score.metrics.get('auc', 0)
    if auc < 0.55:
        return ('WARN', f"SVM AUC={auc:.3f} (expected >0.55)")
    return f"SVM filter fitted, AUC={auc:.3f}"


def check_meta_labeler():
    from quant_ml.models.meta import MetaLabeler
    X, _, y_r, _ = _make_ml_data(600)
    direction = (y_r > 0).astype(int) * 2 - 1
    m = MetaLabeler()
    m.fit(X.iloc[:450], direction[:450], y_r[:450],
          valid_data=(X.iloc[450:], direction[450:] * y_r[450:]))
    probs = m.predict_prob(X.iloc[450:])
    if len(probs) != 150:
        return ('FAIL', f"Expected 150 probs, got {len(probs)}")
    if not ((probs >= 0) & (probs <= 1)).all():
        return ('FAIL', "Probs outside [0,1]")
    return f"Meta-labeler fitted, mean P={probs.mean():.3f}"


def check_hetero_combiner():
    import numpy as np
    from quant_ml.models.filter import SignalFilter
    from quant_ml.models.svm_filter import SVMSignalFilter
    from quant_ml.models.ranker import SignalRanker
    from quant_ml.models.regressor import RMultipleRegressor
    from quant_ml.models.regime import RegimeClassifier
    from quant_ml.models.svm_regime import SVMRegimeClassifier
    from quant_ml.models.meta import MetaLabeler
    from quant_ml.ensemble.heterogeneous_combiner import (
        HeterogeneousCombiner, HeterogeneousEnsembleConfig,
    )
    import pandas as pd

    X, y_pnl, y_r, y_regime = _make_ml_data(600)
    direction = (y_r > 0).astype(int) * 2 - 1
    ts = pd.date_range('2024-01-01', periods=600, freq='5min')
    tr, te = slice(0, 450), slice(450, 600)

    lgbm_f = SignalFilter()
    lgbm_f.fit(X.iloc[tr], y_pnl[tr], valid_X=X.iloc[te], valid_y_pnl=y_pnl[te])
    svm_f = SVMSignalFilter()
    svm_f.fit(X.iloc[tr], y_pnl[tr], valid_X=X.iloc[te], valid_y_pnl=y_pnl[te])
    ranker = SignalRanker()
    ranker.fit(X.iloc[tr], y_r[tr], ts[tr],
               valid_data=(X.iloc[te], y_r[te], ts[te]))
    reg = RMultipleRegressor()
    reg.fit(X.iloc[tr], y_r[tr], valid_X=X.iloc[te], valid_y=y_r[te])
    lgbm_r = RegimeClassifier()
    lgbm_r.fit(X.iloc[tr], y_regime[tr], valid_data=(X.iloc[te], y_regime[te]))
    svm_r = SVMRegimeClassifier()
    svm_r.fit(X.iloc[tr], y_regime[tr])
    meta = MetaLabeler()
    meta.fit(X.iloc[tr], direction[tr], y_r[tr],
             valid_data=(X.iloc[te], direction[te] * y_r[te]))

    combiner = HeterogeneousCombiner(
        HeterogeneousEnsembleConfig(),
        lgbm_f, svm_f, ranker, reg, lgbm_r, svm_r, meta,
    )
    decisions = combiner.predict(X.iloc[te], direction[te])

    required = ['take_trade', 'size_multiplier', 'p_lgbm', 'p_svm',
                'filter_agreement', 'regime']
    missing = [c for c in required if c not in decisions.columns]
    if missing:
        return ('FAIL', f"Missing decision columns: {missing}")

    if not ((decisions['filter_agreement'] >= 0) &
            (decisions['filter_agreement'] <= 1)).all():
        return ('FAIL', "filter_agreement out of [0,1]")

    return {'status': Status.PASS,
            'message': f"{decisions['take_trade'].sum()}/{len(decisions)} accepted",
            'details': {'mean_agreement':
                        float(decisions['filter_agreement'].mean())}}


def check_full_trainer():
    from quant_ml.data.dataset_builder import LabelingConfig
    from quant_ml.data.triple_barrier import BarrierConfig
    from quant_ml.training.trainer import MLTrainer
    from quant_ml.ensemble.heterogeneous_combiner import (
        HeterogeneousEnsembleConfig,
    )

    df = make_regime_data(3000)
    trainer = MLTrainer(
        strategy_names=['pmax_nsm_trend', 'adx_trend', 'donchian_breakout'],
        labeling_config=LabelingConfig(
            barrier=BarrierConfig(barrier_type='atr', horizon_bars=20),
        ),
        ensemble_config=HeterogeneousEnsembleConfig(),
        n_splits=2,
        use_svm=True,
    )
    reports = trainer.train(df)

    if len(reports) != 2:
        return ('FAIL', f"Expected 2 folds, got {len(reports)}")

    for r in reports:
        if r.combiner_type != 'heterogeneous':
            return ('FAIL', f"Expected heterogeneous, got {r.combiner_type}")
        if r.svm_filter_auc is None:
            return ('FAIL', "SVM filter not trained")

    return {'status': Status.PASS,
            'message': f"2 folds trained successfully",
            'details': {'edges': [r.ensemble_edge for r in reports],
                        'svm_aucs': [r.svm_filter_auc for r in reports]}}


def check_save_load():
    from quant_ml.data.dataset_builder import LabelingConfig
    from quant_ml.data.triple_barrier import BarrierConfig
    from quant_ml.training.trainer import MLTrainer
    from quant_ml.ensemble.heterogeneous_combiner import (
        HeterogeneousEnsembleConfig,
    )

    df = make_regime_data(2500)
    trainer = MLTrainer(
        strategy_names=['pmax_nsm_trend', 'adx_trend'],
        labeling_config=LabelingConfig(
            barrier=BarrierConfig(barrier_type='atr'),
        ),
        ensemble_config=HeterogeneousEnsembleConfig(),
        n_splits=2,
        use_svm=True,
    )
    trainer.train(df)

    with tempfile.TemporaryDirectory() as tmpdir:
        save_path = Path(tmpdir) / 'v1'
        trainer.save(str(save_path))

        if not (save_path / 'fold_models.pkl').exists():
            return ('FAIL', "fold_models.pkl not created")
        if not (save_path / 'metadata.json').exists():
            return ('WARN', "metadata.json not created (older format?)")

        loaded = MLTrainer.load(str(save_path))
        if len(loaded.fold_models) != len(trainer.fold_models):
            return ('FAIL', "Loaded model count mismatch")
        if loaded.combiner_type != trainer.combiner_type:
            return ('FAIL', f"Combiner type mismatch: "
                    f"{loaded.combiner_type} != {trainer.combiner_type}")

    return "Save/load roundtrip OK"


# =============================================================================
# PHASE 7: BACKTEST
# =============================================================================

def check_vectorized_backtester():
    from quant_bt.engine.vectorized import VectorizedBacktester
    from quant_strategies.api import StrategyAPI

    df = make_regime_data(1000)
    signals = StrategyAPI.generate_signals('pmax_nsm_trend', df)['signal']

    vbt = VectorizedBacktester(initial_capital=10000.0)
    result = vbt.run(df, signals)

    if not hasattr(result, 'equity_curve'):
        return ('FAIL', "Result missing equity_curve")
    if len(result.equity_curve) != len(df):
        return ('FAIL', f"Equity length mismatch")
    if result.metrics.get('n_trades', 0) == 0:
        return ('WARN', "Zero trades (may be data issue)")

    return {'status': Status.PASS,
            'message': f"{result.metrics.get('n_trades', 0)} trades",
            'details': result.metrics}


def check_event_driven_backtester():
    from quant_bt.engine.event_driven import EventDrivenBacktester
    from quant_bt.execution.costs import FixedCostModel
    from quant_bt.execution.simulator import ExecutionConfig
    from quant_bt.portfolio.manager import PortfolioConfig
    from quant_bt.adapters.rule_strategy import RuleStrategyAdapter

    df = make_regime_data(1000)
    adapter = RuleStrategyAdapter(
        strategy_name='pmax_nsm_trend',
        stop_loss_pct=1.0,
        take_profit_pct=2.0,
    )
    bt = EventDrivenBacktester(
        portfolio_config=PortfolioConfig(initial_capital=10000.0),
        cost_model=FixedCostModel(),
        execution_config=ExecutionConfig(),
    )
    result = bt.run(df, adapter, symbol='TEST')

    if not hasattr(result, 'equity_curve'):
        return ('FAIL', "Result missing equity_curve")
    if 'total_return_pct' not in result.metrics:
        return ('FAIL', "Missing total_return_pct")

    return {'status': Status.PASS,
            'message': f"{result.metrics.get('n_trades', 0)} trades, "
                       f"ret={result.metrics.get('total_return_pct', 0):.2f}%",
            'details': result.metrics}


def check_cost_models():
    from quant_bt.execution.costs import (
        FixedCostModel, VolatilityCostModel, FundingCostModel,
    )
    fixed = FixedCostModel(commission_bps=5.0, slippage_bps=2.0)
    c = fixed.compute_commission(100.0, 10.0)
    if abs(c - 0.5) > 0.01:
        return ('FAIL', f"Fixed commission: expected 0.5, got {c}")

    vol_model = VolatilityCostModel(commission_bps=5.0, slippage_bps_base=2.0)
    slip_low = vol_model.compute_slippage(100.0, 1.0, 1, volatility=0.01)
    slip_high = vol_model.compute_slippage(100.0, 1.0, 1, volatility=0.05)
    if slip_high <= slip_low:
        return ('FAIL', "Slippage should scale with volatility")

    funding = FundingCostModel(funding_rate_per_period=0.0001)
    cost_long = funding.apply_funding(10000.0, direction=1)
    cost_short = funding.apply_funding(10000.0, direction=-1)
    if cost_long <= 0 or cost_short >= 0:
        return ('FAIL', "Funding sign incorrect")

    return "Cost models behave correctly"


# =============================================================================
# PHASE 8: API (optional)
# =============================================================================

def check_api_app_import():
    try:
        from api.main import app
        if not hasattr(app, 'routes'):
            return ('FAIL', "App has no routes attribute")
        return f"FastAPI app imported, {len(app.routes)} routes"
    except ImportError as e:
        return ('SKIP', f"API module not available: {e}")


def check_api_routes():
    try:
        from api.main import app
    except ImportError:
        return ('SKIP', "API module not available")

    expected_prefixes = ['/health', '/api/v1/auth', '/api/v1/strategies',
                        '/api/v1/backtest', '/api/v1/training',
                        '/api/v1/inference', '/api/v1/models']
    paths = [getattr(r, 'path', '') for r in app.routes]
    missing = [p for p in expected_prefixes
               if not any(path.startswith(p) for path in paths)]
    if missing:
        return ('WARN', f"Missing route prefixes: {missing}")
    return f"All expected routes registered"


def check_api_security():
    try:
        from api import security
        required = ['auth_required', 'create_access_token',
                   'generate_api_key', 'hash_api_key']
        missing = [a for a in required if not hasattr(security, a)]
        if missing:
            return ('FAIL', f"Missing security functions: {missing}")
        return "Security module OK"
    except ImportError:
        return ('SKIP', "API security not available")


def check_celery_tasks():
    try:
        from api.workers.celery_app import celery_app
        if celery_app is None:
            return ('FAIL', "celery_app is None")
        return "Celery app configured"
    except ImportError:
        return ('SKIP', "Celery not available")


# =============================================================================
# PHASE 9: MT5 BRIDGE (syntax only)
# =============================================================================

def check_mt5_bridge_syntax():
    """Verify bridge script parses without importing MT5."""
    bridge_paths = ['local/mt5_bridge.py', 'mt5_bridge.py']
    found = None
    for p in bridge_paths:
        if Path(p).exists():
            found = Path(p)
            break

    if not found:
        return ('SKIP', "mt5_bridge.py not found in expected locations")

    import ast
    try:
        with open(found) as f:
            ast.parse(f.read())
        return f"{found} syntax OK"
    except SyntaxError as e:
        return ('FAIL', f"Syntax error in {found}: {e}")

def check_mt5_loader():
    """Load one real MT5 CSV if available, else synthetic."""
    from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
    import tempfile
    
    # Try real file paths
    candidates = [
        'data/clean/OHLC_BreakX 1200_M1.csv',
        'data/forex_data/OHLC_XAUUSD_i_M5.csv',
        'data/forex_data/OHLC_EURUSD_i_M1.csv',
    ]
    existing = [c for c in candidates if Path(c).exists()]
    
    if existing:
        loader = MT5CSVLoader(LoadConfig())
        df = loader.load(existing[0])
        if df.empty:
            return ('FAIL', f"{existing[0]} loaded 0 rows")
        if not isinstance(df.index, pd.DatetimeIndex):
            return ('FAIL', "Index is not DatetimeIndex")
        if 'volume' not in df.columns:
            return ('FAIL', "No 'volume' column")
        return {'status': Status.PASS,
                'message': f"Loaded {existing[0]}: {len(df)} bars",
                'details': {'symbol': df.attrs.get('symbol'),
                            'timeframe': df.attrs.get('timeframe'),
                            'spread_col': 'spread' in df.columns}}
    
    # Synthetic fallback — mimic MT5 export format
    with tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False) as f:
        f.write("Time,Open,High,Low,Close,Tick_Volume,Real_Volume,Spread\n")
        f.write("2025.09.26 20:35:00,172.44,172.55,172.44,172.55,15,0,20\n")
        f.write("2025.09.26 20:36:00,172.54,172.57,172.47,172.47,18,0,19\n")
        f.write("2025.09.26 20:37:00,172.48,172.57,172.48,172.56,12,0,20\n")
        tmp_path = f.name
    
    try:
        loader = MT5CSVLoader(LoadConfig())
        df = loader.load(tmp_path)
        if len(df) != 3:
            return ('FAIL', f"Synthetic load: expected 3, got {len(df)}")
        if df.attrs.get('symbol') != Path(tmp_path).stem:
            return ('WARN', f"Symbol inferred: {df.attrs.get('symbol')}")
        return f"Synthetic MT5 loader: {len(df)} bars"
    finally:
        Path(tmp_path).unlink()


def check_mt5_directory_scan():
    """Scan data/clean if it exists."""
    from quant_bt.data.mt5_loader import MultiSymbolLoader, MultiSymbolLoadConfig
    root = Path('data/clean')
    if not root.exists():
        return ('SKIP', "data/clean/ not found")
    
    loader = MultiSymbolLoader(MultiSymbolLoadConfig(
        root_dir=root, max_files=10,
    ))
    catalog = loader.scan()
    if len(catalog) == 0:
        return ('WARN', "No files found in data/clean/")
    return {'status': Status.PASS,
            'message': f"Found {len(catalog)} files",
            'details': {'sample': catalog['filename'].head(3).tolist()}}


def check_mt5_resampler():
    from quant_bt.data.mt5_loader import MT5Resampler
    import numpy as np
    df = make_test_ohlcv(100)
    df.attrs['timeframe'] = 'M1'
    resampled = MT5Resampler().resample_m1_to(df, 'M5')
    if len(resampled) == 0:
        return ('FAIL', "Resample produced 0 rows")
    if len(resampled) >= len(df):
        return ('FAIL', "M5 has as many bars as M1")
    return f"M1(100) → M5({len(resampled)}) bars"


def check_spread_cost_model():
    from quant_bt.execution.costs import MT5SpreadCostModel
    m = MT5SpreadCostModel()
    # 20 points × 0.01 point_value = 0.20 price units
    cost_taker = m.compute_spread_cost(0.20, is_taker=True)
    cost_maker = m.compute_spread_cost(0.20, is_taker=False)
    cost_stop = m.compute_spread_cost(0.20, is_stop=True)
    
    if not (0 < cost_taker < cost_stop):
        return ('FAIL', f"taker={cost_taker}, stop={cost_stop} (expected 0<taker<stop)")
    if cost_maker != 0.20:
        return ('FAIL', f"maker should pay full spread, got {cost_maker}")
    return f"Taker={cost_taker:.3f}, stop={cost_stop:.3f}, maker={cost_maker:.3f}"


def check_event_driven_backtester():
    """Already existing — extend to include real MT5 data if present."""
    from quant_bt.engine.event_driven import EventDrivenBacktester
    from quant_bt.execution.costs import MT5SpreadCostModel
    from quant_bt.portfolio.manager import PortfolioConfig
    from quant_bt.adapters.rule_strategy import RuleStrategyAdapter
    
    # Try real data first
    real_files = [
        'data/forex_data/OHLC_XAUUSD_i_M5.csv',
        'data/clean/OHLC_BreakX 1200_M5.csv',
    ]
    df = None
    for f in real_files:
        if Path(f).exists():
            from quant_bt.data.mt5_loader import MT5CSVLoader, LoadConfig
            try:
                df = MT5CSVLoader(LoadConfig()).load(f)
                print(f"  Using real data: {f}")
                break
            except Exception:
                continue
    
    if df is None:
        from .strategies_check import _make_regime_data
        df = _make_regime_data(1000)
        df.attrs['timeframe'] = 'M5'
    
    adapter = RuleStrategyAdapter('pmax_nsm_trend',
                                  stop_loss_pct=1.0, take_profit_pct=2.0)
    bt = EventDrivenBacktester(
        PortfolioConfig(initial_capital=10000.0),
        MT5SpreadCostModel(),
        ExecutionConfig(),
    )
    result = bt.run(df, adapter, symbol=df.attrs.get('symbol', 'TEST'))
    
    if 'total_return_pct' not in result.metrics:
        return ('FAIL', "Missing total_return_pct in metrics")
    
    return {'status': Status.PASS,
            'message': f"ret={result.metrics['total_return_pct']:.2f}%, "
                       f"{result.metrics.get('n_trades', 0)} trades",
            'details': result.metrics}
# =============================================================================
# MAIN
# =============================================================================

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--skip-ml', action='store_true')
    parser.add_argument('--skip-backtest', action='store_true')
    parser.add_argument('--skip-api', action='store_true')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--quiet', action='store_true')
    args = parser.parse_args()

    runner = CheckRunner(verbose=not args.quiet)

    print(f"\n{'═' * 72}")
    print("  PRE-DEPLOYMENT VERIFICATION")
    print(f"  Working dir: {os.getcwd()}")
    print(f"  Python: {sys.version}")
    print(f"{'═' * 72}")

    # ─── Phase 1: Environment
    runner.run("Python Version", check_python_version)
    runner.run("Required Packages", check_required_packages)
    runner.run("Optional Packages", check_optional_packages)
    runner.run("Writable Directories", check_writable_dirs)

    # ─── Phase 2: Imports
    for group_name in IMPORT_GROUPS:
        runner.run(f"Import: {group_name}",
                   check_import_group, group_name)

    # ─── Phase 3: Indicators
    runner.run("Indicators: Correctness", check_indicators)

    # ─── Phase 4: Strategies
    runner.run("Strategies: Registry", check_strategy_registry)
    runner.run("Strategies: Execute All", check_all_strategies_execute)
    runner.run("Strategies: Symmetric Thresholds", check_symmetric_thresholds)

    # ─── Phase 5: Data Pipeline
    runner.run("Pipeline: Triple Barrier", check_triple_barrier)
    runner.run("Pipeline: Dataset Builder", check_dataset_builder)
    runner.run("Pipeline: Feature Pipeline", check_feature_pipeline)
    runner.run("Pipeline: Walk-Forward Split", check_splitter)

    # ─── Phase 6: ML
    if not args.skip_ml:
        runner.run("ML: LightGBM Filter", check_lgbm_filter)
        runner.run("ML: SVM Filter", check_svm_filter)
        runner.run("ML: Meta-Labeler", check_meta_labeler)
        runner.run("ML: Heterogeneous Combiner", check_hetero_combiner)
        runner.run("ML: Full Trainer (2 folds)", check_full_trainer)
        runner.run("ML: Save/Load", check_save_load)
    else:
        print("\n[SKIP] ML checks skipped")

    # ─── Phase 7: Backtest
    if not args.skip_backtest:
        runner.run("Backtest: Vectorized", check_vectorized_backtester)
        runner.run("Backtest: Event-Driven", check_event_driven_backtester)
        runner.run("Backtest: Cost Models", check_cost_models)
    else:
        print("\n[SKIP] Backtest checks skipped")

    # ─── Phase 8: API
    if not args.skip_api:
        runner.run("API: App Import", check_api_app_import)
        runner.run("API: Routes", check_api_routes)
        runner.run("API: Security", check_api_security)
        runner.run("API: Celery", check_celery_tasks)
    else:
        print("\n[SKIP] API checks skipped")

    # ─── Phase 9: MT5 Bridge
    runner.run("MT5 Bridge: Syntax", check_mt5_bridge_syntax)
    # In pre_deploy_test_script.py — add to main():

# --- MT5 DATA LAYER ---
    runner.run("MT5: CSV Loader", check_mt5_loader)
    runner.run("MT5: Directory Scan", check_mt5_directory_scan)
    runner.run("MT5: Resampler", check_mt5_resampler)
    runner.run("MT5: Spread Cost Model", check_spread_cost_model)
    # ─── Summary
    summary = runner.summary()

    if args.json:
        import json
        print(json.dumps({
            'ready': summary['ready'],
            'counts': {k.value: v for k, v in summary['counts'].items()},
            'results': [
                {'name': r.name, 'status': r.status.value,
                 'duration_s': round(r.duration_s, 3),
                 'message': r.message}
                for r in summary['results']
            ],
        }, indent=2, default=str))

    sys.exit(0 if summary['ready'] else 1)


if __name__ == '__main__':
    main()