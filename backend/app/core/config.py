"""Application configuration loaded strictly from environment variables."""

import base64
from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized runtime settings with safe local defaults."""

    app_name: str = "JobPilot AI"
    app_env: str = "development"
    log_level: str = ""
    http_retry_attempts: int = 2
    database_url: str = "sqlite:///./jobpilot.db"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174"
    admin_password: str = ""

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_webhook_secret: str = ""
    telegram_use_webhook: bool = False

    quiz_bot_token: str = ""
    quiz_webhook_secret: str = ""
    quiz_batch_times_ist: str = "10:30,13:30,16:30"
    quiz_batch_size: int = 3

    gmail_credentials_path: str = ""
    resume_pdf_path: str = ""
    google_sheets_credentials_path: str = ""
    google_sheet_id: str = ""

    gmail_oauth_b64: str = ""
    gmail_token_b64: str = ""
    google_sheets_key_b64: str = ""

    score_threshold: float = 6.0
    approval_expiry_hours: int = 24
    dry_run_emails: bool = False
    auto_send_hr_emails: bool = True
    test_email_recipient: str = "dinesh15831@gmail.com"

    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    jooble_api_key: str = ""
    jooble_country: str = "in"
    snov_client_id: str = ""
    snov_client_secret: str = ""
    snov_monthly_limit: int = 50
    snov_daily_cap: int = 3
    hunter_api_key: str = ""
    hunter_monthly_limit: int = 25
    hunter_daily_cap: int = 3
    firecrawl_api_key: str = ""
    firecrawl_monthly_limit: int = 800
    firecrawl_daily_cap: int = 25
    firecrawl_min_jd_chars: int = 400
    firecrawl_discovery_limit_per_run: int = 5

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


def materialize_secret_files(settings: Settings) -> None:
    """Decode base64-encoded JSON credentials from env vars to disk when not already present."""
    mappings = [
        (settings.gmail_oauth_b64, settings.gmail_credentials_path or "gmail-oauth.json"),
        (settings.gmail_token_b64, "gmail-token.json"),
        (settings.google_sheets_key_b64, settings.google_sheets_credentials_path or "google-sheets-key.json"),
    ]
    for b64_val, target_path in mappings:
        if not b64_val or not target_path:
            continue
        p = Path(target_path)
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(base64.b64decode(b64_val.strip()))


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
