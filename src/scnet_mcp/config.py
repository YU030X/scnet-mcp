"""Configuration for the SCNet client, loaded from environment variables or a .env file."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SCNetSettings(BaseSettings):
    """SCNet OpenAPI 2.0 credentials and runtime knobs.

    Reads ``SCNET_*`` environment variables and, unless disabled, a dotenv file
    (``SCNET_ENV_FILE`` or ``.env`` in the working directory).
    """

    model_config = SettingsConfigDict(env_prefix="SCNET_", extra="ignore")

    username: str = ""
    access_key: SecretStr = SecretStr("")
    secret_key: SecretStr = SecretStr("")
    notebook_id: str | None = None
    request_timeout: float = 20.0
    token_ttl: int = 600
    discovery_ttl: int = 600

    @field_validator("username", mode="before")
    @classmethod
    def _strip_username(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("notebook_id", mode="before")
    @classmethod
    def _empty_id_is_none(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @classmethod
    def load(cls, env_file: str | Path | None = None) -> SCNetSettings:
        """Build settings, honouring ``SCNET_ENV_FILE`` before falling back to ``.env``."""
        if env_file is None:
            env_file = os.environ.get("SCNET_ENV_FILE") or ".env"
        return cls(_env_file=env_file)

    @property
    def access_key_value(self) -> str:
        return self.access_key.get_secret_value().strip()

    @property
    def secret_key_value(self) -> str:
        return self.secret_key.get_secret_value().strip()

    def missing_fields(self) -> list[str]:
        """Return the credential environment variable names that are unset."""
        missing = []
        if not self.username:
            missing.append("SCNET_USERNAME")
        if not self.access_key_value:
            missing.append("SCNET_ACCESS_KEY")
        if not self.secret_key_value:
            missing.append("SCNET_SECRET_KEY")
        return missing
