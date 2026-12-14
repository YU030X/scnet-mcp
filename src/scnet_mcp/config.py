"""Configuration for the SCNet client, loaded from ``~/.scnet-mcp/.config`` or env vars."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

CONFIG_DIR_NAME = ".scnet-mcp"
CONFIG_FILE_NAME = ".config"

CONFIG_TEMPLATE = """# SCNet OpenAPI 2.0 credentials
# Fill in your AK/SK below. Environment variables (SCNET_*) override this file.
SCNET_USERNAME=
SCNET_ACCESS_KEY=
SCNET_SECRET_KEY=
# SCNET_NOTEBOOK_ID=
"""


def default_config_path() -> Path:
    """Return the default user config file path: ``~/.scnet-mcp/.config``."""
    return Path.home() / CONFIG_DIR_NAME / CONFIG_FILE_NAME


def ensure_config_file(path: Path | None = None) -> Path:
    """Create ``~/.scnet-mcp/.config`` with a template if it does not exist yet."""
    target = path if path is not None else default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_text(CONFIG_TEMPLATE, encoding="utf-8")
        if os.name != "nt":  # pragma: no cover - POSIX permission hardening
            with contextlib.suppress(OSError):
                target.chmod(0o600)
    return target


class SCNetSettings(BaseSettings):
    """SCNet OpenAPI 2.0 credentials and runtime knobs.

    Reads ``SCNET_*`` environment variables first, falling back to
    ``SCNET_CONFIG_FILE`` (or ``SCNET_ENV_FILE``) and then ``~/.scnet-mcp/.config``.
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
    def load(
        cls,
        config_file: str | Path | None = None,
        *,
        ensure_default: bool = True,
    ) -> SCNetSettings:
        """Build settings from env vars and ``~/.scnet-mcp/.config`` (auto-created if absent)."""
        if config_file is not None:
            target = Path(config_file)
        else:
            override = os.environ.get("SCNET_CONFIG_FILE") or os.environ.get("SCNET_ENV_FILE")
            if override:
                target = Path(override)
            else:
                target = default_config_path()
                if ensure_default:
                    ensure_config_file(target)
        return cls(_env_file=target)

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
