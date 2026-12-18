"""Local HTTP adapter for QuantX's advisory ML inference engine.

Run with ``python ml_gate_server.py --model-version <version>``. ``POST /gate``
expects ``strategy``, ``symbol``, ``direction`` (1 or -1), and ``bars``: an
ascending list of timestamped OHLCV objects. Decisions never place orders.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


LOGGER = logging.getLogger(__name__)
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MIN_HISTORY_BARS = 200
MAX_HISTORY_BARS = 10_000
QUANTX_ROOT = Path(__file__).resolve().parent.parent / "quantX"
if QUANTX_ROOT.is_dir() and str(QUANTX_ROOT) not in sys.path:
    sys.path.insert(0, str(QUANTX_ROOT))

_fold_models: list[dict[str, Any]] | None = None
_trained_strategies: set[str] = set()
_trained_symbol: str | None = None
_model_version: str | None = None


class GateRequestError(ValueError):
    """Raised when a gate request does not match the inference contract."""


def load_engine(version: str, model_root: Path = Path("data/models")) -> None:
    """Load a trusted, locally saved QuantX model version."""
    global _fold_models, _trained_strategies, _trained_symbol, _model_version

    if not version or version in {".", ".."} or any(
        separator in version for separator in ("/", "\\")
    ):
        raise ValueError("model version must be a single directory name")

    model_root = model_root.resolve()
    model_dir = (model_root / version).resolve()
    if model_dir.parent != model_root or not model_dir.is_dir():
        raise FileNotFoundError(f"Model version not found under {model_root}: {version}")

    metadata_path = model_dir / "metadata.json"
    if not metadata_path.is_file():
        raise FileNotFoundError(f"Model metadata not found: {metadata_path}")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    strategies = metadata.get("strategies")
    if not isinstance(strategies, list) or not strategies or not all(
        isinstance(name, str) and name.strip() for name in strategies
    ):
        raise ValueError("model metadata must contain a non-empty strategies list")

    from quant_ml.training.trainer import MLTrainer

    trainer = MLTrainer.load(str(model_dir))
    if not trainer.fold_models:
        raise ValueError(f"Model version contains no trained folds: {version}")

    _fold_models = trainer.fold_models
    _trained_strategies = set(strategies)
    symbol = metadata.get("symbol")
    _trained_symbol = symbol.strip() if isinstance(symbol, str) and symbol.strip() else None
    _model_version = version
    LOGGER.info(
        "Loaded model version %s with %d fold(s) and %d strategy/strategies",
        version,
        len(_fold_models),
        len(_trained_strategies),
    )


def _parse_bars(value: Any) -> pd.DataFrame:
    if not isinstance(value, list):
        raise GateRequestError("'bars' must be a list of OHLCV records")
    if len(value) < MIN_HISTORY_BARS:
        raise GateRequestError(
            f"'bars' must contain at least {MIN_HISTORY_BARS} records"
        )
    if len(value) > MAX_HISTORY_BARS:
        raise GateRequestError(
            f"'bars' may contain at most {MAX_HISTORY_BARS} records"
        )

    required = ("timestamp", "open", "high", "low", "close", "volume")
    if any(not isinstance(row, dict) for row in value):
        raise GateRequestError("every bar must be a JSON object")
    if any(any(key not in row for key in required) for row in value):
        raise GateRequestError(
            "each bar must include timestamp, open, high, low, close, and volume"
        )

    try:
        timestamps = pd.to_datetime(
            [row["timestamp"] for row in value], errors="coerce", utc=True,
        )
    except (TypeError, ValueError, OverflowError) as error:
        raise GateRequestError("bar timestamps must be valid ISO-8601 values") from error
    if timestamps.isna().any():
        raise GateRequestError("bar timestamps must be valid ISO-8601 values")
    if timestamps.has_duplicates or not timestamps.is_monotonic_increasing:
        raise GateRequestError("bar timestamps must be unique and increasing")

    frame = pd.DataFrame(
        [{key: row[key] for key in required[1:]} for row in value],
        index=pd.DatetimeIndex(timestamps, name="timestamp"),
    )
    try:
        frame = frame.astype(float)
    except (TypeError, ValueError) as error:
        raise GateRequestError("OHLCV values must be numeric") from error
    if not np.isfinite(frame.to_numpy()).all():
        raise GateRequestError("OHLCV values must be finite")
    if (frame[["open", "high", "low", "close"]] <= 0).any().any():
        raise GateRequestError("OHLC prices must be positive")
    if (frame["volume"] < 0).any():
        raise GateRequestError("volume must be non-negative")
    if (
        (frame["high"] < frame[["open", "close", "low"]].max(axis=1)).any()
        or (frame["low"] > frame[["open", "close", "high"]].min(axis=1)).any()
    ):
        raise GateRequestError("bar high/low values are inconsistent with OHLC")
    return frame


def evaluate_request(body: Any) -> dict[str, Any]:
    """Return one advisory decision for the requested strategy and side."""
    if _fold_models is None:
        raise RuntimeError("no ML model is loaded")
    if not isinstance(body, dict):
        raise GateRequestError("request body must be a JSON object")

    strategy = body.get("strategy")
    symbol = body.get("symbol")
    direction = body.get("direction")
    if not isinstance(strategy, str) or not strategy.strip():
        raise GateRequestError("'strategy' must be a non-empty string")
    if not isinstance(symbol, str) or not symbol.strip():
        raise GateRequestError("'symbol' must be a non-empty string")
    if isinstance(direction, bool) or direction not in (1, -1):
        raise GateRequestError("'direction' must be 1 or -1")
    if strategy not in _trained_strategies:
        return {
            "take": False,
            "reason": "strategy_not_in_model",
            "strategy": strategy,
            "symbol": symbol,
            "model_version": _model_version,
        }
    if _trained_symbol and symbol.strip().casefold() != _trained_symbol.casefold():
        return {
            "take": False,
            "reason": "symbol_not_in_model",
            "strategy": strategy,
            "symbol": symbol,
            "trained_symbol": _trained_symbol,
            "model_version": _model_version,
        }

    bars = _parse_bars(body.get("bars"))
    from quant_ml.ensemble.combiner import EnsembleConfig
    from quant_ml.inference.engine import MLInferenceEngine

    engine = MLInferenceEngine(
        trained_models=_fold_models,
        strategy_names=[strategy],
        ensemble_config=EnsembleConfig(),
    )
    decisions = engine.evaluate_signal(bars, strategy, int(direction))
    decision = decisions.iloc[-1]
    p_win = float(decision["p_win"])
    size_multiplier = float(decision["size_multiplier"])
    return {
        "take": bool(decision["take_trade"]),
        "reason": "approved" if bool(decision["take_trade"]) else "model_rejected",
        "strategy": strategy,
        "symbol": symbol,
        "direction": int(decision["final_direction"]),
        "p_win": p_win if math.isfinite(p_win) else None,
        "size_multiplier": (
            size_multiplier if math.isfinite(size_multiplier) else 0.0
        ),
        "model_version": _model_version,
    }


class GateHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/health":
            self._respond(404, {"error": "not found"})
            return
        self._respond(200, {
            "status": "ready" if _fold_models is not None else "model_not_loaded",
            "model_version": _model_version,
        })

    def do_POST(self) -> None:
        if self.path != "/gate":
            self._respond(404, {"error": "not found"})
            return

        try:
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                raise GateRequestError("Content-Length is required")
            try:
                length = int(raw_length)
            except ValueError as error:
                raise GateRequestError("Content-Length must be an integer") from error
            if length <= 0 or length > MAX_REQUEST_BYTES:
                raise GateRequestError(
                    f"request body must be between 1 and {MAX_REQUEST_BYTES} bytes"
                )
            body = json.loads(self.rfile.read(length))
            result = evaluate_request(body)
            self._respond(200, result)
        except (
            GateRequestError, json.JSONDecodeError, UnicodeDecodeError,
        ) as error:
            self._respond(400, {"take": False, "reason": str(error)})
        except RuntimeError as error:
            self._respond(503, {"take": False, "reason": str(error)})
        except Exception:
            LOGGER.exception("ML gate inference failed")
            self._respond(500, {"take": False, "reason": "inference_error"})

    def _respond(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: Any) -> None:
        LOGGER.info("%s - %s", self.address_string(), format % args)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve QuantX ML trade-gate decisions.")
    parser.add_argument("--model-version", required=True)
    parser.add_argument("--model-root", type=Path, default=Path("data/models"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5055)
    args = parser.parse_args()
    if not 0 < args.port < 65536:
        parser.error("--port must be between 1 and 65535")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_engine(args.model_version, args.model_root)
    server = HTTPServer((args.host, args.port), GateHandler)
    LOGGER.info("ML gate listening on http://%s:%d/gate", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("Shutting down ML gate")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
