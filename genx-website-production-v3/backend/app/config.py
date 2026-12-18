from pathlib import Path                      # NEW (add at top)

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    genx_root: str = str(Path(__file__).resolve().parents[1])   # CHANGED (was ".")
    jwt_secret: str = "change-me"
    jwt_algorithm: str = "HS256"
    jwt_expires_minutes: int = 1440
    database_url: str = "sqlite:///./genx.db"
    allowed_origins: str = "http://localhost:3000"
    resend_api_key: str = ""
    resend_from_email: str = "GenX <noreply@genx.vortech.markets>"
    newsletter_enabled: bool = False
    newsletter_from_email: str = "GenX <genxinbox@genx.vortech.markets>"
    newsletter_reply_to: str = "genxinbox@genx.vortech.markets"
    newsletter_daily_utc_hour: int = Field(default=9, ge=0, le=23)
    genx_engine_token: str = ""
    master_token: str = ""
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    flutterwave_secret_key: str = ""
    flutterwave_webhook_hash: str = ""
    @property
    def allowed_origins_list(self) -> List[str]:
        return [o.strip() for o in self.allowed_origins.split(",")]

settings = Settings()