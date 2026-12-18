# local/quant_client.py
import requests
import pandas as pd
import base64
import io
import time
from typing import Optional, List
from dataclasses import dataclass


@dataclass
class QuantClientConfig:
    base_url: str = "https://api.yourdomain.com"
    api_version: str = "v1"
    api_key: Optional[str] = None
    jwt_token: Optional[str] = None
    timeout: int = 60


class QuantClient:
    """SDK for interacting with the VPS."""
    
    def __init__(self, config: QuantClientConfig):
        self.cfg = config
        self.base = f"{config.base_url}/api/{config.api_version}"
        self.session = requests.Session()
        if config.api_key:
            self.session.headers['X-API-Key'] = config.api_key
        if config.jwt_token:
            self.session.headers['Authorization'] = f"Bearer {config.jwt_token}"
    
    # ============ AUTH ============
    def login(self, username: str, password: str) -> str:
        r = self.session.post(
            f"{self.base}/auth/login",
            json={"username": username, "password": password},
        )
        r.raise_for_status()
        token = r.json()['access_token']
        self.session.headers['Authorization'] = f"Bearer {token}"
        return token
    
    # ============ STRATEGIES ============
    def list_strategies(self) -> dict:
        r = self.session.get(f"{self.base}/strategies")
        r.raise_for_status()
        return r.json()
    
    def generate_signals(
        self, strategy_name: str, df: pd.DataFrame,
        config: dict = None, params: dict = None,
    ) -> pd.DataFrame:
        """Send data to server, receive signals."""
        data_b64 = _encode_parquet(df)
        r = self.session.post(
            f"{self.base}/strategies/{strategy_name}/signals",
            json={'data_b64': data_b64, 'config': config, 'params': params},
            timeout=self.cfg.timeout,
        )
        r.raise_for_status()
        body = r.json()
        
        # Reconstruct signals
        signals = pd.DataFrame(body['signals'])
        if len(signals) > 0:
            signals['timestamp'] = pd.to_datetime(signals['timestamp'])
            signals = signals.set_index('timestamp')
        return signals
    
    # ============ BACKTEST ============
    def submit_backtest(self, strategy_name: str, df: pd.DataFrame,
                        config: dict = None, params: dict = None,
                        ml_filter: bool = False, model_version: str = None) -> str:
        data_b64 = _encode_parquet(df)
        r = self.session.post(
            f"{self.base}/backtest",
            json={
                'strategy_name': strategy_name,
                'data_b64': data_b64,
                'config': config, 'params': params,
                'use_ml_filter': ml_filter,
                'model_version': model_version,
            },
            timeout=300,
        )
        r.raise_for_status()
        return r.json()['job_id']
    
    def wait_backtest(self, job_id: str, poll_interval: float = 2.0,
                      timeout: float = 600) -> dict:
        start = time.time()
        while time.time() - start < timeout:
            r = self.session.get(f"{self.base}/backtest/{job_id}")
            r.raise_for_status()
            status = r.json()
            if status['status'] in ('completed', 'failed'):
                return status
            time.sleep(poll_interval)
        raise TimeoutError(f"Backtest {job_id} did not complete within {timeout}s")
    
    def backtest(self, strategy_name: str, df: pd.DataFrame, **kwargs) -> dict:
        """Convenience: submit + wait + return result."""
        job_id = self.submit_backtest(strategy_name, df, **kwargs)
        return self.wait_backtest(job_id)
    
    # ============ TRAINING ============
    def submit_training(self, strategy_names: List[str], df: pd.DataFrame,
                        labeling: dict = None, ensemble: dict = None,
                        n_splits: int = 5) -> str:
        data_b64 = _encode_parquet(df)
        r = self.session.post(
            f"{self.base}/training",
            json={
                'strategy_names': strategy_names,
                'data_b64': data_b64,
                'labeling': labeling or {},
                'ensemble': ensemble or {},
                'n_splits': n_splits,
            },
            timeout=600,
        )
        r.raise_for_status()
        return r.json()['job_id']
    
    def wait_training(self, job_id: str, poll_interval: float = 5.0,
                      timeout: float = 3600) -> dict:
        start = time.time()
        while time.time() - start < timeout:
            r = self.session.get(f"{self.base}/training/{job_id}")
            r.raise_for_status()
            status = r.json()
            if status['status'] in ('success', 'completed', 'failure'):
                return status
            time.sleep(poll_interval)
        raise TimeoutError(f"Training {job_id} did not complete within {timeout}s")
    
    # ============ MODELS ============
    def list_models(self) -> dict:
        r = self.session.get(f"{self.base}/models")
        r.raise_for_status()
        return r.json()
    
    def activate_model(self, version: str) -> dict:
        r = self.session.post(f"{self.base}/models/{version}/activate")
        r.raise_for_status()
        return r.json()
    
    # ============ LIVE SIGNALS (polling) ============
    def latest_signals(self) -> dict:
        r = self.session.get(f"{self.base}/inference/latest")
        r.raise_for_status()
        return r.json()

    def infer_outcomes(
        self,
        model_version: str,
        strategy_names: List[str],
        df: pd.DataFrame,
    ) -> pd.DataFrame:
        """Return advisory TP/adverse/timeout probabilities for latest signals."""
        if "session" not in df.columns:
            raise ValueError("Inference data must include provided session labels")
        data_b64 = _encode_parquet(df)
        r = self.session.post(
            f"{self.base}/inference/outcomes",
            json={
                "model_version": model_version,
                "strategy_names": strategy_names,
                "data_b64": data_b64,
            },
            timeout=self.cfg.timeout,
        )
        r.raise_for_status()
        probabilities = pd.DataFrame(r.json()["probabilities"])
        if "timestamp" in probabilities.columns:
            probabilities["timestamp"] = pd.to_datetime(
                probabilities["timestamp"], errors="raise"
            )
        return probabilities


def _encode_parquet(df: pd.DataFrame) -> str:
    buf = io.BytesIO()
    df.to_parquet(buf, engine='pyarrow')
    return base64.b64encode(buf.getvalue()).decode('ascii')