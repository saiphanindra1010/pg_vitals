from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

# --- Models ----------------------------------------------------------------


class DatabaseConfig(BaseModel):
    """Configuration for a single PostgreSQL target."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, description="Display name in the sidebar.")
    role: Literal["primary", "replica"] = "primary"

    # Connection can be specified via a full URI...
    uri: str | None = None

    # ...or via discrete components
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    user: str | None = None
    password: str | None = None
    dbname: str | None = None
    sslmode: Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"] | None = (
        None
    )

    @model_validator(mode="after")
    def _require_uri_or_parts(self) -> Self:
        """Ensure we have enough information to connect."""
        if self.uri:
            return self
        if not self.host or not self.dbname:
            raise ValueError(
                f"Database '{self.name}' is missing connection details. "
                "Provide either 'uri' or both 'host' and 'dbname'."
            )
        return self

    def to_conninfo(self) -> str:
        """Render a libpq connection string suitable for psycopg."""
        if self.uri:
            return self.uri

        parts = self._build_connection_parts(mask_password=False)
        parts.append("application_name=pgperf")
        return " ".join(parts)

    @property
    def safe_uri(self) -> str:
        """Return the connection URI with the password masked for safe logging."""
        if self.uri:
            # Mask password in postgresql://user:pass@host:port/db
            return re.sub(r"(://[^:]+:)([^@]+)(@)", r"\1***\3", self.uri)

        return " ".join(self._build_connection_parts(mask_password=True))

    def _build_connection_parts(self, mask_password: bool) -> list[str]:
        """Helper to build libpq key=value pairs from discrete fields."""
        parts: list[str] = []
        if self.host:
            parts.append(f"host={self.host}")
        if self.port:
            parts.append(f"port={self.port}")
        if self.user:
            parts.append(f"user={self.user}")
        if self.password:
            if mask_password:
                parts.append("password=***")
            else:
                escaped = self.password.replace("\\", "\\\\").replace("'", "\\'")
                parts.append(f"password='{escaped}'")
        if self.dbname:
            parts.append(f"dbname={self.dbname}")
        if self.sslmode:
            parts.append(f"sslmode={self.sslmode}")
        return parts


class AIConfig(BaseModel):
    """Reserved for future AI support."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["none", "openai", "anthropic", "ollama"] = "none"
    api_key_env: str | None = None
    model: str | None = None


class AppConfig(BaseModel):
    """Top-level application configuration."""

    model_config = ConfigDict(extra="forbid")

    refresh_interval: float = Field(default=2.0, gt=0.1, le=60.0)
    statement_timeout_ms: int = Field(default=3000, ge=100, le=60_000)
    graceful_missing_extensions: bool = True
    databases: list[DatabaseConfig] = Field(..., min_length=1)
    ai: AIConfig = Field(default_factory=AIConfig)

    @model_validator(mode="after")
    def _unique_names(self) -> Self:
        """Ensure all configured databases have unique names."""
        seen: set[str] = set()
        for db in self.databases:
            if db.name in seen:
                raise ValueError(f"Duplicate database name found: {db.name!r}")
            seen.add(db.name)
        return self


# --- Loading & Discovery ---------------------------------------------------


class ConfigError(Exception):
    """Raised when the config cannot be located or parsed."""


def _get_candidate_paths() -> list[Path]:
    """Return a list of paths to check for the configuration file, in order of precedence."""
    paths: list[Path] = []

    # 1. Environment variable
    if env_path := os.environ.get("PGPERF_CONFIG"):
        paths.append(Path(env_path).expanduser())

    # 2. Current working directory
    paths.append(Path.cwd() / "pgperf.toml")

    # 3. XDG Config Home or ~/.config
    xdg_home = os.environ.get("XDG_CONFIG_HOME")
    base_dir = Path(xdg_home).expanduser() if xdg_home else Path.home() / ".config"
    paths.append(base_dir / "pgperf" / "config.toml")

    return paths


def discover_config_path(explicit_path: str | os.PathLike[str] | None = None) -> Path:
    """Locate the config file according to the resolution order."""
    if explicit_path is not None:
        path = Path(explicit_path).expanduser()
        if not path.exists():
            raise ConfigError(f"Config file not found at explicitly provided path: {path}")
        return path

    for candidate in _get_candidate_paths():
        if candidate.exists():
            return candidate

    checked_locations = "\n  ".join(str(p) for p in _get_candidate_paths())
    raise ConfigError(
        f"No config file found. Looked in:\n  {checked_locations}\n\n"
        "Run `pgperf init` to create one, or pass --config <path>."
    )


def load_config(path: str | os.PathLike[str] | None = None) -> AppConfig:
    """Load and validate a config file from the given path or auto-discovered location."""
    resolved_path = discover_config_path(path)

    try:
        raw_data = tomllib.loads(resolved_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"[{resolved_path}] Invalid TOML syntax: {e}") from e

    try:
        return AppConfig.model_validate(raw_data)
    except Exception as e:
        # Pydantic's default message is already pretty good; just prefix with the path.
        raise ConfigError(f"[{resolved_path}] Configuration validation failed:\n{e}") from e
