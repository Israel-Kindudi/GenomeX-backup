# Quant ML: Evidence-Based Handoff

**Snapshot:** 2026-11-26  
**Scope:** Read-only source and JSON metadata inspection of both `quant_ml` trees under `C:\Users\PC\GenomeX`. No model pickle was loaded, no training or service was run, and no trade execution was attempted.

## Executive summary

There are **two distinct implementations** named `quant_ml`; they are not interchangeable copies:

1. **`GenomeX\quant_ml` — standalone research / progressive-training tree.** This is the folder this handoff lives in. It contains the larger experimental pipeline (`pipeline.py`, `cli.py`, `analysis`, `progressive`) and a zero-byte handoff placeholder that this document replaces.
2. **`GenomeX\quantX\quant_ml` — API-integrated package.** This is the package imported by the QuantX VPS inference and training routes and by QuantX's integration tests. It is the relevant implementation for the current live API.

The QuantX API has authenticated model-training and inference endpoints, and two versioned model directories were found. However, the checked-in evaluation flow has **material test-set reuse**, so reported fold metrics and the saved v2 summary are not reliable estimates of untouched out-of-sample performance. The advertised example runner and some integration/monitoring paths also have concrete defects. Treat existing artifacts as candidates for controlled validation, not evidence of live profitability.

## 1. Which tree owns what?

| Tree | Main role | Entrypoints / callers | Important distinction |
|---|---|---|---|
| `GenomeX\quant_ml` | Standalone pipeline, progressive MT5 discovery, analysis and experimentation | `python -m quant_ml.cli ...`; `python -m quant_ml.progressive.cli ...` | Its code and artifact format are separate from the QuantX VPS package. |
| `GenomeX\quantX\quant_ml` | ML dataset/trainer/ensemble/inference package used by the VPS | VPS routes under `quantX\vps\api`; `quantX\local\quant_client.py` is the HTTP client | This tree is the current API integration target. |

Overlapping source files were found to differ, so a model, configuration, or command from one tree must not be assumed compatible with the other. The standalone tree's `fold_models.pkl` is produced by `Pipeline`; the API package's artifact is produced by `MLTrainer`. Both use Python pickle serialization, but their dictionaries and surrounding metadata are not guaranteed to match.

### Package maps

**Standalone `GenomeX\quant_ml`:**

- `data/`: strategy replay, feature generation, triple-barrier labels and splitting.
- `models/`: filter, meta-labeler, ranker, return regressor and regime models; includes SVM variants.
- `ensemble/`: LGBM-only and heterogeneous combiners / calibration.
- `training/`: objective/data helpers and trainer.
- `analysis/`: pipeline metrics and deflated-Sharpe calculation.
- `progressive/`: auto-discovery, resumable cell planning, data/objective assembly and progressive training.
- `pipeline.py`, `cli.py`: end-to-end train/validate/list pipeline and CLI.
- `inference/`, `monitoring/`: separate live-inference/monitoring experiments; these are not the VPS routes.

**API-integrated `GenomeX\quantX\quant_ml`:**

- `data/`: dataset builder, feature pipeline, triple-barrier labels and purged walk-forward split.
- `models/`: LightGBM filters/ranker/regressor/regime/meta-labeler and SVM filter/regime variants.
- `ensemble/`: LGBM-only and heterogeneous decision combiners, calibration and comparison helpers.
- `training/trainer.py`: `MLTrainer`, fold reports, model save/load.
- `inference/engine.py`: strategy-generated candidate signals and per-fold scoring.
- `monitoring/`: drift and performance-monitoring prototypes.
- `run_ml_pipeline.py`: example flow, currently not a runnable/validated entrypoint (see issues).

## 2. Data and training contracts

### Market input

The feature pipeline expects a time-indexed OHLCV `DataFrame` with at least `open`, `high`, `low`, `close`, and `volume`. Indicator construction directly indexes those fields. Live API decoding in `quantX\vps\api\routes\strategies.py` checks only that the decoded Parquet index is a `DatetimeIndex`; it does not validate required columns, ordering, duplicates, nulls, or usable history before handing the frame to strategy/ML code.

The standalone pipeline loads Parquet directly or uses `quant_bt.data.mt5_loader.MT5CSVLoader` for other path suffixes. It filters optional dates, requires at least **5,000 bars**, and requires at least **200 labeled signals**. Its defaults include M5, five folds, a 20-bar label horizon, 40-bar embargo, SVM enabled, HPO enabled, and 30 HPO trials with a 300-second timeout. The CLI can override several of these. These are source defaults, not a recently executed command.

### Candidate generation and feature vector

Both trees build signal-time features from the current/past OHLCV frame: trend/moving-average relationships; RSI, MACD, stochastic and CCI; ATR/Bollinger and rolling volatility; volume z-score; efficiency/autocorrelation/variance-ratio proxies; direction; strategy family; and time/session encodings.

Important details:

- The API package's `FeaturePipeline` has a fixed strategy-to-family dictionary. It matches exact names; callers passing names such as `quantX: adx_trend` instead of `adx_trend` may be assigned the `unknown` family.
- The standalone pipeline catches feature extraction exceptions, logs a warning, substitutes an empty feature row, then fills missing values with zero. This can turn broken feature extraction into apparently valid training data.
- In the API package, `MLInferenceEngine._collect_candidates` catches strategy-generation exceptions and continues without surfacing them. A strategy failure can therefore look like “no signal” rather than a reported inference error.
- Feature parity between the data/training path and the live inference path has not been validated with golden vectors. Missing feature columns are aligned/fill-zero by the model base class; that is compatibility behavior, not proof of parity.

### Labels and sample weighting

The API trainer's default barrier configuration is fixed-percent unless a barrier config is supplied through the API. The checked artifacts record ATR barriers: 14-period ATR, 1.5x stop, 3.0x target, 20-bar horizon, and time-decay sample weights with a 10-bar half-life. The dataset builder:

1. Replays each configured strategy.
2. Uses the next bar's open as entry price for a signal timestamp.
3. Checks future highs/lows against stop/target barriers; if both are crossed within one candle, it conservatively assumes stop loss first.
4. Falls back to the horizon close for a vertical-barrier exit.
5. Applies configured cost bps to the R-multiple and records barrier/holding/weight fields.

The standalone builder also trims data to 30,000 bars by default and caps each strategy at 2,000 signals; it has a warmup period. The progressive objective pipeline can combine historical replay, stored backtest verdicts, and live-trade records, with configurable weighting and subsampling. That hybrid objective is not equivalent to the API package's standard `MLTrainer` dataset.

## 3. Training and model behavior

The API package's `MLTrainer` builds signal features, derives forward regime targets, creates purged walk-forward folds, then trains:

- LightGBM profitability filter.
- Optional SVM profitability filter.
- LambdaRank signal ranker.
- Huber R-multiple regressor.
- LightGBM regime classifier and optional SVM regime classifier.
- Meta-labeler using strategy direction and realized R.
- LGBM-only or heterogeneous ensemble.

The heterogeneous combiner blends model outputs, gates on meta probability and regime, and reduces position size with filter disagreement. The default heterogeneous config has explicit model weights and a minimum ensemble-score threshold. It returns `take_trade`, final direction, score/probabilities, regime and size multiplier; it is a signal filter/scorer, not an order-execution or portfolio-risk engine.

The API package persists `fold_models.pkl`, `reports.pkl`, and `metadata.json`. Its loader uses `pickle.load`; the VPS inference route uses `joblib.load`. **Only load artifacts from a trusted source.** Artifact files were inspected only by listing names/sizes and reading JSON metadata; pickle files were intentionally not deserialized.

The standalone pipeline additionally emits `report.json`; the CLI's `validate` and `list` subcommands read that JSON report. The progressive trainer discovers symbol/timeframe cells, stores resume state, and invokes the standalone pipeline on a temporary Parquet input. Its defaults include three strategies per cell, three folds, up to 30,000 bars, and 2,000 signals per strategy.

## 4. QuantX VPS integration and operational interfaces

The API registers routes beneath `/api/{settings.api_version}` (default `v1`) in `quantX\vps\api\main.py`. The relevant routes require `auth_required` (JWT bearer token or API key):

| Method and route | Behavior |
|---|---|
| `POST /api/v1/training` | Accepts `strategy_names`, `data_b64` (Parquet OHLCV), optional labeling/barrier/ensemble settings, `n_splits`, and `use_svm`; writes a temporary Parquet and queues a Celery task; returns `job_id`. |
| `GET /api/v1/training/{job_id}` | Returns Celery job status/progress/result/error. |
| `GET /api/v1/models` | Lists model directories and whether `reports.pkl` exists; reads optional `ACTIVE` marker. |
| `POST /api/v1/models/{version}/activate` | Writes the selected version into `ACTIVE` after checking for `fold_models.pkl`. |
| `POST /api/v1/inference/signals` | Requires `model_version`, `strategy_names`, and `data_b64`; loads that version's fold models, generates decisions, returns `decisions` and `model_version`. |
| `POST /api/v1/inference/outcomes` | Requires an outcome `model_version`, `strategy_names`, and Parquet `data_b64` with supplied `session` labels; returns advisory TP-first, adverse-first, timeout, opposing-signal probabilities, and expected R. |
| `GET /api/v1/inference/latest` | Reads cached `latest_signals.json`; returns an empty `signals` list if the cache file does not exist. |

The API inference routes take an explicit `model_version`; they do **not** consult the `ACTIVE` marker. The local `QuantClient` exposes model listing/activation and latest-signal polling, training submission/status polling, and an `infer_outcomes` wrapper; it still does not expose a wrapper for `POST /inference/signals`. No timeout/retry behavior is implemented by the server route itself. The API's `_decode_data` expects base64 Parquet and a `DatetimeIndex`; the routes do not enforce an inference bar-count cap.

Do not treat `quantX\quant_ml\run_ml_pipeline.py` as the operational command: it contains an undefined `load_your_data()`, passes an `EnsembleConfig` into a trainer that defaults to SVM/heterogeneous mode, and prints `p_win` although the heterogeneous output does not provide that column. It also contains at least one strategy spelling that differs from the feature-family map. Use the actual VPS training API or write a verified project-specific training script instead.

The VPS requirements file pins FastAPI, pandas, NumPy, LightGBM, scikit-learn, SciPy, joblib, PyArrow, and related server dependencies, but its `quant-strategies`, `quant-ml`, and `quant-bt` VCS URLs are placeholders (`your-git`), so this manifest is not independently installable as written. No standalone dependency manifest was found in the inspected `GenomeX\quant_ml` tree.

## 5. Artifact inventory and what can be claimed

Two version directories were found under `quantX\data\models`:

| Version | Safe metadata facts |
|---|---|
| `v20261109_breakx1200_m5_adx_atr` | Heterogeneous, SVM enabled, five folds, `adx_trend`, BreakX 1200 M5, 100,000 bars from `2025-10-18T20:15:00` through `2026-10-01T14:20:00`; ATR barriers as above; metadata records 120.55 seconds. |
| `v20261109_breakx1200_m5_adx_atr_v2` | Same recorded data/config; metadata records 185.33 seconds and a five-fold validation summary: mean filter AUC `0.5138`, mean meta AUC `0.6143`, mean ensemble edge `+0.3374`. |

Both directories contain `fold_models.pkl`, `reports.pkl`, and `metadata.json`. No independent test set, report provenance, per-fold values, sample/trade count, or live performance was established from the safe metadata inspection. The positive v2 `mean_ensemble_edge` must not be interpreted as a trustworthy prospective edge because the trainer uses each fold's test set during model selection/early stopping/calibration and then reports performance on that same set.

Do not claim these are deployed/active models merely because they exist. Confirm deployment state and model-version compatibility through controlled operational checks before any use.

## 6. Findings, limitations, and prioritized fixes

### P0 — evaluation leakage; revalidate before trusting reported edge

**Both training implementations use the held-out fold for fitting decisions.**

- In `quantX\quant_ml\training\trainer.py`, `X_test` is supplied as validation data to LightGBM filter/ranker/regressor/regime training. It is also passed to `MetaLabeler.fit`, where the filter is calibrated using test probabilities and test labels. The combiner is then evaluated on that same `X_test`.
- In `GenomeX\quant_ml\pipeline.py`, the optional HPO objective receives `X_test/y_test`, chooses filter parameters using test AUC/precision, and the same fold is subsequently scored. The test fold is also passed into model early stopping and meta calibration.
- The regime target uses a 30-bar forward return (`RegimeClassifier.build_regime_labels`), while split purge/horizon defaults are commonly 20 bars. The split implementation works in dataset-row positions, not actual market-bar timestamps or each sample's true label-end time. Multiple strategies can produce overlapping/duplicate-time samples, so a fixed positional purge may not establish that all labels end before the test interval.

**Impact:** existing fold metrics, including stored ensemble edge and the v2 metadata summary, are optimistically biased/contaminated and cannot support an OOS or profitability claim.

**Recommended sequence:** reserve a final chronological holdout untouched by HPO, early stopping, calibration, threshold selection, and feature choices; do all tuning/calibration inside earlier training windows; purge using each event's actual end timestamp (including regime target horizon); then evaluate once and report per-fold distributions, costs, trade counts, drawdown and uncertainty. Re-run existing versions only after correcting the methodology.

### P1 — queued training task can fail after saving artifacts

`quantX\vps\api\workers\training_tasks.py` calls `np.mean(...)` for heterogeneous training summaries but does not import NumPy. For SVM-enabled jobs, this can raise `NameError` after `trainer.save(save_dir)` has already written artifacts, causing Celery to report failure while a model directory exists. Add the missing import and test both successful and failing task paths before relying on job status as an artifact indicator.

### P1 — integration tests have no visible input fixture

`quantX\tests\test_integration.py` references global `df` in its tests, but no `conftest.py` was found under `quantX` and no fixture or local definition of `df` appears in the test file. The tests will fail when those test functions execute unless data is injected externally. Create a deterministic local OHLCV fixture and avoid tests that train full models unless explicitly marked/integration-gated. Tests were not run during this read-only handoff.

### P1 — silent failures can masquerade as empty inference

The API inference engine catches all exceptions while generating strategy signals and silently skips that strategy. The HTTP route may consequently return an empty decision list without identifying a failed strategy. It also does not validate model fold contents, required data columns, or index quality before scoring. Add input validation and per-strategy diagnostics/error reporting; distinguish “no candidate signal” from “strategy failed.”

### P2 — active model selection does not control explicit inference

Model activation writes `ACTIVE`, but `POST /inference/signals` requires a caller-supplied `model_version` and loads exactly that version. Either document that callers own version selection or make the inference contract consistently honor the active marker. The local client currently offers activation but not a POST-inference wrapper.

### P2 — sample/monitoring paths are incomplete

- `quantX\quant_ml\monitoring\performance.py` references `Dict` and `pd` without importing them; importing/using this class is not verified and can fail at module definition.
- `quantX\quant_ml\training\trainer_hetero.py` has a `pd.DataFrame` annotation without importing pandas at module scope; it is separate from the main `MLTrainer` path.
- `quant_ml\run_ml_pipeline.py` issues are listed above; do not treat it as a tested deployment recipe.
- Root `quant_ml\monitoring\performance.py` currently contains only a comment, not an implementation.
- No matching `ml_gate_server.py` was found in the inspected code search; the concrete service integration is the FastAPI VPS API, not a standalone gate server.

### P2 — metric and data-contract caveats

- Dataset records can overlap in time and across strategies; counts are signals, not independent trades.
- The reported R and edge depend on the modeled barrier/cost assumptions and do not include a verified broker execution model, slippage/spread by symbol/session, sizing risk, concurrency limits, or portfolio-level exposure constraints.
- Strategy-family encoding and feature generation need a train-vs-live parity test. Prefix/name mismatches can collapse family features to `unknown`.
- A ranking score is normalized by rank among the current inference batch in the combiners. Therefore its contribution can depend on what other candidate signals happen to be present in that batch.
- Pickle/joblib model artifacts are executable serialization formats; only deserialize trusted, integrity-checked files.

## 7. Safe commands and operational notes

These are source-derived command shapes, **not commands executed or validated here**. Run from the project directory/environment that resolves the corresponding package and its `quant_bt` / strategy dependencies.

Standalone pipeline:

```powershell
python -m quant_ml.cli --help
python -m quant_ml.cli train --data "C:\path\to\ohlc.csv" --strategies "quantX: adx_trend" --folds 5 --barrier atr --hpo
python -m quant_ml.cli list --models-root "C:\path\to\models"
python -m quant_ml.cli validate --version <version> --models-root "C:\path\to\models"
```

Progressive discovery/training (this may access local MT5 CSV/trade/backtest data and writes state/models; inspect paths and options before execution):

```powershell
python -m quant_ml.progressive.cli --help
python -m quant_ml.progressive.cli run --limit 3
python -m quant_ml.progressive.cli status
python -m quant_ml.progressive.cli plan --limit 3
```

The FastAPI endpoints are the live integration contract; the local client expects the server URL and auth credentials to be configured explicitly. Do not start the service or submit a training job as part of reading this handoff.

## Implementation addendum: QuantX optimizer and outcome inference

The QuantX package now also contains:

- `quant_bt.evolution_optimizer`: seeded Genetic Algorithm and Differential Evolution searches over joint numeric strategy parameters, evaluated by strategy/symbol/timeframe/regime/session. Inputs must include provided session labels. Outputs include a versioned `parameter_map.json` with exact contexts and wildcard fallback cells, metadata, summary and skipped-cell reports. Fitness uses train/validation profit factor with drawdown, instability and sample penalties; the chronological holdout is reserved for final evaluation.
- `quant_ml.training.outcome_trainer` and `quant_ml.inference.outcomes`: separately fit TP-first, adverse-barrier-first, timeout and opposing-signal probabilities; train/calibration/test partitions are chronological and event-exit-purged. Inference also requires supplied session labels and a context represented in training data. Probabilities are advisory, not a trade execution gate.
- `POST /api/v1/inference/outcomes` and `QuantClient.infer_outcomes`: authenticated API and client path for outcome probabilities.
- `quant_live.outcome_engine` and `quant_live.outcome_cli`: an adjacent paper engine/entrypoint that records probabilities in signal metadata and can optionally use the optimizer's parameter map. It leaves the original `quant_live.cli` behavior intact. Sim/CSV data feeds preserve `session`; MT5 currently does not supply it, so the outcome metadata explicitly reports that inference is unavailable until a session label is provided.

Example command shapes (run from `quantX` with its dependencies installed):

```powershell
python -m quant_bt.evolution_optimizer --help
python -m quant_ml.training.outcome_trainer --data data\bars_with_sessions.parquet --strategies adx_trend --output data\models\outcome_v1 --version outcome_v1
python -m quant_live.outcome_cli sim --model data\models\outcome_v1\outcome_model.pkl --parameter-map results\quantx_evolution\parameter_map.json --csv data\bars_with_sessions.csv --speed 60 --symbol XAUUSD_i --timeframe M5
```

For optimization, supply a strategy config and a data directory containing Parquet OHLCV files with a `session` column; inspect the `--help` options because the default data/config paths are workspace-specific.

The outcome model artifact must be copied/placed under the VPS model directory as `<model_dir>/<model_version>/outcome_model.pkl` before using the API route. The model was not trained or deployed in this implementation task. These additions do not remedy the older `MLTrainer` fold leakage described above, and neither optimizer holdout metrics nor model probabilities establish live profitability.

The outcome trainer defaults to fixed barriers of 1% stop / 2% target, matching the paper engine's default exits; it ignores strategy-provided stops when creating these outcome labels. If the engine is configured with different exits or an ATR-trained model, the live signal metadata carries a barrier-mismatch warning. “Timeout” is label-horizon expiration, not a time-based close in the current paper engine.

The route source syntax-checks, but API runtime integration could not be exercised from this checkout: `vps/api/security.py` imports `vps/api/db/session.py` and `vps/api/db/models.py`, and that `db` package is absent here.

## 8. Suggested next work

1. **Choose and document one authoritative package path** for training/deployment. Current source evidence points to `GenomeX\quantX\quant_ml` for the VPS integration, while this root tree is a separate experimental pipeline.
2. **Repair the training/evaluation protocol first** and add deterministic tests proving no test-fold rows are used for HPO, early stopping, or calibration.
3. Fix the worker's missing NumPy import and the missing test fixture; validate artifacts/job status are consistent.
4. Add a validated input contract and observable strategy failures to inference; clarify how active model version selection works.
5. Build a golden-vector parity test from the same OHLCV frame and signal across training and live inference; compare feature names/values and decision columns for both combiner modes.
6. Only then retrain, preserve metadata/source hashes, and evaluate on a genuinely untouched chronological holdout with realistic transaction costs and portfolio constraints.

## 9. Evidence boundaries

- Source reviewed included the two package trees, QuantX VPS inference/training/model routes and worker, the local HTTP client, package requirements, integration test, and the two model metadata JSON files.
- The source and metadata claims above are based on static inspection. No training, API call, test suite, or model deserialization was performed.
- Model pickle contents, actual active-model state on a running VPS, environment-specific imports, full artifact provenance, and live/Paper performance remain unverified.