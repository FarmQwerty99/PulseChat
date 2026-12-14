from __future__ import annotations

import secrets
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = Field(default="PulseChat Enterprise", validation_alias="APP_NAME")
    app_version: str = Field(default="2.0.0", validation_alias="APP_VERSION")
    env: Literal["local", "staging", "production"] = Field(default="local", validation_alias="ENV")
    secret_key: SecretStr = Field(
        default_factory=lambda: SecretStr(secrets.token_urlsafe(48)),
        validation_alias="SECRET_KEY",
    )
    supabase_url: str | None = Field(default=None, validation_alias="SUPABASE_URL")
    supabase_key: SecretStr | None = Field(default=None, validation_alias="SUPABASE_KEY")
    database_url: SecretStr | None = Field(default=None, validation_alias="DATABASE_URL")
    redis_url: SecretStr | None = Field(default=None, validation_alias="REDIS_URL")
    gemini_api_key: SecretStr | None = Field(default=None, validation_alias="GEMINI_API_KEY")
    smtp_host: str | None = Field(default=None, validation_alias="SMTP_HOST")
    smtp_port: int = Field(default=587, validation_alias="SMTP_PORT", ge=1, le=65535)
    smtp_user: str | None = Field(default=None, validation_alias="SMTP_USER")
    smtp_password: SecretStr | None = Field(default=None, validation_alias="SMTP_PASSWORD")

    @model_validator(mode="before")
    @classmethod
    def generate_local_secret(cls, values: object) -> object:
        if not isinstance(values, dict):
            return values
        data = values.copy()
        secret_key = data.get("SECRET_KEY", data.get("secret_key"))
        if isinstance(secret_key, SecretStr):
            secret_key = secret_key.get_secret_value()
        if secret_key is None or not str(secret_key).strip():
            env = str(data.get("ENV", data.get("env", "local"))).lower()
            if env == "production":
                raise ValueError("SECRET_KEY must be configured in production")
            data["SECRET_KEY" if "SECRET_KEY" in data else "secret_key"] = secrets.token_urlsafe(48)
        return data

    @model_validator(mode="after")
    def require_production_secret(self) -> Settings:
        if self.env == "production" and not self.secret_key.get_secret_value().strip():
            raise ValueError("SECRET_KEY must be configured in production")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
