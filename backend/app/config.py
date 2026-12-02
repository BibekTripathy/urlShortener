import logging
import secrets
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite+aiosqlite:///./dev.db"
    redis_url: str | None = None
    base_url: str = "http://localhost:8000"
    cors_origins: list[str] = ["http://localhost:5173"]
    code_length: int = 7
    max_url_length: int = 2048
    cache_ttl_seconds: int = 3600
    cache_max_items: int = 10_000
    rate_limit_per_minute: int = 30
    auto_create_tables: bool = True
    click_flush_seconds: float = 2.0
    # Accounts / sessions
    secret_key: str = ""
    session_days: int = 7
    cookie_secure: bool = True
    login_rate_limit_per_minute: int = 10
    # Custom domains: the host a custom domain's CNAME must point to (default: BASE_URL's
    # host). An A/AAAA record sharing an address with it is accepted too.
    custom_domain_target: str | None = None
    dns_timeout_seconds: float = 5.0

    @model_validator(mode="after")
    def _check(self) -> "Settings":
        if "*" in self.cors_origins:
            raise ValueError("CORS_ORIGINS must list explicit origins ('*' not allowed)")
        if not self.secret_key:
            # Dev convenience only: sessions won't survive a restart and aren't shared
            # between workers. docker-compose refuses to start without SECRET_KEY.
            self.secret_key = secrets.token_urlsafe(32)
            log.warning("SECRET_KEY is not set; using a random key (dev only)")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
