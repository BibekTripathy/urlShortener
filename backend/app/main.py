import asyncio
import contextlib
import csv
import io
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

# Feature modules (M7). main.py only calls their hooks; the logic lives in each module.
from . import auth, protect, qr, redirect, service, threats, vercel_domains
from .cache import Cache, MemoryCache, RedisCache, link_key
from .clicks import (
    SOURCE_RE,  # noqa: F401 - re-exported (moved to clicks.py in M7)
    ClickBuffer,
    MemoryClickBuffer,
    RedisClickBuffer,
    click_event,  # noqa: F401 - re-exported (moved to clicks.py in M7)
    flush,
    flush_forever,
)
from .config import Settings, get_settings
from .context import AppContext
from .db import Database
from .domains import (
    DnsResolver,
    DomainError,
    Resolver,
    check_dns,
    host_of,
    new_token,
    normalize_hostname,
    request_host,
    txt_name,
)
from .models import Domain, Link, User
from .ratelimit import Limiter, MemoryRateLimiter, RedisRateLimiter
from .schemas import (
    BulkCreate,
    BulkError,
    BulkOut,
    BulkResult,
    DomainCreate,
    DomainList,
    DomainOut,
    LinkCreate,
    LinkList,
    LinkOut,
    LinkStats,
    LinkUpdate,
    LoginIn,
    PrimaryDomain,
    RegisterIn,
    UserOut,
)

# Never served on a custom domain: those hosts only redirect.
SERVICE_PATH_RE = re.compile(r"^/(?:api|app|docs|redoc|openapi\.json)(?:/|$)")


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; they are UTC."""
    return dt.replace(tzinfo=UTC) if dt is not None and dt.tzinfo is None else dt


# Spreadsheet apps run cells starting with these as formulas (CSV injection).
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
EXPORT_COLUMNS = ("short_url", "code", "domain", "url", "clicks", "created_at", "expires_at")


def csv_safe(value: object) -> str:
    """A CSV cell that a spreadsheet shows as text: formula-like strings get a leading `'`."""
    if value is None:
        return ""
    text = value.isoformat() if isinstance(value, datetime) else str(value)
    return f"'{text}" if text.startswith(FORMULA_PREFIXES) else text


def validation_detail(e: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, err['loc'])) or 'item'}: "
        f"{err['msg'].removeprefix('Value error, ')}"
        for err in e.errors()
    )


def create_app(
    settings: Settings | None = None,
    redis=None,
    resolver: Resolver | None = None,
    http: httpx.AsyncClient | None = None,
) -> FastAPI:
    """`http`: the client for outbound calls (tests pass one with an httpx.MockTransport)."""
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
    own_host = host_of(settings.base_url)
    # Vercel's deployment / branch / production *.vercel.app hosts serve the primary
    # domain's links too. They are aliases, not custom domains.
    aliases = settings.primary_host_aliases(own_host)
    primary_hosts = {own_host} | aliases
    scheme = urlsplit(settings.base_url).scheme or "https"
    cname_target = (settings.custom_domain_target or own_host).rstrip(".").lower()
    # No redirects followed: every outbound URL is a fixed API / feed endpoint, so a 3xx is
    # an error, not something to chase (and never a way to reach an internal address).
    http = http or httpx.AsyncClient(
        timeout=settings.http_timeout_seconds, follow_redirects=False
    )
    ctx = AppContext(
        settings=settings, db=db, cache=cache, clicks=clicks, limiter=limiter,
        auth_limiter=auth_limiter, http=http, redis=redis, own_host=own_host,
        aliases=aliases, direct_clicks=direct_clicks,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.auto_create_tables:
            await db.create_all()
        app.state.primary_domain_id = await service.ensure_primary_domain(
            db.sessionmaker, own_host
        )
        ctx.primary_domain_id = app.state.primary_domain_id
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

    app = FastAPI(title="urlShortener API", version="0.1.0", lifespan=lifespan)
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
    Session = Annotated[AsyncSession, Depends(db.session)]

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

    def short_url(link: Link) -> str:
        if link.domain.hostname == own_host:
            return f"{settings.base_url.rstrip('/')}/{link.code}"
        return f"{scheme}://{link.domain.hostname}/{link.code}"

    def to_out(link: Link, pending: int = 0) -> LinkOut:
        return LinkOut(
            code=link.code,
            domain_id=link.domain_id,
            domain=link.domain.hostname,
            short_url=short_url(link),
            url=link.url,
            clicks=link.clicks + pending,
            created_at=link.created_at,
            expires_at=link.expires_at,
            has_password=link.password_hash is not None,
            max_clicks=link.max_clicks,
            uses=link.uses or 0,
            flagged=link.flagged_at is not None,
            flag_reason=link.flag_reason,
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

    client_ip = ctx.client_ip  # X-Real-IP on Vercel, the proxy-resolved peer elsewhere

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

    async def link_domain(s: AsyncSession, user: User, domain_id: int | None) -> int:
        """The domain a new link goes on: the primary host, or a verified domain of mine."""
        primary = app.state.primary_domain_id
        if domain_id is None or domain_id == primary:
            return primary
        domain = await s.get(Domain, domain_id)
        if domain is None or domain.owner_id != user.id:
            raise service.LinkError(404, "domain not found")
        if domain.verified_at is None:
            raise service.LinkError(422, "domain is not verified yet")
        return domain.id

    async def new_link(
        s: AsyncSession,
        user: User,
        body: LinkCreate,
        hosts: set[str],
        commit: bool = True,
        verdicts: dict[str, threats.Verdict] | None = None,
    ) -> Link:
        """Single-create logic shared with bulk: domain check, loop check, threat check,
        insert. Bulk passes `verdicts` from its one batched scan."""
        domain_id = await link_domain(s, user, body.domain_id)
        service.validate_url(body.url, settings.max_url_length, hosts)
        await threats.check_target(ctx, body.url, verdicts)  # hook (feature A): 422 if flagged
        return await service.create_link(
            s, body.url, body.alias, body.expires_in_days, settings.code_length, user.id,
            domain_id, commit=commit, password=body.password, max_clicks=body.max_clicks,
        )

    async def cache_link(link: Link) -> None:
        """Write the link's committed state to the cache (a tombstone once deleted). Every
        change does this after its commit instead of deleting the key: a redirect that
        missed the cache just before the change only fills an EMPTY key (cache.add), so it
        can't put the pre-change entry back (e.g. a link served without its new password)."""
        await cache.set(link_key(link.domain.hostname, link.code), service.cache_entry(link))

    async def own_hosts(s: AsyncSession) -> set[str]:
        # Loop check: neither the primary host (or its aliases) nor any verified custom domain.
        return await service.verified_hosts(s) | primary_hosts

    @app.post("/api/v1/links", status_code=201, response_model=LinkOut)
    async def create(body: LinkCreate, user: CurrentUser, s: Session) -> LinkOut:
        if not await limiter.allow(f"user:{user.id}"):
            raise HTTPException(429, "rate limit exceeded")

        async def work() -> LinkOut:
            link = await new_link(s, user, body, await own_hosts(s))
            await cache_link(link)
            return to_out(link)

        return await guard(work)()

    # Literal paths before `/links/{code}` so they aren't taken for codes.
    @app.post("/api/v1/links/bulk", response_model=BulkOut)
    async def create_bulk(body: BulkCreate, user: CurrentUser, s: Session) -> BulkOut:
        """Up to 100 links. Always 200: each item reports its own status. Each insert runs in
        its own SAVEPOINT, so a failing item never undoes the others; one commit at the end.
        Rate limit: every item that passes validation costs one request from the same
        per-user budget as single creates. When the budget runs out mid-batch, that item and
        every later valid item fail with status 429; earlier items are still created."""
        hosts = await own_hosts(s)
        results: list[BulkResult | None] = [None] * len(body.items)
        created: list[tuple[int, Link]] = []
        # Pass 1: validate and charge the rate limit, item by item, in order.
        accepted: list[tuple[int, LinkCreate]] = []
        limited = False
        for index, raw in enumerate(body.items):
            try:
                item = LinkCreate.model_validate(raw)
            except ValidationError as e:
                err = BulkError(status=422, detail=validation_detail(e))
                results[index] = BulkResult(index=index, ok=False, error=err)
                continue
            if limited or not await limiter.allow(f"user:{user.id}"):
                limited = True
                err = BulkError(status=429, detail="rate limit exceeded")
                results[index] = BulkResult(index=index, ok=False, error=err)
                continue
            accepted.append((index, item))
        # Hook (feature A): ONE batched threat lookup, and only for the items that passed
        # validation and the rate limit. A rate-limited request must not cost a Safe
        # Browsing call: the daily API quota is shared by everyone, and once it is spent
        # every check fails open.
        verdicts = (
            await threats.scan_urls(ctx, [item.url for _, item in accepted]) if accepted else {}
        )
        # Pass 2: create them, each in its own SAVEPOINT.
        for index, item in accepted:
            try:
                link = await new_link(s, user, item, hosts, commit=False, verdicts=verdicts)
            except service.LinkError as e:
                err = BulkError(status=e.status, detail=e.detail)
                results[index] = BulkResult(index=index, ok=False, error=err)
                continue
            created.append((index, link))
            results[index] = BulkResult(index=index, ok=True)
        await s.commit()
        for index, link in created:
            await cache_link(link)
            results[index].link = to_out(link)
        done = [r for r in results if r is not None]  # every index was filled above
        return BulkOut(results=done, created=len(created), failed=len(done) - len(created))

    @app.get(
        "/api/v1/links/export.csv",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/csv": {}}}},
    )
    async def export_csv(user: CurrentUser) -> StreamingResponse:
        """All my live links as CSV, streamed in pages. Formula-like cells are escaped."""
        user_id = user.id

        async def rows():
            buf = io.StringIO()
            writer = csv.writer(buf)

            def flush_buf() -> str:
                out = buf.getvalue()
                buf.seek(0)
                buf.truncate()
                return out

            writer.writerow(EXPORT_COLUMNS)
            yield flush_buf()
            # Own session: the request's session may be closed while the body streams.
            async with db.sessionmaker() as s:
                n = 0
                async for link in service.iter_links(s, user_id):
                    out = to_out(link, await clicks.pending(link.id))
                    writer.writerow([
                        csv_safe(out.short_url), csv_safe(out.code), csv_safe(out.domain),
                        csv_safe(out.url), out.clicks, csv_safe(as_utc(out.created_at)),
                        csv_safe(as_utc(out.expires_at)),
                    ])
                    n += 1
                    if n % 200 == 0:
                        yield flush_buf()
            yield flush_buf()

        return StreamingResponse(
            rows(),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="links.csv"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/v1/links", response_model=LinkList)
    async def my_links(
        user: CurrentUser,
        s: Session,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> LinkList:
        links, total = await service.list_links(s, user.id, limit, offset)
        items = [to_out(link, await clicks.pending(link.id)) for link in links]
        return LinkList(items=items, total=total)

    async def check_url(s: AsyncSession, url: str) -> None:
        service.validate_url(url, settings.max_url_length, await own_hosts(s))

    # Codes are unique per domain, so one user can own the same code on two domains;
    # `?domain_id=` picks one. Without it an ambiguous code is a 409.
    DomainParam = Annotated[int | None, Query(ge=1, description="disambiguates the code")]

    async def owned_link(
        code: str, user: User, s: AsyncSession, domain_id: int | None = None
    ) -> Link:
        links = await service.owned_links(s, user.id, code, domain_id)
        # Not yours (or owner-less v0.1 link, or deleted) looks exactly like "doesn't exist".
        if not links:
            raise HTTPException(404, "link not found")
        if len(links) > 1:
            raise HTTPException(
                409, "code exists on several of your domains; pass ?domain_id= to pick one"
            )
        return links[0]

    @app.get("/api/v1/links/{code}", response_model=LinkOut)
    async def info(
        code: str, user: CurrentUser, s: Session, domain_id: DomainParam = None
    ) -> LinkOut:
        link = await owned_link(code, user, s, domain_id)
        return to_out(link, await clicks.pending(link.id))

    @app.patch("/api/v1/links/{code}", response_model=LinkOut)
    async def edit(
        code: str, body: LinkUpdate, user: CurrentUser, s: Session, domain_id: DomainParam = None
    ) -> LinkOut:
        link = await owned_link(code, user, s, domain_id)
        changes = body.model_dump(include=body.model_fields_set)
        if "url" in changes:
            # A new target costs a threat lookup (Safe Browsing quota is per day), so URL
            # changes share the per-user budget with link creation.
            if not await limiter.allow(f"user:{user.id}"):
                raise HTTPException(429, "rate limit exceeded")
            await guard(check_url)(s, changes["url"])
            await guard(threats.check_target)(ctx, changes["url"])  # hook (feature A)
        link = await service.update_link(s, link, changes)
        await cache_link(link)  # after the commit, on that host's key
        return to_out(link, await clicks.pending(link.id))

    @app.delete("/api/v1/links/{code}", status_code=204)
    async def remove(
        code: str, user: CurrentUser, s: Session, domain_id: DomainParam = None
    ) -> Response:
        link = await owned_link(code, user, s, domain_id)
        await service.soft_delete_link(s, link)
        await cache_link(link)  # a tombstone: redirects answer 410 from the cache
        return Response(status_code=204)

    @app.get("/api/v1/links/{code}/stats", response_model=LinkStats)
    async def stats(
        code: str,
        user: CurrentUser,
        s: Session,
        # str literals: pydantic won't coerce the query string "7" to an int Literal.
        days: Annotated[Literal["7", "30", "90"], Query()] = "7",
        domain_id: DomainParam = None,
    ) -> LinkStats:
        link = await owned_link(code, user, s, domain_id)
        return LinkStats(code=code, **await service.link_stats(s, link.id, int(days)))

    @app.get(
        "/api/v1/links/{code}/qr",
        response_class=Response,
        responses={200: {"content": {t: {} for t in qr.MEDIA_TYPES.values()}}},
    )
    async def qr_code(
        code: str,
        user: CurrentUser,
        s: Session,
        format: Annotated[Literal["svg", "png"], Query()] = "svg",
        size: Annotated[int, Query(ge=qr.MIN_SIZE, le=qr.MAX_SIZE)] = qr.DEFAULT_SIZE,
        domain_id: DomainParam = None,
    ) -> Response:
        link = await owned_link(code, user, s, domain_id)
        body = qr.render_qr(qr.qr_target(to_out(link).short_url), format, size)
        return Response(
            body,
            media_type=qr.MEDIA_TYPES[format],
            # Auth-gated: browsers may reuse it, shared caches must not.
            headers={"Cache-Control": "private, max-age=3600", "Vary": "Cookie"},
        )

    # --- custom domains ------------------------------------------------------------------

    def domain_out(d: Domain) -> DomainOut:
        return DomainOut(
            id=d.id,
            hostname=d.hostname,
            verified=d.verified_at is not None,
            verified_at=as_utc(d.verified_at),
            created_at=as_utc(d.created_at),
            txt_name=txt_name(d.hostname),
            txt_value=d.verification_token or "",
            cname_target=cname_target,
        )

    async def owned_domain(domain_id: int, user: User, s: AsyncSession) -> Domain:
        domain = await s.get(Domain, domain_id)
        if domain is None or domain.owner_id != user.id:  # incl. the primary (owner NULL)
            raise HTTPException(404, "domain not found")
        return domain

    @app.get("/api/v1/domains/allowed", status_code=200)
    async def domain_allowed(
        s: Session, domain: Annotated[str, Query(max_length=300)] = ""
    ) -> dict:
        """For Caddy on-demand TLS (`ask`): 200 only for hosts we serve."""
        host = request_host(domain)
        if host and (host == own_host or host in await service.verified_hosts(s)):
            return {"domain": host, "allowed": True}
        raise HTTPException(404, "domain not allowed")

    @app.get("/api/v1/domains", response_model=DomainList)
    async def my_domains(user: CurrentUser, s: Session) -> DomainList:
        items = [domain_out(d) for d in await service.list_domains(s, user.id)]
        primary = PrimaryDomain(id=app.state.primary_domain_id, hostname=own_host)
        return DomainList(primary=primary, items=items)

    @app.post("/api/v1/domains", status_code=201, response_model=DomainOut)
    async def add_domain(body: DomainCreate, user: CurrentUser, s: Session) -> DomainOut:
        if not await limiter.allow(f"user:{user.id}"):
            raise HTTPException(429, "rate limit exceeded")
        try:
            hostname = normalize_hostname(body.hostname, own_host)
        except DomainError as e:
            raise HTTPException(422, str(e)) from None
        if hostname in aliases:
            raise HTTPException(422, "that is this service's own host")
        domain = await guard(service.create_domain)(s, user.id, hostname, new_token())
        return domain_out(domain)

    @app.post("/api/v1/domains/{domain_id}/verify", response_model=DomainOut)
    async def verify_domain(domain_id: int, user: CurrentUser, s: Session) -> DomainOut:
        domain = await owned_domain(domain_id, user, s)
        if domain.verified_at is None:
            problem = await check_dns(
                app.state.resolver, domain.hostname, domain.verification_token or "",
                cname_target,
            )
            if problem:
                raise HTTPException(422, f"verification failed: {problem}")
            # Hook (feature D): add the domain to the Vercel project first; raises 422 / 409
            # / 502 (domain stays unverified) if Vercel can't serve it. No-op off Vercel.
            await vercel_domains.attach(ctx, domain.hostname)
            domain.verified_at = datetime.now(UTC)
            await s.commit()
        return domain_out(domain)

    @app.delete("/api/v1/domains/{domain_id}", status_code=204)
    async def remove_domain(
        domain_id: int,
        user: CurrentUser,
        s: Session,
        background: BackgroundTasks,
        delete_links: Annotated[bool, Query()] = False,
    ) -> Response:
        domain = await owned_domain(domain_id, user, s)
        live = await service.live_link_count(s, domain.id)
        if live and not delete_links:
            raise HTTPException(
                409, f"domain has {live} link(s); pass ?delete_links=true to delete them too"
            )
        host = domain.hostname
        # Only a verified domain can have been attached by us. Never detach an unverified
        # one: that would let anyone register (not prove) a hostname and detach it.
        was_verified = domain.verified_at is not None
        await service.delete_domain(s, domain)
        # A redirect that missed the cache in the same instant could still re-add one entry
        # (cache.add on the now-empty key) and keep serving that former link of the owner's
        # until the TTL. Accepted: rare, harmless (the owner's own target), and writing a
        # tombstone per link would turn 404 (unknown host) into 410.
        await cache.delete_prefix(link_key(host, ""))
        if was_verified:
            # Hook (feature D): after the response, so a slow Vercel API never delays the
            # 204. detach() logs failures and never raises.
            background.add_task(vercel_domains.detach, ctx, host)
        return Response(status_code=204)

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

    # Feature routers. The GET /{code} redirect goes LAST: it matches any single segment.
    app.include_router(threats.router)  # feature A: GET /api/v1/internal/threats/refresh
    app.include_router(protect.router)  # feature B: POST /{code} (password unlock)
    app.include_router(redirect.router)  # GET /{code}

    return app


app = create_app()
