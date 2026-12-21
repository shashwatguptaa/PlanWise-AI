from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    TELEGRAM_ADMIN_ID: int | None = Field(None, gt=0)
    TELEGRAM_ADMIN_USERNAME: str = ""
    ASSISTANT_TRIAL_LIMIT: int = Field(4, ge=0, le=100000)
    AI_CALLS_PER_MINUTE: int = Field(12, ge=1, le=600)
    APP_ENV: Literal["development", "production"] = "development"
    EMBED_TELEGRAM: bool = True
    DB_CONNECTION: str
    SECRET_KEY: str = Field(min_length=32)
    ALGORITHM: Literal["HS256", "HS384", "HS512"] = "HS256"
    EXP_TIME: int = Field(default=30, gt=0)
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = "http://127.0.0.1:8011/integrations/google/callback"
    REDIS_URL: str = "redis://127.0.0.1:6381/0"
    WA_TOKEN: str = ""
    WA_PHONE_ID: str = ""
    WA_TEMPLATE: str = ""
    WA_LANGUAGE: str = "en_US"
    WA_VERSION: str = ""
    WA_RECIPIENTS: dict[str, str] = {}
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    MAIL_FROM: str = ""


settings = Settings()
if settings.APP_ENV == "production":
    if len(set(settings.SECRET_KEY)) < 12 or settings.SECRET_KEY.lower().startswith(
        ("replace", "change", "example")
    ):
        raise RuntimeError("Generate a unique random SECRET_KEY for production.")
    if settings.GOOGLE_CLIENT_ID and not settings.GOOGLE_REDIRECT_URI.startswith(
        "https://"
    ):
        raise RuntimeError("Set an HTTPS Google callback for production.")
