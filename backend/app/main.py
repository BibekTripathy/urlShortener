import asyncio
import contextlib
from contextlib import asynccontextmanager
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from . import auth, service
from .cache import Cache, MemoryCache, RedisCache
from .clicks import ClickBuffer, MemoryClickBuffer, RedisClickBuffer, flush, flush_forever
from .config import Settings, get_settings
from .db import Database
from .models import Link, User
from .ratelimit import Limiter, MemoryRateLimiter, RedisRateLimiter
from .schemas import ALIAS_RE, LinkCreate, LinkList, LinkOut, LoginIn, RegisterIn, UserOut


def create_app(settings: Settings | None = None, redis=None) -> FastAPI:
    settings = settings or get_settings()
    db = Database(settings.database_url)
    if redis is None and settings.redis_url:
        from redis.asyncio import Redis

        redis = Redis.from_url(settings.redis_url)
    cache: Cache
    limiter: Limiter
    auth_limiter: Limiter
    clicks: ClickBuffer
    if redis is not None:
        cache = RedisCache(redis, settings.cache_ttl_seconds)
        limiter = RedisRateLimiter(redis, settings.rate_limit_per_minute)
        auth_limiter = RedisRateLimiter(redis, settings.login_rate_limit_per_minute)
        clicks = RedisClickBuffer(redis)
    else:
        cache = MemoryCache(settings.cache_max_items, settings.cache_ttl_seconds)
        limiter = MemoryRateLimiter(settings.rate_limit_per_minute)
        auth_limiter = MemoryRateLimiter(settings.login_rate_limit_per_minute)
        clicks = MemoryClickBuffer()
    own_host = urlsplit(settings.base_url).hostname or ""

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.auto_create_tables:
            await db.create_all()
        flusher = asyncio.create_task(
            flush_forever(clicks, db.sessionmaker, settings.click_flush_seconds)
        )
        yield
        flusher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await flusher
        await flush(clicks, db.sessionmaker)  # don't lose buffered clicks on shutdown
        await cache.close()
        await db.dispose()

    app = FastAPI(title="urlShortener API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,  # session cookie; origins are always an explicit list
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", auth.CSRF_HEADER],
    )
    app.state.db, app.state.cache, app.state.clicks = db, cache, clicks
    Session = Annotated[AsyncSession, Depends(db.session)]

    def to_out(link: Link, pending: int = 0) -> LinkOut:
        return LinkOut(
            code=link.code,
            short_url=f"{settings.base_url.rstrip('/')}/{link.code}",
            url=link.url,
            clicks=link.clicks + pending,
            created_at=link.created_at,
            expires_at=link.expires_at,
        )

    def guard(fn):
        async def run(*a, **kw):
            try:
                return await fn(*a, **kw)
            except service.LinkError as e:
                raise HTTPException(e.status, e.detail) from None
        return run

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    async def current_user(request: Request, s: Session) -> User:
        token = request.cookies.get(auth.COOKIE_NAME)
        if not token:
            raise HTTPException(401, "not authenticated")
        # CSRF: a cross-site form can't set custom headers, so require one on mutations.
        if request.method in auth.MUTATING and (
            request.headers.get(auth.CSRF_HEADER) != auth.CSRF_VALUE
        ):
            raise HTTPException(403, f"missing {auth.CSRF_HEADER} header")
        user_id = auth.decode_token(token, settings.secret_key)
        user = await s.get(User, user_id) if user_id is not None else None
        if user is None:
            raise HTTPException(401, "not authenticated")
        return user

    CurrentUser = Annotated[User, Depends(current_user)]

    def set_session(response: Response, user: User) -> None:
        response.set_cookie(
            auth.COOKIE_NAME,
            auth.create_token(user.id, settings.secret_key, settings.session_days),
            max_age=settings.session_days * 86400,
            path="/",
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
        )

    async def check_auth_rate(endpoint: str, request: Request, email: str) -> None:
        # Both buckets are always charged, so neither can be probed independently.
        by_ip = await auth_limiter.allow(f"{endpoint}:ip:{client_ip(request)}")
        by_email = await auth_limiter.allow(f"{endpoint}:email:{email}")
        if not (by_ip and by_email):
            raise HTTPException(429, "too many attempts, try again later")

    def user_out(user: User) -> UserOut:
        return UserOut(id=user.id, email=user.email, created_at=user.created_at)

    @app.post("/api/v1/auth/register", status_code=201, response_model=UserOut)
    async def register(body: RegisterIn, request: Request, response: Response, s: Session):
        await check_auth_rate("register", request, body.email)
        if await service.get_user_by_email(s, body.email) is not None:
            raise HTTPException(409, "email already registered")
        hashed = await auth.hash_password(body.password)
        user = await guard(service.create_user)(s, body.email, hashed)
        set_session(response, user)
        return user_out(user)

    @app.post("/api/v1/auth/login", response_model=UserOut)
    async def login(body: LoginIn, request: Request, response: Response, s: Session):
        await check_auth_rate("login", request, body.email)
        user = await service.get_user_by_email(s, body.email)
        if user is None:
            await auth.verify_dummy(body.password)  # same cost as a real check
            ok = False
        else:
            ok = await auth.verify_password(user.password_hash, body.password)
        if not ok:
            raise HTTPException(401, "invalid email or password")
        set_session(response, user)
        return user_out(user)

    @app.post("/api/v1/auth/logout", status_code=204)
    async def logout(request: Request) -> Response:
        if request.cookies.get(auth.COOKIE_NAME) and (
            request.headers.get(auth.CSRF_HEADER) != auth.CSRF_VALUE
        ):
            raise HTTPException(403, f"missing {auth.CSRF_HEADER} header")
        response = Response(status_code=204)
        response.delete_cookie(
            auth.COOKIE_NAME, path="/", httponly=True, samesite="lax",
            secure=settings.cookie_secure,
        )
        return response

    @app.get("/api/v1/auth/me", response_model=UserOut)
    async def me(user: CurrentUser) -> UserOut:
        return user_out(user)

    @app.post("/api/v1/links", status_code=201, response_model=LinkOut)
    async def create(body: LinkCreate, user: CurrentUser, s: Session) -> LinkOut:
        if not await limiter.allow(f"user:{user.id}"):
            raise HTTPException(429, "rate limit exceeded")

        async def work() -> LinkOut:
            service.validate_url(body.url, settings.max_url_length, own_host)
            link = await service.create_link(
                s, body.url, body.alias, body.expires_in_days, settings.code_length, user.id
            )
            await cache.set(link.code, (link.url, link.expires_at))
            return to_out(link)

        return await guard(work)()

    @app.get("/api/v1/links", response_model=LinkList)
    async def my_links(
        user: CurrentUser,
        s: Session,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> LinkList:
        links, total = await service.list_links(s, user.id, limit, offset)
        items = [to_out(link, await clicks.pending(link.code)) for link in links]
        return LinkList(items=items, total=total)

    @app.get("/api/v1/links/{code}", response_model=LinkOut)
    async def info(code: str, user: CurrentUser, s: Session) -> LinkOut:
        link = await service.get_link(s, code)
        # Not yours (or owner-less v0.1 link) looks exactly like "doesn't exist".
        if link is None or link.owner_id != user.id:
            raise HTTPException(404, "link not found")
        return to_out(link, await clicks.pending(code))

    @app.get("/{code}", include_in_schema=False)
    async def redirect(code: str) -> RedirectResponse:
        if not ALIAS_RE.fullmatch(code):
            raise HTTPException(404, "link not found")
        entry = await cache.get(code)
        if entry is None:
            async with db.sessionmaker() as s:
                link = await service.get_link(s, code)
            if link is None:
                raise HTTPException(404, "link not found")
            entry = (link.url, link.expires_at)
            await cache.set(code, entry)
        url, expires_at = entry
        if service.is_expired(expires_at):
            raise HTTPException(410, "link expired")
        await clicks.incr(code)
        return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})

    return app


app = create_app()
