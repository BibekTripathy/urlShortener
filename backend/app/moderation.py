"""Abuse reports and moderation: what the public report endpoint stores and what admins do
with it. The routes (`routes_reports`, `routes_admin`) stay thin; the decisions live here.

Design stance, in one place:
- A report is a signal, never an action. Nothing a stranger submits can change a link; only
  an admin's explicit disable does, and it uses its own columns (`links.disabled_*`) because
  the daily threat rescan mirrors the feeds and would clear a flag it did not set.
- The public endpoint must not be an oracle for "does this code exist", so every well-formed
  request gets the same 202 whether it was stored, deduplicated, dropped or about nothing.
- No raw IPs are stored: only a keyed hash of the network bucket, used for the daily dedupe.
"""

import logging
from datetime import UTC, datetime
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, Request
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from . import crypto, email, resolve, service
from .config import Settings
from .context import AppContext
from .domains import request_host
from .models import Link, Report, User, as_utc
from .schemas import (
    ReportDetailOut,
    ReportGroupOut,
    ReportGroupsOut,
    ReportIn,
    ReportItemOut,
    ReportLinkOut,
)

log = logging.getLogger("shrt.moderation")

MAX_HOST = 253
MAX_CODE = 32
SAMPLES_PER_GROUP = 3
PURPOSE_IP = "report-ip-v1"


# --- links to the report page (used by the 403 page and the unlock page) -----------------

def short_url_for(settings: Settings, host: str, code: str) -> str:
    """Absolute short URL. Custom domains are https only (Vercel terminates TLS); the
    primary host follows BASE_URL, so local dev (http) still produces working links."""
    own = urlsplit(settings.base_url)
    scheme = own.scheme if host == own.hostname else "https"
    return f"{scheme}://{host}/{code}"


def report_page_url(ctx: AppContext, request: Request, code: str) -> str:
    """The link on the 403 and unlock pages. Built from BASE_URL, never from the request
    Host: the SPA (`/app`) is hidden on custom hosts by the host guard, so a relative link
    from a user's domain would 404. Only the *reported* short URL carries the visitor's host,
    as a query value (urlencoded by `link_url`)."""
    host = request_host(request.headers.get("host"))
    if host in ctx.aliases:
        host = ctx.own_host
    return email.link_url(ctx.settings, "/app/report", url=short_url_for(ctx.settings, host, code))


# --- public report ----------------------------------------------------------------------

def parse_short_url(raw: str) -> tuple[str, str] | None:
    """(host, code) from a reported short URL, or None if it cannot be one of ours: any
    scheme but http(s), no host, a path that is not exactly one segment, or absurd lengths.
    Dropped, never an error: the response must not depend on what we make of the input."""
    try:
        parts = urlsplit(raw.strip())
        host = (parts.hostname or "").rstrip(".").lower()
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or len(host) > MAX_HOST:
        return None
    code = parts.path.strip("/")
    if not code or "/" in code or len(code) > MAX_CODE:
        return None
    return host, code


async def submit_report(ctx: AppContext, s: AsyncSession, body: ReportIn, bucket: str) -> None:
    """Store a report if it is worth storing. Never raises for bad input and returns nothing,
    so the route can answer identically for every case."""
    if body.website.strip():  # honeypot: only bots fill the hidden field
        return
    parsed = parse_short_url(body.short_url)
    if parsed is None:
        return
    host, code = parsed
    if host in ctx.aliases:
        host = ctx.own_host  # one canonical key per link, so reports group and dedupe together
    if host != ctx.own_host and host not in await service.verified_hosts(s):
        return  # not our host: don't let the table become a dump for arbitrary URLs
    link = await service.resolve_link(s, host, code, ctx.primary_domain_id, ctx.own_host)
    link_id = link.id if link is not None else None
    # Close the read-only transaction before writing. On SQLite two transactions that both
    # hold a read lock and then try to write deadlock at once ("database is locked", no
    # busy-wait), which would turn a harmless duplicate into a 500. Writing from a fresh
    # transaction makes the second writer queue and lose to the unique constraint instead.
    await s.rollback()
    s.add(Report(
        link_id=link_id,  # unknown codes are kept, unlinked
        host=host,
        code=code,
        category=body.category,
        details=body.details,
        reporter_email=str(body.reporter_email) if body.reporter_email else None,
        # Keyed hash of the network bucket (`protect.ip_bucket`; IPv6 -> its /64): enough to
        # dedupe a reporter's repeats within a day, useless for identifying anyone without
        # SECRET_KEY.
        ip_hash=crypto.hmac_hex(ctx.settings.secret_key, PURPOSE_IP, bucket),
        report_day=datetime.now(UTC).date(),
    ))
    try:
        await s.commit()
    except IntegrityError:
        # uq_reports_dedupe: this reporter already reported this link today. The constraint
        # (not a check-then-insert) makes two concurrent duplicates safe.
        await s.rollback()


# --- admin: queue ------------------------------------------------------------------------

def _encode_cursor(last_at: datetime, host: str, code: str) -> str:
    return f"{as_utc(last_at).isoformat()}|{host}|{code}"


def _decode_cursor(cursor: str | None) -> tuple[datetime, str, str] | None:
    if not cursor:
        return None
    try:
        stamp, host, code = cursor.split("|", 2)
        return datetime.fromisoformat(stamp), host, code
    except ValueError:
        return None  # a mangled cursor just starts from the top


async def report_groups(
    ctx: AppContext, s: AsyncSession, status: str, limit: int, cursor: str | None
) -> ReportGroupsOut:
    """Reports of one status grouped by (host, code), newest activity first. A group is the
    unit moderators act on: ten reports of one link are one decision."""
    last = func.max(Report.created_at)
    q = (
        select(
            Report.host, Report.code, func.count(Report.id), func.min(Report.created_at),
            last, func.max(Report.link_id),
        )
        .where(Report.status == status)
        .group_by(Report.host, Report.code)
        .order_by(last.desc(), Report.host, Report.code)
        .limit(limit + 1)
    )
    after = _decode_cursor(cursor)
    if after is not None:
        at, host, code = after
        q = q.having(
            (last < at) | ((last == at) & (tuple_(Report.host, Report.code) > (host, code)))
        )
    rows = (await s.execute(q)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    keys = [(r[0], r[1]) for r in rows]

    categories: dict[tuple[str, str], dict[str, int]] = {}
    samples: dict[tuple[str, str], list[str]] = {}
    links: dict[int, Link] = {}
    owners: dict[int, str] = {}
    if keys:
        pair = tuple_(Report.host, Report.code).in_(keys)
        for host, code, cat, n in await s.execute(
            select(Report.host, Report.code, Report.category, func.count(Report.id))
            .where(Report.status == status, pair)
            .group_by(Report.host, Report.code, Report.category)
        ):
            categories.setdefault((host, code), {})[cat] = n
        # A few free-text samples so the queue is readable without opening each group. One
        # bounded query for the whole page, trimmed per group here.
        detail_rows = await s.execute(
            select(Report.host, Report.code, Report.details)
            .where(Report.status == status, Report.details != "", pair)
            .order_by(Report.id.desc())
            .limit(len(keys) * 20)
        )
        for host, code, details in detail_rows:
            bucket = samples.setdefault((host, code), [])
            if len(bucket) < SAMPLES_PER_GROUP:
                bucket.append(details)
        link_ids = {r[5] for r in rows if r[5] is not None}
        if link_ids:
            for link in (await s.scalars(select(Link).where(Link.id.in_(link_ids)))).unique():
                links[link.id] = link
            owner_ids = {link.owner_id for link in links.values() if link.owner_id}
            if owner_ids:
                owners = dict((await s.execute(
                    select(User.id, User.email).where(User.id.in_(owner_ids))
                )).all())

    groups = []
    for host, code, count, first_at, last_at, link_id in rows:
        link = links.get(link_id) if link_id is not None else None
        groups.append(ReportGroupOut(
            host=host, code=code, link_id=link_id,
            short_url=short_url_for(ctx.settings, host, code),
            url_host=(urlsplit(link.url).hostname if link is not None else None),
            owner_email=owners.get(link.owner_id) if link is not None and link.owner_id else None,
            count=count, categories=categories.get((host, code), {}),
            first_at=as_utc(first_at), last_at=as_utc(last_at),
            disabled=link is not None and link.disabled_at is not None,
            sample_details=samples.get((host, code), []),
        ))
    nxt = _encode_cursor(groups[-1].last_at, groups[-1].host, groups[-1].code) if more else None
    return ReportGroupsOut(groups=groups, next_cursor=nxt)


async def report_detail(
    ctx: AppContext, s: AsyncSession, host: str, code: str
) -> ReportDetailOut:
    rows = list(await s.scalars(
        select(Report).where(Report.host == host, Report.code == code).order_by(Report.id.desc())
    ))
    link = await service.resolve_link(s, host, code, ctx.primary_domain_id, ctx.own_host)
    link_out = None
    if link is not None:
        owner = await s.get(User, link.owner_id) if link.owner_id else None
        link_out = ReportLinkOut(
            id=link.id, short_url=short_url_for(ctx.settings, host, code), url=link.url,
            owner_email=owner.email if owner else None, disabled=link.disabled_at is not None,
            disabled_reason=link.disabled_reason, disabled_at=as_utc(link.disabled_at),
            flagged=link.flagged_at is not None,
        )
    return ReportDetailOut(
        reports=[ReportItemOut(
            id=r.id, category=r.category, details=r.details, reporter_email=r.reporter_email,
            created_at=as_utc(r.created_at), status=r.status,
        ) for r in rows],
        link=link_out,
    )


# --- admin: actions ----------------------------------------------------------------------

async def dismiss(s: AsyncSession, admin: User, host: str, code: str) -> int:
    result = await s.execute(
        update(Report)
        .where(Report.host == host, Report.code == code, Report.status == "open")
        .values(status="dismissed", resolved_at=datetime.now(UTC), resolved_by=admin.id)
    )
    await s.commit()
    return result.rowcount or 0


async def _link(s: AsyncSession, link_id: int) -> Link | None:
    return (await s.execute(select(Link).where(Link.id == link_id))).unique().scalar_one_or_none()


async def disable_link(
    ctx: AppContext, s: AsyncSession, background: BackgroundTasks, admin: User,
    link_id: int, reason: str,
) -> Link | None:
    """Disable a link (None = no such link). Idempotent: a second call keeps the first
    timestamp and reason, closes any newly arrived open reports and rewrites the cache entry
    (which also repairs a stale `f=0` entry; see README rollout notes), but sends no second
    email."""
    link = await _link(s, link_id)
    if link is None:
        return None
    first_time = link.disabled_at is None
    now = datetime.now(UTC)
    if first_time:
        link.disabled_at, link.disabled_reason = now, reason
    await s.execute(
        update(Report)
        .where(Report.link_id == link.id, Report.status == "open")
        .values(status="actioned", resolved_at=now, resolved_by=admin.id)
    )
    await s.commit()
    # After the commit and as a `set` (resolve.cache_link): the very next redirect, on any
    # worker sharing the cache, serves the 403 page without waiting for the TTL, and an
    # in-flight cache refill (set-if-absent) cannot put the old entry back.
    await resolve.cache_link(ctx, link)
    if first_time and link.owner_id is not None:
        owner = await s.get(User, link.owner_id)
        if owner is not None:
            email.send_in_background(
                background, ctx.email, owner_email(ctx.settings, owner.email, link, reason)
            )
    return link


def owner_email(settings: Settings, to: str, link: Link, reason: str) -> email.Email:
    """The notice to the link's owner. `email.build` HTML-escapes every value, so a reason
    or an address containing markup cannot inject anything."""
    short = short_url_for(settings, link.domain.hostname, link.code)
    return email.build(
        "link_disabled", to, "One of your short links was disabled",
        [
            (f"A moderator disabled your short link {short} after an abuse report. "
             "It no longer redirects."),
            f"Reason: {reason}",
            "If you think this is a mistake, contact the operator of this service to appeal.",
        ],
    )


async def enable_link(ctx: AppContext, s: AsyncSession, link_id: int) -> Link | None:
    link = await _link(s, link_id)
    if link is None:
        return None
    link.disabled_at = None
    link.disabled_reason = None
    await s.commit()
    await resolve.cache_link(ctx, link)
    return link
