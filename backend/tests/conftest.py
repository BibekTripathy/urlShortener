import os
import re
from contextlib import asynccontextmanager

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.auth import COOKIE_NAME, CSRF_HEADER, CSRF_VALUE
from app.config import Settings
from app.email import Email
from app.main import create_app

PASSWORD = "correct horse battery"


def make_settings(tmp_path, name="test.db", **overrides) -> Settings:
    values = {
        "database_url": f"sqlite+aiosqlite:///{tmp_path}/{name}",
        "redis_url": None,
        "base_url": "http://sho.rt",
        "rate_limit_per_minute": 1000,
        "login_rate_limit_per_minute": 1000,
        "secret_key": "test-secret-key-that-is-long-enough-for-hs256",
        # Settings also reads the environment / .env: never let a developer's or CI's
        # variables switch on outbound integrations in tests. Tests opt in explicitly.
        "urlhaus_auth_key": None,
        "safe_browsing_api_key": None,
        "cron_secret": None,
        "vercel_api_token": None,
        "vercel_project_id": None,
        "vercel_team_id": None,
        # M8: no real mail, no admins, no /metrics unless a test asks for them.
        "resend_api_key": None,
        "email_from": "",
        "require_verified_email": None,
        "log_email_bodies": False,
        "admin_emails": "",
        "metrics_token": None,
        "log_level": "INFO",
        "threat_refresh_hours": 0,  # no background refresh loop unless a test asks
    }
    values.update(overrides)
    return Settings(**values)


# Names the app (or its tooling) reads from the process environment besides the Settings
# fields themselves: Vercel/Neon integrations export these into a developer's shell.
_EXTRA_ENV = ("POSTGRES_URL_NON_POOLING", "POSTGRES_URL", "SKIP_BUILD_MIGRATIONS",
              "MIGRATIONS_REQUIRED")


@pytest.fixture(autouse=True)
def _hermetic_settings_env(monkeypatch):
    """Settings() reads the process environment and `.env`; several tests build it directly,
    so a shell that exported VERCEL=1, DATABASE_URL_UNPOOLED or VERCEL_URL (e.g. after a
    local `vercel build`) made them fail, or the whole suite (no tables, direct clicks).
    Strip all of it so the suite behaves the same on every machine. Tests that want an
    env var set it themselves with monkeypatch afterwards."""
    for name in (*(f.upper() for f in Settings.model_fields), *_EXTRA_ENV,
                 *(k for k in os.environ if k.upper().startswith("VERCEL"))):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return make_settings(tmp_path)


def _no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected outbound HTTP in a test: {request.method} {request.url}")


def offline_http() -> httpx.AsyncClient:
    """The default outbound client in tests: any request fails the test loudly."""
    return httpx.AsyncClient(transport=httpx.MockTransport(_no_network))


class RecordingSender:
    """An email sender that keeps what it was asked to send. `delivers = True`, so injecting
    it turns email verification on without touching settings (see `strict_client`)."""

    delivers = True

    def __init__(self) -> None:
        self.sent: list[Email] = []

    async def send(self, msg: Email) -> None:
        self.sent.append(msg)

    def last(self, kind: str) -> Email:
        """The newest message of this kind."""
        for msg in reversed(self.sent):
            if msg.kind == kind:
                return msg
        raise AssertionError(f"no {kind!r} email sent; got {[m.kind for m in self.sent]}")

    def token(self, kind: str) -> str:
        """The `token=` value in the link of the newest message of this kind."""
        match = re.search(r"[?&]token=([A-Za-z0-9_-]+)", self.last(kind).text)
        assert match, f"no token link in the {kind!r} email"
        return match.group(1)


@asynccontextmanager
async def make_client(settings: Settings, redis=None, http=None, email=None):
    """`http`: an httpx.AsyncClient for the app's OUTBOUND calls (threat feeds, Safe
    Browsing, Vercel API), e.g. `httpx.AsyncClient(transport=httpx.MockTransport(handler))`.
    Default: `offline_http()`, so a test can never reach the real network by accident.
    `email`: an email sender (e.g. RecordingSender); default is the console sender."""
    app = create_app(settings, redis=redis, http=http or offline_http(), email_sender=email)
    async with app.router.lifespan_context(app), AsyncClient(
        # Host must be the primary host (BASE_URL): redirects resolve by Host header.
        transport=ASGITransport(app=app), base_url="http://sho.rt"
    ) as c:
        c.app = app
        yield c


def session_token(response) -> str | None:
    """The shrt_session value from Set-Cookie (parsed by hand: httpx's jar is unreliable
    for the test host, see CURRENT_PLAN lessons)."""
    for header in response.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        if name.strip() == COOKIE_NAME:
            return rest.split(";", 1)[0]
    return None


def auth_headers(token: str, csrf: bool = True) -> dict[str, str]:
    headers = {"Cookie": f"{COOKIE_NAME}={token}"}
    if csrf:
        headers[CSRF_HEADER] = CSRF_VALUE
    return headers


async def register(client, email: str = "user@example.com", password: str = PASSWORD) -> str:
    r = await client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    client.cookies.clear()  # only explicit Cookie headers authenticate in tests
    token = session_token(r)
    assert token
    return token


async def login_as(client, email: str = "user@example.com") -> None:
    """Register `email` and make every later request on `client` authenticated."""
    client.headers.update(auth_headers(await register(client, email)))


@pytest.fixture
async def client(settings):
    """Anonymous client."""
    async with make_client(settings) as c:
        yield c


@pytest.fixture
def mail() -> RecordingSender:
    return RecordingSender()


@pytest.fixture
async def strict_client(settings, mail):
    """Anonymous client with email verification REQUIRED (the recording sender delivers)."""
    async with make_client(settings, email=mail) as c:
        yield c


@pytest.fixture
async def auth_client(settings):
    """Client logged in as user@example.com, sending the CSRF header on every request."""
    async with make_client(settings) as c:
        await login_as(c)
        yield c


async def link_id(app, code: str, domain_id: int | None = None) -> int:
    """Id of the link `code` (on the primary domain unless `domain_id` is given)."""
    from sqlalchemy import select

    from app.models import Link

    async with app.state.db.sessionmaker() as s:
        return await s.scalar(select(Link.id).where(
            Link.code == code, Link.domain_id == (domain_id or app.state.primary_domain_id)
        ))


# ---- M8 A ----

async def register_verified(client, mail, email: str = "user@example.com") -> str:
    """Register `email`, confirm it through the emailed link, return the session token.
    Needs a client built with a RecordingSender (`strict_client` + `mail`)."""
    token = await register(client, email)
    r = await client.post("/api/v1/auth/verify-email", json={"token": mail.token("verify")})
    assert r.status_code == 200, r.text
    return token
