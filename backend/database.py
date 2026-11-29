"""Configuration, engine, declarative Base and per-request sessions.

No HTTP status handling and no route code lives here.
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

ENV_FILE = Path(__file__).resolve().parent / ".env"

_PLACEHOLDER_MARKERS = (
    "change-me",
    "changeme",
    "placeholder",
    "replace-me",
    "your-secret",
)


def _looks_like_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


class Settings(BaseSettings):
    """Process-wide validated settings. Startup fails on missing/weak values."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "PocketWise API"
    app_env: Literal["development", "test", "production"] = "development"
    debug: bool = False
    log_level: str = "INFO"

    postgres_db: str | None = None
    postgres_user: str | None = None
    postgres_password: str | None = Field(default=None, repr=False)

    database_url: str = Field(repr=False)
    test_database_url: str | None = Field(default=None, repr=False)

    jwt_secret_key: str = Field(repr=False)
    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_expire_minutes: int = Field(default=15, gt=0, le=1440)
    refresh_token_expire_days: int = Field(default=7, gt=0, le=90)

    cors_origins: list[str] = Field(default_factory=list)

    rate_limit_attempts: int = Field(default=10, gt=0, le=10000)
    rate_limit_window_seconds: int = Field(default=60, gt=0, le=86400)

    @field_validator("log_level")
    @classmethod
    def _log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}:
            raise ValueError("LOG_LEVEL is not a valid logging level")
        return level

    @field_validator("database_url", "test_database_url")
    @classmethod
    def _database_url(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not value.startswith("postgresql+psycopg://"):
            raise ValueError("database URL must use the postgresql+psycopg driver")
        if _looks_like_placeholder(value):
            raise ValueError("database URL still contains a placeholder value")
        return value

    @field_validator("jwt_secret_key")
    @classmethod
    def _jwt_secret(cls, value: str) -> str:
        if len(value.encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 bytes")
        if _looks_like_placeholder(value):
            raise ValueError("JWT_SECRET_KEY still contains a placeholder value")
        return value

    @field_validator("cors_origins")
    @classmethod
    def _cors(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for origin in value:
            origin = origin.strip().rstrip("/")
            if origin == "*" or not origin.startswith(("http://", "https://")):
                raise ValueError("CORS_ORIGINS must be explicit http(s) origins")
            cleaned.append(origin)
        return cleaned

    @model_validator(mode="after")
    def _production_rules(self) -> "Settings":
        if self.app_env == "production":
            if self.debug:
                raise ValueError("DEBUG must be false in production")
            if not self.cors_origins:
                raise ValueError("CORS_ORIGINS must be set in production")
        return self


settings = Settings()  # type: ignore[call-arg]


class Base(DeclarativeBase):
    """Single declarative base: the only metadata tree."""


engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
    echo=False,
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Iterator[Session]:
    """Yield one Session per request and always close it.

    Routes own commit; closing rolls back any unfinished transaction.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()