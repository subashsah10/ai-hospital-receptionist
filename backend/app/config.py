from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    app_env: Literal["demo", "test", "production"] = "production"
    database_url: str
    test_database_url: str = ""
    redis_url: str = "redis://127.0.0.1:6379/0"

    phone_hmac_key: SecretStr = Field(min_length=32)
    otp_hmac_key: SecretStr = Field(min_length=32)
    staff_token: SecretStr = Field(min_length=32)
    service_token: SecretStr = Field(min_length=32)

    otp_ttl_s: int = 300
    otp_max_attempts: int = 3
    verification_ttl_s: int = 1800
    pending_action_ttl_s: int = 300
    escalation_ack_timeout_s: int = 60
    safety_hold_timeout_s: int = 4
    db_lock_timeout_ms: int = 3000

    @property
    def is_demo(self) -> bool:
        return self.app_env in ("demo", "test")


@lru_cache
def get_settings() -> Settings:
    return Settings()
