import asyncio
import contextlib
import csv
import io
import logging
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

# Feature modules (M7, M8). main.py only calls their hooks; the logic lives in each module.
from . import (
    auth,
    observability,
    protect,
    qr,
    redirect,
    resolve,
    routes_account,
    routes_admin,
    routes_auth,
    routes_keys,
    routes_reports,
    service,
    threats,
    vercel_domains,
)
from . import email as mail
from .access import Principal, RequireUser, RequireVerifiedUser, require_link_scope
from .cache import Cache, MemoryCache, RedisCache, link_key
from .clicks import (
    ClickBuffer,
    MemoryClickBuffer,
    RedisClickBuffer,
    flush,
    flush_forever,
)
from .config import Settings, get_settings
from .context import AppContext, Session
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
from .models import Domain, Link, as_utc
from .ratelimit import (
    Limiter,
    MemoryRateLimiter,
    RedisRateLimiter,
    allow_all,
    too_many_requests,
)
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
    PrimaryDomain,
)

log = logging.getLogger(__name__)

# Never served on a custom domain: those hosts only redirect.
SERVICE_PATH_RE = re.compile(r"^/(?:api|app|docs|redoc|openapi\.json)(?:/|$)")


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
    clicks: ClickBuffer
    hour = 3600  # the email and report budgets are per hour, the others per minute
    if redis is not None:
        cache = RedisCache(redis, settings.cache_ttl_seconds)
        limiter = RedisRateLimiter(redis, settings.rate_limit_per_minute)
        auth_limiter = RedisRateLimiter(redis, settings.login_rate_limit_per_minute)
        email_limiter = RedisRateLimiter(redis, settings.email_rate_limit_per_hour, hour)
        report_limiter = RedisRateLimiter(redis, settings.report_rate_limit_per_hour, hour)
        clicks = RedisClickBuffer(redis)
    else:
        cache = MemoryCache(settings.cache_max_items, settings.cache_ttl_seconds)
        limiter = MemoryRateLimiter(settings.rate_limit_per_minute)
        auth_limiter = MemoryRateLimiter(settings.login_rate_limit_per_minute)
        email_limiter = MemoryRateLimiter(settings.email_rate_limit_per_hour, hour)
        report_limiter = MemoryRateLimiter(settings.report_rate_limit_per_hour, hour)
        clicks = MemoryClickBuffer()
    # Wrapped at construction so "rate-limit rejections" are counted without touching any
    # call site (a no-op until the metrics land).
    limiter = observability.observe_limiter(limiter, "links")
    auth_limiter = observability.observe_limiter(auth_limiter, "auth")
    email_limiter = observability.observe_limiter(email_limiter, "email")
    report_limiter = observability.observe_limiter(report_limiter, "report")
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
    )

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
            disabled=link.disabled_at is not None,
            disabled_reason=link.disabled_reason,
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

    async def link_domain(s: AsyncSession, principal: Principal, domain_id: int | None) -> int:
        """The domain a new link goes on: the primary host, or a verified domain of mine."""
        primary = app.state.primary_domain_id
        if domain_id is None or domain_id == primary:
            return primary
        domain = await s.get(Domain, domain_id)
        if domain is None or domain.owner_id != principal.user.id:
            raise service.LinkError(404, "domain not found")
        if domain.verified_at is None:
            raise service.LinkError(422, "domain is not verified yet")
        return domain.id

    async def new_link(
        s: AsyncSession,
        principal: Principal,
        body: LinkCreate,
        hosts: set[str],
        commit: bool = True,
        verdicts: dict[str, threats.Verdict] | None = None,
    ) -> Link:
        """Single-create logic shared with bulk: domain check, loop check, threat check,
        insert. Bulk passes `verdicts` from its one batched scan."""
        domain_id = await link_domain(s, principal, body.domain_id)
        service.validate_url(body.url, settings.max_url_length, hosts)
        await threats.check_target(ctx, body.url, verdicts)  # hook (feature A): 422 if flagged
        return await service.create_link(
            s, body.url, body.alias, body.expires_in_days, settings.code_length,
            principal.user.id,
            domain_id, commit=commit, password=body.password, max_clicks=body.max_clicks,
        )

    async def own_hosts(s: AsyncSession) -> set[str]:
        # Loop check: neither the primary host (or its aliases) nor any verified custom domain.
        return await service.verified_hosts(s) | primary_hosts

    # Link endpoints accept a session cookie (and, once agent B lands, an API key with the
    # matching scope). Creating links also needs a verified email where verification is on.
    # Everything else (domains, keys, account, admin) is cookie-only: RequireUser.
    LinksRead = Annotated[Principal, Depends(require_link_scope("links:read"))]
    LinksWrite = Annotated[Principal, Depends(require_link_scope("links:write"))]
    LinksCreate = Annotated[
        Principal, Depends(require_link_scope("links:write", verified=True))
    ]
    StatsRead = Annotated[Principal, Depends(require_link_scope("stats:read"))]

    @app.post("/api/v1/links", status_code=201, response_model=LinkOut)
    async def create(body: LinkCreate, principal: LinksCreate, s: Session) -> LinkOut:
        if not await allow_all(limiter, principal.rate_keys):
            raise too_many_requests(limiter, "rate limit exceeded")

        async def work() -> LinkOut:
            link = await new_link(s, principal, body, await own_hosts(s))
            await resolve.cache_link(ctx, link)
            return to_out(link)

        return await guard(work)()

    # Literal paths before `/links/{code}` so they aren't taken for codes.
    @app.post("/api/v1/links/bulk", response_model=BulkOut)
    async def create_bulk(body: BulkCreate, principal: LinksCreate, s: Session) -> BulkOut:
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
            if limited or not await allow_all(limiter, principal.rate_keys):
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
                link = await new_link(
                    s, principal, item, hosts, commit=False, verdicts=verdicts
                )
            except service.LinkError as e:
                err = BulkError(status=e.status, detail=e.detail)
                results[index] = BulkResult(index=index, ok=False, error=err)
                continue
            created.append((index, link))
            results[index] = BulkResult(index=index, ok=True)
        await s.commit()
        for index, link in created:
            await resolve.cache_link(ctx, link)
            results[index].link = to_out(link)
        done = [r for r in results if r is not None]  # every index was filled above
        return BulkOut(results=done, created=len(created), failed=len(done) - len(created))

    @app.get(
        "/api/v1/links/export.csv",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/csv": {}}}},
    )
    async def export_csv(principal: LinksRead) -> StreamingResponse:
        """All my live links as CSV, streamed in pages. Formula-like cells are escaped."""
        user_id = principal.user.id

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
                chunk: list[Link] = []

                async def write_chunk() -> None:
                    # One pending read per chunk (a flush), not one per link.
                    pending = await clicks.pending_many([link.id for link in chunk])
                    for link in chunk:
                        out = to_out(link, pending[link.id])
                        writer.writerow([
                            csv_safe(out.short_url), csv_safe(out.code), csv_safe(out.domain),
                            csv_safe(out.url), out.clicks, csv_safe(as_utc(out.created_at)),
                            csv_safe(as_utc(out.expires_at)),
                        ])
                    chunk.clear()

                async for link in service.iter_links(s, user_id):
                    chunk.append(link)
                    if len(chunk) == 200:
                        await write_chunk()
                        yield flush_buf()
                await write_chunk()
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
        principal: LinksRead,
        s: Session,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> LinkList:
        links, total = await service.list_links(s, principal.user.id, limit, offset)
        pending = await clicks.pending_many([link.id for link in links])
        items = [to_out(link, pending[link.id]) for link in links]
        return LinkList(items=items, total=total)

    async def check_url(s: AsyncSession, url: str) -> None:
        service.validate_url(url, settings.max_url_length, await own_hosts(s))

    # Codes are unique per domain, so one user can own the same code on two domains;
    # `?domain_id=` picks one. Without it an ambiguous code is a 409.
    DomainParam = Annotated[int | None, Query(ge=1, description="disambiguates the code")]

    async def owned_link(
        code: str, principal: Principal, s: AsyncSession, domain_id: int | None = None
    ) -> Link:
        links = await service.owned_links(s, principal.user.id, code, domain_id)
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
        code: str, principal: LinksRead, s: Session, domain_id: DomainParam = None
    ) -> LinkOut:
        link = await owned_link(code, principal, s, domain_id)
        return to_out(link, await clicks.pending(link.id))

    @app.patch("/api/v1/links/{code}", response_model=LinkOut)
    async def edit(
        code: str,
        body: LinkUpdate,
        principal: LinksWrite,
        s: Session,
        domain_id: DomainParam = None,
    ) -> LinkOut:
        link = await owned_link(code, principal, s, domain_id)
        changes = body.model_dump(include=body.model_fields_set)
        if "url" in changes:
            # A new target costs a threat lookup (Safe Browsing quota is per day), so URL
            # changes share the per-user budget with link creation.
            if not await allow_all(limiter, principal.rate_keys):
                raise too_many_requests(limiter, "rate limit exceeded")
            await guard(check_url)(s, changes["url"])
            await guard(threats.check_target)(ctx, changes["url"])  # hook (feature A)
        link = await service.update_link(s, link, changes)
        # The row was loaded before the threat check and the hash: an admin's disable (or a
        # rescan flag) may have landed since, and the UPDATE above only wrote our own columns.
        # Re-read so the cache entry cannot overwrite that decision with a stale `f=0`.
        await s.refresh(link)
        await resolve.cache_link(ctx, link)  # after the commit, on that host's key
        return to_out(link, await clicks.pending(link.id))

    @app.delete("/api/v1/links/{code}", status_code=204)
    async def remove(
        code: str, principal: LinksWrite, s: Session, domain_id: DomainParam = None
    ) -> Response:
        link = await owned_link(code, principal, s, domain_id)
        await service.soft_delete_link(s, link)
        await resolve.cache_link(ctx, link)  # a tombstone: redirects answer 410 from the cache
        return Response(status_code=204)

    @app.get("/api/v1/links/{code}/stats", response_model=LinkStats)
    async def stats(
        code: str,
        principal: StatsRead,
        s: Session,
        # str literals: pydantic won't coerce the query string "7" to an int Literal.
        days: Annotated[Literal["7", "30", "90"], Query()] = "7",
        domain_id: DomainParam = None,
    ) -> LinkStats:
        link = await owned_link(code, principal, s, domain_id)
        return LinkStats(code=code, **await service.link_stats(s, link.id, int(days)))

    @app.get(
        "/api/v1/links/{code}/qr",
        response_class=Response,
        responses={200: {"content": {t: {} for t in qr.MEDIA_TYPES.values()}}},
    )
    async def qr_code(
        code: str,
        principal: LinksRead,
        s: Session,
        format: Annotated[Literal["svg", "png"], Query()] = "svg",
        size: Annotated[int, Query(ge=qr.MIN_SIZE, le=qr.MAX_SIZE)] = qr.DEFAULT_SIZE,
        domain_id: DomainParam = None,
    ) -> Response:
        link = await owned_link(code, principal, s, domain_id)
        body = qr.render_qr(qr.qr_target(to_out(link).short_url), format, size)
        return Response(
            body,
            media_type=qr.MEDIA_TYPES[format],
            # Auth-gated: browsers may reuse it, shared caches must not.
            headers={
                "Cache-Control": "private, max-age=3600",
                "Vary": "Cookie, Authorization",
            },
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

    async def owned_domain(domain_id: int, principal: Principal, s: AsyncSession) -> Domain:
        domain = await s.get(Domain, domain_id)
        if domain is None or domain.owner_id != principal.user.id:  # incl. the primary (owner NULL)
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
    async def my_domains(principal: RequireUser, s: Session) -> DomainList:
        items = [domain_out(d) for d in await service.list_domains(s, principal.user.id)]
        primary = PrimaryDomain(id=app.state.primary_domain_id, hostname=own_host)
        return DomainList(primary=primary, items=items)

    @app.post("/api/v1/domains", status_code=201, response_model=DomainOut)
    async def add_domain(
        body: DomainCreate, principal: RequireVerifiedUser, s: Session
    ) -> DomainOut:
        # Same bucket as link creation on purpose (cookie sessions only, so always `user:`).
        if not await allow_all(limiter, principal.rate_keys):
            raise too_many_requests(limiter, "rate limit exceeded")
        try:
            hostname = normalize_hostname(body.hostname, own_host)
        except DomainError as e:
            raise HTTPException(422, str(e)) from None
        if hostname in aliases:
            raise HTTPException(422, "that is this service's own host")
        domain = await guard(service.create_domain)(
            s, principal.user.id, hostname, new_token()
        )
        return domain_out(domain)

    @app.post("/api/v1/domains/{domain_id}/verify", response_model=DomainOut)
    async def verify_domain(domain_id: int, principal: RequireUser, s: Session) -> DomainOut:
        domain = await owned_domain(domain_id, principal, s)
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
        principal: RequireUser,
        s: Session,
        background: BackgroundTasks,
        delete_links: Annotated[bool, Query()] = False,
    ) -> Response:
        domain = await owned_domain(domain_id, principal, s)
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
