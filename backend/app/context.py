"""Shared application state for routers that live outside main.py.

main.py builds everything inside `create_app` as closures, which is simple but means a
route in another module can't reach the cache, limiters or settings. Rather than pass a
dozen arguments around, `create_app` puts them in one `AppContext` on `app.state.ctx`, and
routers take it as a dependency:

    @router.get("/thing")
    async def thing(ctx: Ctx) -> ...: ...

One object per app (not module globals) keeps tests isolated: every test app has its own
cache, buffer and HTTP client.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from fastapi import BackgroundTasks, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .cache import Cache
from .clicks import ClickBuffer, ClickEvent, write_click
from .config import Settings
from .db import Database
from .email import EmailSender
from .ratelimit import Limiter


@dataclass
class AppContext:
    settings: Settings
    db: Database
    cache: Cache
    clicks: ClickBuffer
    limiter: Limiter  # per-user budget for link creation
    auth_limiter: Limiter  # login/register; also link-password unlock attempts
    http: httpx.AsyncClient  # outbound calls (threat feeds, Safe Browsing, Vercel API)
    redis: Any | None  # raw client for cross-worker locks; None without Redis
    own_host: str  # the primary host (from BASE_URL)
    aliases: set[str]  # Vercel's *.vercel.app hosts serving the primary domain's links
    direct_clicks: bool  # CLICK_MODE=direct: write each click after the response
    email: EmailSender  # verification / reset / notice mail (Resend, or a console logger)
    # Whether unverified users are blocked from creating links, domains and keys. Auto: true
    # only when `email.delivers` (see create_app); REQUIRE_VERIFIED_EMAIL forces it.
    verification_required: bool
    email_limiter: Limiter  # hourly budget for forgot-password / resend-verification
    report_limiter: Limiter  # hourly budget for public abuse reports, per client network
    unlock_limiter: Limiter  # per-link budget of unlock attempts, across all clients
    primary_domain_id: int | None = None  # set at startup (lifespan)
    primary_hosts: set[str] = field(init=False)
    scheme: str = field(init=False)  # of BASE_URL: the scheme of custom-domain short URLs
    cname_target: str = field(init=False)  # what a custom domain's CNAME must point at

    def __post_init__(self) -> None:
        self.primary_hosts = {self.own_host} | self.aliases
        self.scheme = urlsplit(self.settings.base_url).scheme or "https"
        self.cname_target = (
            (self.settings.custom_domain_target or self.own_host).rstrip(".").lower()
        )

    def client_ip(self, request: Request) -> str:
        if self.settings.vercel:
            # Vercel's edge sets X-Real-IP (overwriting any client value); the function
            # itself only sees the proxy as its peer.
            real = request.headers.get("x-real-ip", "").strip()
            if real:
                return real
        # Docker: uvicorn runs with --proxy-headers and trusts the X-Forwarded-For chain,
        # whose first entry nginx sets to the TCP peer ($remote_addr, see nginx.conf).
        return request.client.host if request.client else "unknown"

    async def record_click(self, event: ClickEvent, background: BackgroundTasks) -> None:
        """Count one redirect, the same way on every path that redirects."""
        if self.direct_clicks:
            # Runs after the response is sent: row + counter in one transaction.
            background.add_task(write_click, event, self.db.sessionmaker)
        else:
            # Only buffered here; the flusher task writes the row + counter in one transaction.
            await self.clicks.record(event)


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


Ctx = Annotated[AppContext, Depends(get_ctx)]


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One database session per request. FastAPI caches a dependency within a request, so
    every `Session` parameter (route and sub-dependencies alike) shares the same one."""
    async with request.app.state.db.sessionmaker() as s:
        yield s


Session = Annotated[AsyncSession, Depends(get_session)]
