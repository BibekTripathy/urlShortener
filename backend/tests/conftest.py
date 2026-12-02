from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient

from app.auth import COOKIE_NAME, CSRF_HEADER, CSRF_VALUE
from app.config import Settings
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
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return make_settings(tmp_path)


@asynccontextmanager
async def make_client(settings: Settings, redis=None):
    app = create_app(settings, redis=redis)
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
