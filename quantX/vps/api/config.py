# vps/api/config.py
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False)
    
    environment: str = "production"
    api_version: str = "v1"
    
    # Database
    database_url: str
    sync_database_url: str
    
    # Queue
    redis_url: str
    celery_broker_url: str
    celery_result_backend: str
    
    # Auth
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expiry_minutes: int = 1440
    
    # Storage
    model_dir: str = "/data/models"
    dataset_dir: str = "/data/datasets"
    backtest_dir: str = "/data/backtests"
    
    # Limits
    max_backtest_bars: int = 2_000_000
    max_concurrent_jobs: int = 4
    
    # CORS (for browser clients only; MT5 bridge uses direct HTTPS)
    allowed_origins: list[str] = ["https://app.yourdomain.com"]


settings = Settings()