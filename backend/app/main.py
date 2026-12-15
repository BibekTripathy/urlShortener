import asyncio
import contextlib
import logging
import re
from contextlib import asynccontextmanager

import httpx
from fastapi import (
    FastAPI,
    HTTPException,
    Request,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

# Feature modules (M7, M8). main.py only calls their hooks; the logic lives in each module.
from . import (
    auth,
    observability,
    protect,
    redirect,
    routes_account,
    routes_admin,
    routes_auth,
    routes_keys,
    routes_reports,
    service,
    threats,
)
from . import email as mail
from .cache import Cache, MemoryCache, RedisCache
from .clicks import (
    ClickBuffer,
    MemoryClickBuffer,
    RedisClickBuffer,
    flush,
    flush_forever,
)
from .config import Settings, get_settings
from .context import AppContext
from .db import Database
from .domains import (
    DnsResolver,
    Resolver,
    host_of,
    request_host,
)
from .ratelimit import (
    Limiter,
    MemoryRateLimiter,
    RedisRateLimiter,
)
from .routes_links import router as links_router

log = logging.getLogger(__name__)

# Never served on a custom domain: those hosts only redirect.
SERVICE_PATH_RE = re.compile(r"^/(?:api|app|docs|redoc|openapi\.json)(?:/|$)")


def create_app(
    settings: Settings | None = None,
    redis=None,
    resolver: Resolver | None = None,
    http: httpx.AsyncClient | None = None,
    email_sender: mail.EmailSender | None = None,
) -> FastAPI:
    """`http`: the client for outbound calls (tests pass one with an httpx.MockTransport).
    `email_sender`: replaces the Resend / console sender (tests pass a recording one)."""
    settings = settings or get_settings()
    db = Database(
        settings.database_url,
        pgbouncer=settings.db_pgbouncer,
        null_pool=settings.db_pool == "null",
    )
    direct_clicks = settings.click_mode == "direct"
    if redis is None and settings.redis_url:
        from redis.asyncio import Redis

        redis = Redis.from_url(settings.redis_url)
    cache: Cache
    limiter: Limiter
    auth_limiter: Limiter
    email_limiter: Limiter
    report_limiter: Limiter
    unlock_limiter: Limiter
    clicks: ClickBuffer
    hour = 3600  # the email and report budgets are per hour, the others per minute
    if redis is not None:
        cache = RedisCache(redis, settings.cache_ttl_seconds)
        limiter = RedisRateLimiter(redis, settings.rate_limit_per_minute)
        auth_limiter = RedisRateLimiter(redis, settings.login_rate_limit_per_minute)
        email_limiter = RedisRateLimiter(redis, settings.email_rate_limit_per_hour, hour)
        report_limiter = RedisRateLimiter(redis, settings.report_rate_limit_per_hour, hour)
        unlock_limiter = RedisRateLimiter(redis, settings.unlock_link_rate_limit_per_minute)
        clicks = RedisClickBuffer(redis, settings.click_events_max)
    else:
        cache_ttl = settings.cache_ttl_seconds
        if settings.vercel or settings.workers > 1:
            # Several instances, no shared cache: an edit/delete only reaches the instance
            # that handled it, so keep each in-process entry short-lived.
            cache_ttl = settings.memory_cache_ttl_multi_seconds
            log.warning(
                "several instances may run without Redis: the in-process cache uses a short "
                "TTL (%ss) and rate limits are per instance (set REDIS_URL to share them)",
                cache_ttl,
            )
        cache = MemoryCache(settings.cache_max_items, cache_ttl)
        limiter = MemoryRateLimiter(settings.rate_limit_per_minute)
        auth_limiter = MemoryRateLimiter(settings.login_rate_limit_per_minute)
        email_limiter = MemoryRateLimiter(settings.email_rate_limit_per_hour, hour)
        report_limiter = MemoryRateLimiter(settings.report_rate_limit_per_hour, hour)
        unlock_limiter = MemoryRateLimiter(settings.unlock_link_rate_limit_per_minute)
        clicks = MemoryClickBuffer()
    # Wrapped at construction so "rate-limit rejections" are counted without touching any
    # call site (a no-op until the metrics land).
    limiter = observability.observe_limiter(limiter, "links")
    auth_limiter = observability.observe_limiter(auth_limiter, "auth")
    email_limiter = observability.observe_limiter(email_limiter, "email")
    report_limiter = observability.observe_limiter(report_limiter, "report")
    unlock_limiter = observability.observe_limiter(unlock_limiter, "unlock")
    own_host = host_of(settings.base_url)
    # Vercel's deployment / branch / production *.vercel.app hosts serve the primary
    # domain's links too. They are aliases, not custom domains.
    aliases = settings.primary_host_aliases(own_host)
    # No redirects followed: every outbound URL is a fixed API / feed endpoint, so a 3xx is
    # an error, not something to chase (and never a way to reach an internal address).
    http = http or httpx.AsyncClient(
        timeout=settings.http_timeout_seconds, follow_redirects=False
    )
    sender = email_sender or mail.make_sender(settings, http)
    ctx = AppContext(
        settings=settings, db=db, cache=cache, clicks=clicks, limiter=limiter,
        auth_limiter=auth_limiter, http=http, redis=redis, own_host=own_host,
        aliases=aliases, direct_clicks=direct_clicks, email=sender,
        # Auto: require verification only if mail can actually be delivered, otherwise a
        # deployment without a mail key would lock every new user out of creating links.
        verification_required=(
            settings.require_verified_email
            if settings.require_verified_email is not None
            else sender.delivers
        ),
        email_limiter=email_limiter, report_limiter=report_limiter,
        unlock_limiter=unlock_limiter,
    )

    primary_hosts = ctx.primary_hosts

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.auto_create_tables:
            await db.create_all()
        app.state.primary_domain_id = await service.ensure_primary_domain(
            db.sessionmaker, own_host
        )
        ctx.primary_domain_id = app.state.primary_domain_id
        if not ctx.verification_required:
            log.warning(
                "email verification is not enforced: no email sender is configured "
                "(set RESEND_API_KEY and EMAIL_FROM)"
            )
        flusher = None
        if not direct_clicks:  # direct mode writes each click itself: nothing to flush
            flusher = asyncio.create_task(
                flush_forever(clicks, db.sessionmaker, settings.click_flush_seconds)
            )
        # Hook (feature A): periodic threat-feed refresh + rescan (Docker); None on Vercel.
        threat_task = threats.start_background(ctx)
        yield
        for task in (threat_task, flusher):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        if flusher is not None:
            await flush(clicks, db.sessionmaker)  # don't lose buffered clicks on shutdown
        await http.aclose()
        await cache.close()
        await db.dispose()

    app = FastAPI(title="urlShortener API", version="0.2.3", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,  # session cookie; origins are always an explicit list
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", auth.CSRF_HEADER],
    )
    app.state.db, app.state.cache, app.state.clicks = db, cache, clicks
    app.state.ctx, app.state.http = ctx, http  # for routers outside main.py (context.py)
    app.state.resolver = resolver or DnsResolver(settings.dns_timeout_seconds)
    app.state.primary_domain_id = None  # set at startup

    @app.middleware("http")
    async def custom_host_guard(request: Request, call_next):
        # A custom domain only serves redirects: no API, SPA or docs there. Unknown hosts
        # (internal names, health checks, Caddy's `ask`) still reach the API.
        if SERVICE_PATH_RE.match(request.url.path):
            host = request_host(request.headers.get("host"))
            if host and host not in primary_hosts:
                async with db.sessionmaker() as s:
                    custom = await service.is_custom_host(s, host)
                if custom:
                    return JSONResponse({"detail": "Not Found"}, status_code=404)
        return await call_next(request)

    # Added last, so it wraps everything above and below: the request ID exists before any
    # other middleware or route runs. A no-op until agent E fills it in.
    observability.install(app, ctx)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    app.include_router(links_router)  # link and domain routes

    # --- redirects -------------------------------------------------------------------------

    @app.get("/", include_in_schema=False)
    async def root(request: Request) -> RedirectResponse:
        # A verified custom domain's bare host sends visitors to the main site.
        host = request_host(request.headers.get("host"))
        if host and host not in primary_hosts:
            async with db.sessionmaker() as s:
                if host in await service.verified_hosts(s):
                    return RedirectResponse(settings.base_url, status_code=302)
        raise HTTPException(404, "not found")

    # M8 feature routers: each owns its own module (no routes are added in this file).
    # They go before the catch-all `/{code}` routers below, and `/api/...` paths cannot
    # collide with a single-segment code anyway.
    app.include_router(routes_auth.router)  # A: register, login, logout, me
    app.include_router(routes_account.router)  # A: verification, reset, 2FA
    app.include_router(routes_keys.router)  # B: API keys
    app.include_router(routes_reports.router)  # D: public abuse reports
    app.include_router(routes_admin.router)  # D: moderation
    # Feature routers. The GET /{code} redirect goes LAST: it matches any single segment.
    app.include_router(threats.router)  # feature A: GET /api/v1/internal/threats/refresh
    app.include_router(protect.router)  # feature B: POST /{code} (password unlock)
    app.include_router(redirect.router)  # GET /{code}

    return app


app = create_app()
