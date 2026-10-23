import tomllib
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from trading_system.kernel.primitives import DeploymentEnvironment


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TS_", extra="forbid", frozen=True, hide_input_in_errors=True
    )
    environment: DeploymentEnvironment = DeploymentEnvironment.DEV
    db_host: str = "127.0.0.1"
    db_port: int = Field(default=55432, ge=1, le=65535)
    storage_root: Path = Path.home() / ".trading-system"

    @field_validator("db_host")
    @classmethod
    def loopback_only(cls, value: str) -> str:
        if value not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("T01 database must be local")
        return value

    @field_validator("storage_root")
    @classmethod
    def external_storage(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("Storage root must be absolute")
        resolved = value.resolve()
        # Source checkout and its descendants must never hold runtime data.
        checkout = Path(__file__).resolve().parents[3]
        if resolved == checkout or checkout in resolved.parents:
            raise ValueError("Storage root must be outside the source checkout")
        return resolved

    @property
    def database(self) -> str:
        return f"ai_investment_{self.environment.value.lower()}"

    @property
    def db_user(self) -> str:
        return f"ts_{self.environment.value.lower()}"

    @property
    def storage_path(self) -> Path:
        path = self.storage_root / self.environment.value.lower()
        if path.is_symlink() or path.is_junction():
            raise ValueError("Storage environment namespace cannot be a link")
        return path

    def require_bootstrap_environment(self) -> None:
        if self.environment == DeploymentEnvironment.PROD:
            raise ValueError("T01 commands refuse PROD")


def load_settings(profile: Path | None = None, **overrides: Any) -> Settings:
    """Code defaults < profile < environment injection < explicit overrides.

    Identity (DB name/user/storage suffix) is derived, never an override field.
    Passwords deliberately do not belong to Settings or TOML profiles.
    """
    values: dict[str, Any] = {}
    if profile is not None:
        with profile.open("rb") as stream:
            values = tomllib.load(stream)
        # Validate profile independently so unknown or secret fields cannot be hidden.
        Settings.model_validate(values)
    injected = Settings().model_dump(exclude_unset=True)
    values.update(injected)
    values.update(overrides)
    return Settings.model_validate(values)
