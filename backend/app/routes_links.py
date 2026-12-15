"""Link and domain routes (moved out of main.py)."""

import csv
import io
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from . import (
    qr,
    resolve,
    service,
    threats,
    vercel_domains,
)
from .access import Principal, RequireUser, RequireVerifiedUser, require_link_scope
from .cache import link_key
from .context import AppContext, Ctx, Session
from .domains import (
    DomainError,
    check_dns,
    new_token,
    normalize_hostname,
    request_host,
    txt_name,
)
from .models import Domain, Link, as_utc
from .ratelimit import (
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


router = APIRouter()


def short_url(ctx: AppContext, link: Link) -> str:
    if link.domain.hostname == ctx.own_host:
        return f"{ctx.settings.base_url.rstrip('/')}/{link.code}"
    return f"{ctx.scheme}://{link.domain.hostname}/{link.code}"


def to_out(ctx: AppContext, link: Link, pending: int = 0) -> LinkOut:
    return LinkOut(
        code=link.code,
        domain_id=link.domain_id,
        domain=link.domain.hostname,
        short_url=short_url(ctx, link),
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


async def rate_guard(ctx: AppContext, principal: Principal) -> None:
    """Charge one request to the per-user link budget, or answer 429."""
    if not await allow_all(ctx.limiter, principal.rate_keys):
        raise too_many_requests(ctx.limiter, "rate limit exceeded")



async def link_domain(
    ctx: AppContext, s: AsyncSession, principal: Principal, domain_id: int | None
) -> int:
    """The domain a new link goes on: the primary host, or a verified domain of mine."""
    primary = ctx.primary_domain_id
    if domain_id is None or domain_id == primary:
        return primary
    domain = await s.get(Domain, domain_id)
    if domain is None or domain.owner_id != principal.user.id:
        raise service.LinkError(404, "domain not found")
    if domain.verified_at is None:
        raise service.LinkError(422, "domain is not verified yet")
    return domain.id


async def new_link(
    ctx: AppContext,
    s: AsyncSession,
    principal: Principal,
    body: LinkCreate,
    hosts: set[str],
    commit: bool = True,
    verdicts: dict[str, threats.Verdict] | None = None,
) -> Link:
    """Single-create logic shared with bulk: domain check, loop check, threat check,
    insert. Bulk passes `verdicts` from its one batched scan."""
    domain_id = await link_domain(ctx, s, principal, body.domain_id)
    service.validate_url(body.url, ctx.settings.max_url_length, hosts)
    await threats.check_target(ctx, body.url, verdicts)  # hook (feature A): 422 if flagged
    return await service.create_link(
        s, body.url, body.alias, body.expires_in_days, ctx.settings.code_length,
        principal.user.id,
        domain_id, commit=commit, password=body.password, max_clicks=body.max_clicks,
    )


async def own_hosts(ctx: AppContext, s: AsyncSession) -> set[str]:
    # Loop check: neither the primary host (or its aliases) nor any verified custom domain.
    return await service.verified_hosts(s) | ctx.primary_hosts


# Link endpoints accept a session cookie (and, once agent B lands, an API key with the
# matching scope). Creating links also needs a verified email where verification is on.
# Everything else (domains, keys, account, admin) is cookie-only: RequireUser.
LinksRead = Annotated[Principal, Depends(require_link_scope("links:read"))]
LinksWrite = Annotated[Principal, Depends(require_link_scope("links:write"))]
LinksCreate = Annotated[
    Principal, Depends(require_link_scope("links:write", verified=True))
]
StatsRead = Annotated[Principal, Depends(require_link_scope("stats:read"))]


@router.post("/api/v1/links", status_code=201, response_model=LinkOut)
async def create(
    body: LinkCreate, principal: LinksCreate, s: Session, ctx: Ctx
) -> LinkOut:
    await rate_guard(ctx, principal)

    async def work() -> LinkOut:
        link = await new_link(ctx, s, principal, body, await own_hosts(ctx, s))
        await resolve.cache_link(ctx, link)
        return to_out(ctx, link)

    return await guard(work)()


# Literal paths before `/links/{code}` so they aren't taken for codes.
@router.post("/api/v1/links/bulk", response_model=BulkOut)
async def create_bulk(
    body: BulkCreate, principal: LinksCreate, s: Session, ctx: Ctx
) -> BulkOut:
    """Up to 100 links. Always 200: each item reports its own status. Each insert runs in
    its own SAVEPOINT, so a failing item never undoes the others; one commit at the end.
    Rate limit: every item that passes validation costs one request from the same
    per-user budget as single creates. When the budget runs out mid-batch, that item and
    every later valid item fail with status 429; earlier items are still created."""
    hosts = await own_hosts(ctx, s)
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
        if limited or not await allow_all(ctx.limiter, principal.rate_keys):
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
                ctx, s, principal, item, hosts, commit=False, verdicts=verdicts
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
        results[index].link = to_out(ctx, link)
    done = [r for r in results if r is not None]  # every index was filled above
    return BulkOut(results=done, created=len(created), failed=len(done) - len(created))


@router.get(
    "/api/v1/links/export.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}}},
)
async def export_csv(principal: LinksRead, ctx: Ctx) -> StreamingResponse:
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
        async with ctx.db.sessionmaker() as s:
            chunk: list[Link] = []

            async def write_chunk() -> None:
                # One pending read per chunk (a flush), not one per link.
                pending = await ctx.clicks.pending_many([link.id for link in chunk])
                for link in chunk:
                    out = to_out(ctx, link, pending[link.id])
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


@router.get("/api/v1/links", response_model=LinkList)
async def my_links(
    principal: LinksRead,
    s: Session,
    ctx: Ctx,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LinkList:
    links, total = await service.list_links(s, principal.user.id, limit, offset)
    pending = await ctx.clicks.pending_many([link.id for link in links])
    items = [to_out(ctx, link, pending[link.id]) for link in links]
    return LinkList(items=items, total=total)


async def check_url(ctx: AppContext, s: AsyncSession, url: str) -> None:
    service.validate_url(url, ctx.settings.max_url_length, await own_hosts(ctx, s))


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


@router.get("/api/v1/links/{code}", response_model=LinkOut)
async def info(
    code: str, principal: LinksRead, s: Session, ctx: Ctx, domain_id: DomainParam = None
) -> LinkOut:
    link = await owned_link(code, principal, s, domain_id)
    return to_out(ctx, link, await ctx.clicks.pending(link.id))


@router.patch("/api/v1/links/{code}", response_model=LinkOut)
async def edit(
    code: str,
    body: LinkUpdate,
    principal: LinksWrite,
    s: Session,
    ctx: Ctx,
    domain_id: DomainParam = None,
) -> LinkOut:
    link = await owned_link(code, principal, s, domain_id)
    changes = body.model_dump(include=body.model_fields_set)
    if "url" in changes:
        # A new target costs a threat lookup (Safe Browsing quota is per day), so URL
        # changes share the per-user budget with link creation.
        await rate_guard(ctx, principal)
        await guard(check_url)(ctx, s, changes["url"])
        await guard(threats.check_target)(ctx, changes["url"])  # hook (feature A)
    link = await service.update_link(s, link, changes)
    # The row was loaded before the threat check and the hash: an admin's disable (or a
    # rescan flag) may have landed since, and the UPDATE above only wrote our own columns.
    # Re-read so the cache entry cannot overwrite that decision with a stale `f=0`.
    await s.refresh(link)
    await resolve.cache_link(ctx, link)  # after the commit, on that host's key
    return to_out(ctx, link, await ctx.clicks.pending(link.id))


@router.delete("/api/v1/links/{code}", status_code=204)
async def remove(
    code: str, principal: LinksWrite, s: Session, ctx: Ctx, domain_id: DomainParam = None
) -> Response:
    link = await owned_link(code, principal, s, domain_id)
    await service.soft_delete_link(s, link)
    await resolve.cache_link(ctx, link)  # a tombstone: redirects answer 410 from the cache
    return Response(status_code=204)


@router.get("/api/v1/links/{code}/stats", response_model=LinkStats)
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


@router.get(
    "/api/v1/links/{code}/qr",
    response_class=Response,
    responses={200: {"content": {t: {} for t in qr.MEDIA_TYPES.values()}}},
)
async def qr_code(
    code: str,
    principal: LinksRead,
    s: Session,
    ctx: Ctx,
    format: Annotated[Literal["svg", "png"], Query()] = "svg",
    size: Annotated[int, Query(ge=qr.MIN_SIZE, le=qr.MAX_SIZE)] = qr.DEFAULT_SIZE,
    domain_id: DomainParam = None,
) -> Response:
    link = await owned_link(code, principal, s, domain_id)
    body = qr.render_qr(qr.qr_target(to_out(ctx, link).short_url), format, size)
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


def domain_out(ctx: AppContext, d: Domain) -> DomainOut:
    return DomainOut(
        id=d.id,
        hostname=d.hostname,
        verified=d.verified_at is not None,
        verified_at=as_utc(d.verified_at),
        created_at=as_utc(d.created_at),
        txt_name=txt_name(d.hostname),
        txt_value=d.verification_token or "",
        cname_target=ctx.cname_target,
    )


async def owned_domain(domain_id: int, principal: Principal, s: AsyncSession) -> Domain:
    domain = await s.get(Domain, domain_id)
    if domain is None or domain.owner_id != principal.user.id:  # incl. the primary (owner NULL)
        raise HTTPException(404, "domain not found")
    return domain


@router.get("/api/v1/domains/allowed", status_code=200)
async def domain_allowed(
    s: Session, ctx: Ctx, domain: Annotated[str, Query(max_length=300)] = ""
) -> dict:
    """For Caddy on-demand TLS (`ask`): 200 only for hosts we serve."""
    host = request_host(domain)
    if host and (host == ctx.own_host or host in await service.verified_hosts(s)):
        return {"domain": host, "allowed": True}
    raise HTTPException(404, "domain not allowed")


@router.get("/api/v1/domains", response_model=DomainList)
async def my_domains(principal: RequireUser, s: Session, ctx: Ctx) -> DomainList:
    items = [domain_out(ctx, d) for d in await service.list_domains(s, principal.user.id)]
    primary = PrimaryDomain(id=ctx.primary_domain_id, hostname=ctx.own_host)
    return DomainList(primary=primary, items=items)


@router.post("/api/v1/domains", status_code=201, response_model=DomainOut)
async def add_domain(
    body: DomainCreate, principal: RequireVerifiedUser, s: Session, ctx: Ctx
) -> DomainOut:
    # Same bucket as link creation on purpose (cookie sessions only, so always `user:`).
    await rate_guard(ctx, principal)
    try:
        hostname = normalize_hostname(body.hostname, ctx.own_host)
    except DomainError as e:
        raise HTTPException(422, str(e)) from None
    if hostname in ctx.aliases:
        raise HTTPException(422, "that is this service's own host")
    domain = await guard(service.create_domain)(
        s, principal.user.id, hostname, new_token()
    )
    return domain_out(ctx, domain)


@router.post("/api/v1/domains/{domain_id}/verify", response_model=DomainOut)
async def verify_domain(
    domain_id: int, principal: RequireUser, s: Session, ctx: Ctx, request: Request
) -> DomainOut:
    domain = await owned_domain(domain_id, principal, s)
    if domain.verified_at is None:
        problem = await check_dns(
            request.app.state.resolver, domain.hostname, domain.verification_token or "",
            ctx.cname_target,
        )
        if problem:
            raise HTTPException(422, f"verification failed: {problem}")
        # Hook (feature D): add the domain to the Vercel project first; raises 422 / 409
        # / 502 (domain stays unverified) if Vercel can't serve it. No-op off Vercel.
        await vercel_domains.attach(ctx, domain.hostname)
        domain.verified_at = datetime.now(UTC)
        await s.commit()
    return domain_out(ctx, domain)


@router.delete("/api/v1/domains/{domain_id}", status_code=204)
async def remove_domain(
    domain_id: int,
    principal: RequireUser,
    s: Session,
    ctx: Ctx,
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
    await ctx.cache.delete_prefix(link_key(host, ""))
    if was_verified:
        # Hook (feature D): after the response, so a slow Vercel API never delays the
        # 204. detach() logs failures and never raises.
        background.add_task(vercel_domains.detach, ctx, host)
    return Response(status_code=204)
