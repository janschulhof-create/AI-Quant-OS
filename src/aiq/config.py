"""Environment-based configuration. Fails closed: live trading is never enabled implicitly."""
from __future__ import annotations

from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Environment(StrEnum):
    DEVELOPMENT = "development"
    RESEARCH = "research"
    BACKTEST = "backtest"
    PAPER = "paper"
    LIVE = "live"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AIQ_", env_file=".env", extra="ignore")

    environment: Environment = Environment.RESEARCH
    database_url: str = "sqlite:///data/aiq.sqlite3"
    data_dir: Path = Field(default=REPO_ROOT / "data")
    config_dir: Path = Field(default=REPO_ROOT / "config")
    reports_dir: Path = Field(default=REPO_ROOT / "reports")
    # Live trading requires BOTH this flag and an owner authorization record in the registry.
    live_trading_enabled: bool = False

    @model_validator(mode="after")
    def _fail_closed(self) -> Settings:
        if self.environment is Environment.LIVE and not self.live_trading_enabled:
            raise ValueError("environment=live requires AIQ_LIVE_TRADING_ENABLED=true (owner authorization)")
        if self.environment is not Environment.LIVE and self.live_trading_enabled:
            raise ValueError("AIQ_LIVE_TRADING_ENABLED may only be set in the live environment")
        return self


def load_yaml(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a mapping")
    return data
