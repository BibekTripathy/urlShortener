import logging
import secrets
import string
from collections.abc import Collection
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from sqlalchemy import delete, func, literal_column, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from . import auth
from .cache import TOMBSTONE, CachedLink
from .models import Click, Domain, Link, User

if TYPE_CHECKING:  # context.py does not import this module, but keep the dependency one-way
    from .context import AppContext

log = logging.getLogger(__name__)
ALPHABET = string.ascii_letters + string.digits


class LinkError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        self.status, self.detail = status, detail


def new_code(length: int) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def validate_url(url: str, max_len: int, own_hosts: str | Collection[str]) -> None:
    """`own_hosts`: the primary host plus every verified custom domain (redirect loops)."""
    if len(url) > max_len:
        raise LinkError(422, f"url longer than {max_len} characters")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LinkError(422, "url must be an absolute http(s) URL")
    hosts = {own_hosts} if isinstance(own_hosts, str) else set(own_hosts)
    if parts.hostname.rstrip(".").lower() in {h.lower() for h in hosts}:
        raise LinkError(422, "cannot shorten links to this service")


def is_expired(expires_at: datetime | None) -> bool:
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:  # SQLite drops tzinfo
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at <= datetime.now(UTC)


async def create_link(
    s: AsyncSession,
    url: str,
    alias: str | None,
    expires_in_days: int | None,
    code_len: int,
    owner_id: int | None,
    domain_id: int,
    commit: bool = True,
    password: str | None = None,
    max_clicks: int | None = None,
) -> Link:
    """Insert a link inside a SAVEPOINT, so a taken code only undoes this insert.
    `commit=False` (bulk) leaves the outer transaction open for the caller to commit.
    A password is stored only as its Argon2 hash."""
    expires_at = datetime.now(UTC) + timedelta(days=expires_in_days) if expires_in_days else None
    password_hash = await auth.hash_password(password) if password else None
    attempts = 1 if alias else 5
    for _ in range(attempts):
        link = Link(
            code=alias or new_code(code_len),
            url=url,
            expires_at=expires_at,
            clicks=0,
            owner_id=owner_id,
            domain_id=domain_id,
            password_hash=password_hash,
            max_clicks=max_clicks,
            uses=0,
        )
        try:
            async with s.begin_nested():
                s.add(link)
        except IntegrityError:
            continue  # savepoint rolled back; earlier work in the transaction survives
        if commit:
            await s.commit()
        await s.refresh(link, ["domain"])
        return link
    if alias:
        raise LinkError(409, "alias already taken")
    raise LinkError(503, "could not allocate a code, try again")


async def resolve_link(
    s: AsyncSession, host: str, code: str, primary_id: int, primary_host: str
) -> Link | None:
    """The link a redirect for `host`/`code` serves, deleted ones included (for 410).
    Only the primary host and *verified* custom domains resolve."""
    q = select(Link).where(Link.code == code)
    if host == primary_host:
        q = q.where(Link.domain_id == primary_id)
    else:
        q = q.join(Link.domain).where(
            Domain.hostname == host, Domain.verified_at.is_not(None)
        )
    return (await s.execute(q)).unique().scalar_one_or_none()


async def owned_links(
    s: AsyncSession, owner_id: int, code: str, domain_id: int | None = None
) -> list[Link]:
    """The owner's live links with this code (one per domain at most)."""
    q = select(Link).where(
        Link.code == code, Link.owner_id == owner_id, Link.deleted_at.is_(None)
    )
    if domain_id is not None:
        q = q.where(Link.domain_id == domain_id)
    return list((await s.scalars(q.order_by(Link.id))).unique())


async def iter_links(s: AsyncSession, owner_id: int, batch: int = 500):
    """The owner's live links, oldest first, fetched in keyset pages (for exports)."""
    last = 0
    while True:
        rows = list(await s.scalars(
            select(Link)
            .where(Link.owner_id == owner_id, Link.deleted_at.is_(None), Link.id > last)
            .order_by(Link.id)
            .limit(batch)
        ))
        if not rows:
            return
        for link in rows:
            yield link
        last = rows[-1].id


async def update_link(s: AsyncSession, link: Link, changes: dict) -> Link:
    """Apply a validated PATCH. `changes` holds only the fields the client sent, so None
    means "remove" (password, max_clicks) or "never" (expires_at), never "unchanged"."""
    if "url" in changes and changes["url"] != link.url:
        # A NEW target was checked before we got here (threats hook), so the old flag no
        # longer describes this link; the next rescan re-flags it if the URL turns up.
        # Re-sending the same URL keeps the flag: the check may just have failed open.
        link.flagged_at = None
        link.flag_reason = None
        # Write both columns even if they look unchanged. We loaded the row before the
        # threat check (up to HTTP_TIMEOUT_SECONDS), and a rescan may have flagged the OLD
        # URL meanwhile. Without this the ORM sees None -> None, leaves the columns out of
        # the UPDATE, and the new, checked URL would stay flagged.
        flag_modified(link, "flagged_at")
        flag_modified(link, "flag_reason")
        # `disabled_at` / `disabled_reason` are deliberately NOT touched: a moderator's
        # decision is about the short link, so an owner can't undo it by editing the URL.
    for field in ("url", "expires_at", "max_clicks"):
        if field in changes:
            setattr(link, field, changes[field])
    if "password" in changes:
        password = changes["password"]
        link.password_hash = await auth.hash_password(password) if password else None
    await s.commit()
    return link


def cache_entry(link: Link) -> CachedLink:
    """What the redirect cache stores for a link (one place, so every writer agrees).

    `flagged` is true for a threat flag AND for a moderator's disable. They have separate
    columns (the daily rescan mirrors the feeds and would clear a flag it did not set), but
    the same cache bit: `f` means "not a plain link, hand it to Python" for the Go
    redirector, and Python then reads the database to pick the right page. No new key was
    added, so the Go reader needs no change (README "M8 rollout notes" has the caveat for
    old code sharing the cache)."""
    if link.deleted_at is not None:
        return TOMBSTONE
    return CachedLink(
        link.url,
        link.expires_at,
        link.id,
        flagged=link.flagged_at is not None or link.disabled_at is not None,
        protected=link.password_hash is not None,
        limited=link.max_clicks is not None,
    )


async def soft_delete_link(s: AsyncSession, link: Link) -> None:
    link.deleted_at = datetime.now(UTC)
    await s.commit()


async def list_links(
    s: AsyncSession, owner_id: int, limit: int, offset: int
) -> tuple[list[Link], int]:
    mine = (Link.owner_id == owner_id, Link.deleted_at.is_(None))
    total = await s.scalar(select(func.count()).select_from(Link).where(*mine))
    rows = await s.scalars(
        select(Link)
        .where(*mine)
        .order_by(Link.created_at.desc(), Link.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total or 0


async def get_user_by_email(s: AsyncSession, email: str) -> User | None:
    return (await s.execute(select(User).where(User.email == email))).scalar_one_or_none()


async def sync_admin_flag(ctx: "AppContext", s: AsyncSession, user: User) -> None:
    """Make `user.is_admin` match ADMIN_EMAILS (called at register and login). The env var
    is authoritative in both directions: dropping an address demotes that user at their next
    login (and at the next startup, see `sync_admins_at_startup`). Commits only on change."""
    # Anyone can register an address from ADMIN_EMAILS before its owner does, so where
    # verification is enforced the flag waits until the mailbox is proven.
    wanted = user.email in ctx.settings.admin_email_set and not (
        ctx.verification_required and user.email_verified_at is None
    )
    if user.is_admin != wanted:
        user.is_admin = wanted
        await s.commit()


async def sync_admins_at_startup(ctx: "AppContext") -> None:
    """Bring every user's `is_admin` in line with ADMIN_EMAILS: promote the listed, demote
    the rest. Only rows that change are written, so a normal start writes nothing."""
    emails = sorted(ctx.settings.admin_email_set)
    async with ctx.db.sessionmaker() as s:
        # Same rule as `sync_admin_flag`: listed AND (verified, where verification is on).
        listed = User.email.in_(emails) if emails else User.id.is_(None)
        if ctx.verification_required:
            listed = listed & User.email_verified_at.is_not(None)
        await s.execute(
            update(User).where(listed, User.is_admin.is_(False)).values(is_admin=True)
        )
        demote = User.is_admin.is_(True) & ~listed
        await s.execute(update(User).where(demote).values(is_admin=False))
        await s.commit()


async def create_user(s: AsyncSession, email: str, password_hash: str) -> User:
    user = User(email=email, password_hash=password_hash)
    s.add(user)
    try:
        await s.commit()
    except IntegrityError:
        await s.rollback()
        raise LinkError(409, "email already registered") from None
    return user


STATS_TOP_N = 10


async def link_stats(
    s: AsyncSession, link_id: int, days: int, today: date | None = None
) -> dict:
    """Aggregate a link's clicks over the last `days` UTC days with SQL GROUP BY.
    Works on SQLite and PostgreSQL. Bots are excluded (and counted separately)."""
    today = today or datetime.now(UTC).date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first, time.min, tzinfo=UTC)
    in_range = (Click.link_id == link_id, Click.ts >= start)
    human = (*in_range, Click.device != "bot")

    if s.bind.dialect.name == "postgresql":
        # Day boundaries in UTC whatever the session time zone. A literal (not a bind
        # parameter) so SELECT and GROUP BY render the identical expression.
        day = func.date(func.timezone(literal_column("'UTC'"), Click.ts))
    else:  # SQLite stores the UTC wall time as text; date() takes its day part
        day = func.date(Click.ts)

    per_day = {
        d if isinstance(d, str) else d.isoformat(): n
        for d, n in (await s.execute(
            select(day, func.count()).where(*human).group_by(day)
        )).all()
    }
    by_day = [
        {"date": (k := (first + timedelta(days=i)).isoformat()), "count": per_day.get(k, 0)}
        for i in range(days)
    ]

    async def breakdown(col, none_as: str | None = None) -> list[dict]:
        n = func.count().label("n")
        where = human if none_as else (*human, col.is_not(None))
        rows = await s.execute(
            select(col, n).where(*where).group_by(col).order_by(n.desc(), col).limit(STATS_TOP_N)
        )
        return [{"name": name if name is not None else none_as, "count": c} for name, c in rows]

    bots = await s.scalar(
        select(func.count()).select_from(Click).where(*in_range, Click.device == "bot")
    )
    return {
        "days": days,
        "total": sum(d["count"] for d in by_day),
        "bots": bots or 0,
        "by_day": by_day,
        "referrers": await breakdown(Click.referrer_host, "direct"),
        "devices": await breakdown(Click.device),
        "browsers": await breakdown(Click.browser),
        "os": await breakdown(Click.os),
        "sources": await breakdown(Click.source),
    }


# --- domains -----------------------------------------------------------------------------

async def ensure_primary_domain(sessionmaker: async_sessionmaker, host: str) -> int:
    """Make sure the primary host (from BASE_URL) has its default row (owner NULL, verified)
    and return its id. Migration 0005 seeds it from the settings seen at migration time; if
    BASE_URL differs now, the default row is renamed so existing links follow the primary
    host. Safe to run concurrently from several workers."""
    for _ in range(3):
        async with sessionmaker() as s:
            row = await s.scalar(select(Domain).where(Domain.hostname == host))
            if row is not None:
                if row.owner_id is not None:
                    raise RuntimeError(
                        f"BASE_URL host {host!r} is registered as a custom domain "
                        f"(domain id {row.id}); remove it before using it as the primary host"
                    )
                if row.verified_at is None:
                    row.verified_at = datetime.now(UTC)
                    await s.commit()
                return row.id
            default = await s.scalar(
                select(Domain).where(Domain.owner_id.is_(None)).order_by(Domain.id).limit(1)
            )
            if default is not None:
                log.warning("primary domain renamed from %s to %s (BASE_URL changed)",
                            default.hostname, host)
                default.hostname = host
                default.verified_at = default.verified_at or datetime.now(UTC)
            else:
                default = Domain(hostname=host, owner_id=None, verified_at=datetime.now(UTC))
                s.add(default)
            try:
                await s.commit()
                return default.id
            except IntegrityError:  # another worker got there first: read again
                await s.rollback()
    raise RuntimeError("could not set up the primary domain")


async def verified_hosts(s: AsyncSession) -> set[str]:
    rows = await s.scalars(select(Domain.hostname).where(Domain.verified_at.is_not(None)))
    return set(rows)


async def is_custom_host(s: AsyncSession, host: str) -> bool:
    """A host registered by a user (verified or not)."""
    return await s.scalar(
        select(Domain.id).where(Domain.hostname == host, Domain.owner_id.is_not(None))
    ) is not None


async def list_domains(s: AsyncSession, owner_id: int) -> list[Domain]:
    rows = await s.scalars(
        select(Domain).where(Domain.owner_id == owner_id).order_by(Domain.created_at, Domain.id)
    )
    return list(rows)


async def create_domain(s: AsyncSession, owner_id: int, hostname: str, token: str) -> Domain:
    domain = Domain(hostname=hostname, owner_id=owner_id, verification_token=token)
    s.add(domain)
    try:
        await s.commit()
    except IntegrityError:
        await s.rollback()
        raise LinkError(409, "domain already registered") from None
    return domain


async def live_link_count(s: AsyncSession, domain_id: int) -> int:
    return await s.scalar(
        select(func.count()).select_from(Link)
        .where(Link.domain_id == domain_id, Link.deleted_at.is_(None))
    ) or 0


async def delete_domain(s: AsyncSession, domain: Domain) -> int:
    """Hard-delete the domain with all its links (soft-deleted ones too) and their clicks.
    Returns the number of links removed."""
    link_ids = select(Link.id).where(Link.domain_id == domain.id)
    await s.execute(delete(Click).where(Click.link_id.in_(link_ids)))
    removed = (await s.execute(delete(Link).where(Link.domain_id == domain.id))).rowcount
    await s.delete(domain)
    await s.commit()
    return removed or 0
