"""Application configuration loaded strictly from environment variables."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized runtime settings with safe local defaults."""

    app_name: str = "JobPilot AI"
    app_env: str = "development"
    database_url: str = "sqlite:///./jobpilot.db"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    gmail_credentials_path: str = ""
    resume_pdf_path: str = ""
    google_sheets_credentials_path: str = ""
    google_sheet_id: str = ""

    score_threshold: float = 7.0
    approval_expiry_hours: int = 24
    dry_run_emails: bool = True

    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    jooble_api_key: str = ""
    jooble_country: str = "in"
    snov_client_id: str = ""
    snov_client_secret: str = ""
    snov_monthly_limit: int = 50
    snov_daily_cap: int = 3

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
