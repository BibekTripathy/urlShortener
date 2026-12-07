import logging
import secrets
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # postgres://, postgresql:// and postgresql+asyncpg:// URLs are accepted; libpq query
    # params (sslmode, channel_binding, ...) are translated for asyncpg (see db.py).
    database_url: str = "sqlite+aiosqlite:///./dev.db"
    # Direct (non-PgBouncer) URL for migrations, e.g. Neon's DATABASE_URL_UNPOOLED.
    database_url_unpooled: str | None = None
    # Behind PgBouncer (transaction pooling): disable asyncpg's prepared statement caches.
    # None = auto: on for a Neon "-pooler" host or a `?pgbouncer=true` URL.
    db_pgbouncer: bool | None = None
    # "queue" = SQLAlchemy's connection pool; "null" = NullPool (no connections kept between
    # requests). None = "null" on Vercel (serverless), "queue" elsewhere.
    db_pool: Literal["queue", "null"] | None = None
    redis_url: str | None = None
    base_url: str = "http://localhost:8000"
    cors_origins: list[str] = ["http://localhost:5173"]
    code_length: int = 7
    max_url_length: int = 2048
    cache_ttl_seconds: int = 3600
    cache_max_items: int = 10_000
    rate_limit_per_minute: int = 30
    # create_all at startup (tests/dev). None = on, except on Vercel.
    auto_create_tables: bool | None = None
    # `python -m app.init_db` (the Docker entrypoint) runs Alembic when this is on.
    # None = on, except on Vercel, where migrations run at build time instead
    # (app.vercel_build).
    run_migrations_on_startup: bool | None = None
    # "buffered": redirects buffer clicks (memory/Redis) and a background task flushes them.
    # "direct": each redirect writes its click after the response is sent (no long-lived
    # flusher needed: serverless). None = "direct" on Vercel, "buffered" elsewhere.
    click_mode: Literal["buffered", "direct"] | None = None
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
    # Outbound HTTP (threat feeds, Safe Browsing, Vercel API): one shared client.
    http_timeout_seconds: float = 10.0

    # --- M7 A: malicious-URL scanning (see threats.py) ------------------------------------
    # Secrets are SecretStr: they print as '**********' in a repr / log line, and code has
    # to ask for the value explicitly (`.get_secret_value()`) where it is really needed.
    # URLhaus (abuse.ch). Since mid-2025 every abuse.ch download needs a free Auth-Key, and
    # file exports take it in the URL path: `{auth_key}` in URLHAUS_FEED_URL is replaced by
    # it. Without a key the URLhaus source is skipped (logged), never a startup error.
    urlhaus_auth_key: SecretStr | None = None
    urlhaus_feed_url: str = (
        "https://urlhaus-api.abuse.ch/v2/files/exports/{auth_key}/urls_recent.txt"
    )
    # Google Safe Browsing v4 Lookup API; checks are skipped while unset.
    safe_browsing_api_key: SecretStr | None = None
    # Docker: background feed refresh + rescan interval (one worker runs it, Redis lock).
    # 0 disables the loop. On Vercel the daily cron calls the refresh endpoint instead.
    threat_refresh_hours: float = 6.0
    # Bearer secret for GET /api/v1/internal/threats/refresh (Vercel Cron sends it);
    # the endpoint answers 404 while unset.
    cron_secret: SecretStr | None = None

    # --- M7 D: attach verified custom domains to the Vercel project (vercel_domains.py) --
    # Active only when both the token and the project id are set. Never logged.
    vercel_api_token: SecretStr | None = None
    # Vercel sets VERCEL_PROJECT_ID itself (a system env var, build + runtime), so on
    # Vercel only the token (and the team id for team projects) has to be added.
    vercel_project_id: str | None = None
    vercel_team_id: str | None = None  # team-owned projects: sent as ?teamId=
    # Set by Vercel at build and run time (https://vercel.com/docs/environment-variables).
    vercel: bool = False
    vercel_url: str | None = None  # this deployment's *.vercel.app host
    vercel_branch_url: str | None = None  # the git branch's *.vercel.app host (previews)
    vercel_project_production_url: str | None = None  # production host (*.vercel.app or own)

    @field_validator(
        "urlhaus_auth_key", "safe_browsing_api_key", "cron_secret", "vercel_api_token",
        "vercel_project_id", "vercel_team_id", mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, v):
        # docker compose passes `${X:-}` as an empty string; treat that as "not configured"
        # so `is None` checks mean what they say.
        return None if isinstance(v, str) and not v.strip() else v

    @model_validator(mode="after")
    def _check(self) -> "Settings":
        if "*" in self.cors_origins:
            raise ValueError("CORS_ORIGINS must list explicit origins ('*' not allowed)")
        if not self.secret_key:
            # Dev convenience only: sessions won't survive a restart and aren't shared
            # between workers. docker-compose refuses to start without SECRET_KEY.
            self.secret_key = secrets.token_urlsafe(32)
            log.warning("SECRET_KEY is not set; using a random key (dev only)")
        serverless = self.vercel
        if self.auto_create_tables is None:
            self.auto_create_tables = not serverless
        if self.run_migrations_on_startup is None:
            self.run_migrations_on_startup = not serverless
        if self.click_mode is None:
            self.click_mode = "direct" if serverless else "buffered"
        if self.db_pool is None:
            self.db_pool = "null" if serverless else "queue"
        if serverless and "base_url" not in self.model_fields_set and (
            self.vercel_project_production_url
        ):
            # Never VERCEL_URL here: a changed BASE_URL host renames the primary domain.
            self.base_url = f"https://{self.vercel_project_production_url}"
        return self

    @property
    def migration_url(self) -> str:
        """DDL goes over a direct connection when one is configured (not via PgBouncer)."""
        return self.database_url_unpooled or self.database_url

    def primary_host_aliases(self, primary_host: str) -> set[str]:
        """Vercel's own hostnames for this deployment: they serve the primary domain's
        redirects too (previews, *.vercel.app). Not custom domains."""
        if not self.vercel:
            return set()
        from .domains import request_host

        raw = (self.vercel_url, self.vercel_branch_url, self.vercel_project_production_url)
        # Vercel gives bare hosts; tolerate a scheme or path anyway.
        hosts = {request_host(h.split("://")[-1].split("/")[0]) for h in raw if h}
        return hosts - {"", primary_host}


@lru_cache
def get_settings() -> Settings:
    return Settings()
