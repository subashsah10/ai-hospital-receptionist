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
    qdrant_url: str = "http://127.0.0.1:6333"

    llm_provider: Literal["gemini", "sarvam"] = "sarvam"  # Gemini is then the backup; see BUILD_PLAN.md
    sarvam_api_key: SecretStr = SecretStr("")
    sarvam_llm_model: str = "sarvam-105b-conversations"
    sarvam_llm_rpm: int = 55  # the pay-as-you-go plan allows 60

    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_backup_model: str = "gemini-3.1-flash-lite"  # empty turns the backup off
    gemini_backup_after_s: float = 2.5  # ask the backup too if the main model is this slow
    gemini_rpm: int = 14  # per model; the free tier allowed 15 a minute when checked
    gemini_max_wait_s: float = 2.0  # how long a live caller may wait for quota; evals raise this

    livekit_url: str = "ws://127.0.0.1:7880"
    livekit_api_key: str = ""
    livekit_api_secret: SecretStr = SecretStr("")
    backend_url: str = "http://127.0.0.1:8000"  # used by the voice worker
    sarvam_stt_url: str = ""  # only to test a dropped connection through a proxy
    sarvam_stt_stream: Literal["fast", "balanced"] = "fast"
    sarvam_stt_silence_ms: int = 600  # silence that ends the caller's turn; lower is quicker but cuts off pauses
    sarvam_tts_model: str = "bulbul:v4-flash"
    sarvam_tts_speaker: str = "ishita_enhi_customer"  # one voice for English and Hindi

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
