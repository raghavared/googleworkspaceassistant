from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Postgres
    DATABASE_URL: str = "postgresql+asyncpg://rxassistant:rxassistant_secret@localhost:5432/rxassistant"
    DATABASE_URL_SYNC: str = "postgresql://rxassistant:rxassistant_secret@localhost:5432/rxassistant"

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # OpenAI (primary)
    OPENAI_API_KEY: str = ""
    OPENAI_CHAT_MODEL: str = "gpt-4o-mini"
    OPENAI_EMBEDDING_MODEL: str = "text-embedding-3-small"
    OPENAI_EMBEDDING_DIMS: int = 1536

    # Google Gemini (fallback)
    GOOGLE_GEMINI_API_KEY: str = ""
    GEMINI_CHAT_MODEL: str = "gemini-2.0-flash"
    GEMINI_EMBEDDING_MODEL: str = "text-embedding-004"

    # Google OAuth2
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = "http://localhost:8000/api/v1/auth/google/callback"

    GOOGLE_SCOPES: list[str] = [
        "openid",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/calendar",
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/drive.readonly",
        "https://www.googleapis.com/auth/drive.file",
    ]

    # App
    SECRET_KEY: str = "change-me-to-a-random-string"
    APP_ENV: str = "development"
    LOG_LEVEL: str = "INFO"

    # Rate limiting
    RATE_LIMIT_PER_HOUR: int = 100

    # Celery (use different Redis DBs to isolate)
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"

    @property
    def celery_broker(self) -> str:
        base = self.REDIS_URL.rsplit("/", 1)[0] if "/" in self.REDIS_URL else self.REDIS_URL
        return f"{base}/1"

    @property
    def celery_backend(self) -> str:
        base = self.REDIS_URL.rsplit("/", 1)[0] if "/" in self.REDIS_URL else self.REDIS_URL
        return f"{base}/2"

    # Sync
    SYNC_INTERVAL_MINUTES: int = 15


settings = Settings()
