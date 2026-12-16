import logging
import secrets
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger(__name__)

# M8 constants (not settings: nobody should tune these per deployment, and a test or reader
# can see every security timing in one place).
VERIFY_TOKEN_TTL_SECONDS = 24 * 3600  # email verification link
RESET_TOKEN_TTL_SECONDS = 30 * 60  # password reset link
MFA_PENDING_TTL_SECONDS = 300  # `shrt_mfa` cookie: time to type the second factor
MAX_ACTIVE_API_KEYS = 25  # per user
API_KEY_LAST_USED_THROTTLE_SECONDS = 60  # at most one `last_used_at` write per key per minute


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
    # Worker processes of this deployment (the WORKERS variable backend/Dockerfile and
    # docker-compose already use for `uvicorn --workers`). Only read to notice that several
    # processes may run without a shared Redis (see memory_cache_ttl_multi_seconds).
    workers: int = Field(1, ge=1)
    # TTL of the in-process redirect cache when several instances may run without Redis
    # (VERCEL, or WORKERS > 1): an edit or delete only updates the instance that handled it,
    # so the others must forget their copy quickly. Ignored with Redis (shared cache).
    memory_cache_ttl_multi_seconds: int = Field(5, gt=0)
    rate_limit_per_minute: int = 30
    # Global budget of password-unlock attempts per link per minute, on top of the per-client
    # one (LOGIN_RATE_LIMIT_PER_MINUTE): links created before the minimum became 8 may still have a 4
    # character password, so many client addresses together must not be able to brute-force one link.
    unlock_link_rate_limit_per_minute: int = Field(30, gt=0)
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
    # Cap of the Redis click-event list (analytics rows waiting to be flushed). Past it the
    # OLDEST events are dropped; links.clicks totals stay exact (they use separate counters).
    click_events_max: int = Field(100_000, gt=0)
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

    # --- M8: accounts, email, abuse reports, metrics --------------------------------------
    # Email goes out through Resend (https://resend.com) when BOTH the key and a From address
    # are set; otherwise a ConsoleSender logs a one-line note and nothing is delivered.
    resend_api_key: SecretStr | None = None
    email_from: str = ""  # e.g. "Shrt <no-reply@example.com>"
    # None = auto: verification is required only when the sender really delivers mail (a
    # deployment that can't send mail must not lock users out). True / False forces it.
    require_verified_email: bool | None = None
    # Dev only: the ConsoleSender then logs full message text, which contains working
    # verify / reset links. Off by default so a Docker deployment without a key never writes
    # usable tokens into its logs.
    log_email_bodies: bool = False
    email_rate_limit_per_hour: int = 5  # forgot-password and resend-verification
    report_rate_limit_per_hour: int = 10  # public abuse reports, per client network
    # Comma-separated. Read live on every admin check (`admins.is_admin`): removing an
    # address revokes admin rights at once. Set it the same in Preview and Production. A plain str
    # (not list[str]) because docker compose passes `${ADMIN_EMAILS:-}` as a bare string.
    admin_emails: str = ""
    # /metrics (Prometheus) is registered only when this is set and not on Vercel.
    metrics_token: SecretStr | None = None
    log_level: str = "INFO"
    totp_issuer: str = "urlShortener"  # the label an authenticator app shows

    @field_validator(
        "urlhaus_auth_key", "safe_browsing_api_key", "cron_secret", "vercel_api_token",
        "vercel_project_id", "vercel_team_id", "resend_api_key", "metrics_token",
        "require_verified_email", mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, v):
        # docker compose passes `${X:-}` as an empty string; treat that as "not configured"
        # so `is None` checks mean what they say.
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("log_email_bodies", mode="before")
    @classmethod
    def _blank_is_false(cls, v):
        # Same compose `${X:-}` case for a plain bool: blank means "off", not a parse error.
        return False if isinstance(v, str) and not v.strip() else v

    @model_validator(mode="after")
    def _check(self) -> "Settings":
        if "*" in self.cors_origins:
            raise ValueError("CORS_ORIGINS must list explicit origins ('*' not allowed)")
        # SECRET_KEY also derives the keys for TOTP secrets, the 2FA-pending cookie and the
        # report IP hash (crypto.py). Rotating it therefore signs everyone out, makes stored
        # TOTP secrets undecryptable (recovery codes still work: they are hashed on their own)
        # and restarts report de-duplication. See README "M8 rollout notes".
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
    def email_configured(self) -> bool:
        """A real mail sender is possible: both the Resend key and a From address are set."""
        return self.resend_api_key is not None and bool(self.email_from.strip())

    @property
    def admin_email_set(self) -> frozenset[str]:
        """ADMIN_EMAILS as a set of stripped, lower-cased addresses (empty entries dropped)."""
        return frozenset(e.strip().lower() for e in self.admin_emails.split(",") if e.strip())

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
