from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "NetScope"
    database_url: str = "sqlite:///./data/netscope.db"
    secret_key: str = "change-me-in-production"
    access_token: str = "netscope-local-token"
    collection_interval_seconds: int = 30
    internet_checks_enabled: bool = True
    openwrt_ca_file: str | None = None
    router_web_ca_file: str | None = None
    dashboard_refresh_seconds: int = 5
    history_retention_days: int = 30
    allow_private_networks: bool = True
    log_level: str = "INFO"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if settings.database_url.startswith("sqlite"):
        Path("data").mkdir(exist_ok=True)
    return settings
