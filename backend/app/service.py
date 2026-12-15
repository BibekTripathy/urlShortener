import ipaddress
import logging
import re
import secrets
import string
import stringprep
import unicodedata
from collections.abc import Collection
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import unquote, urlsplit

import idna
from sqlalchemy import delete, func, literal_column, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from . import auth
from .cache import TOMBSTONE, CachedLink
from .models import Click, Domain, Link, User, as_utc

log = logging.getLogger(__name__)
ALPHABET = string.ascii_letters + string.digits


class LinkError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        self.status, self.detail = status, detail


def new_code(length: int) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


_NUMERIC_LABEL = re.compile(r"^(?:0[xX][0-9a-fA-F]*|[0-9]+)$")


def _ipv4_part(label: str) -> int | None:
    """One WHATWG IPv4 part: 0x.. hex, 0.. octal, otherwise decimal; None if invalid."""
    try:
        if label[:2] in ("0x", "0X"):
            return int(label[2:] or "0", 16)
        if len(label) > 1 and label[0] == "0":
            return int(label, 8)
        return int(label, 10)
    except ValueError:  # e.g. "08" is not valid octal
        return None


def parse_ipv4_whatwg(host: str) -> ipaddress.IPv4Address | None | bool:
    """Parse `host` the way browsers do (WHATWG URL "IPv4 parser").

    Returns False when the host is not IPv4-shaped (its last dot-separated part, ignoring one
    trailing dot, is not numeric: an ordinary name), None when it is IPv4-shaped but invalid
    (browsers refuse such a URL), else the address. 1-4 parts, each decimal, 0x-hex or
    0-octal; the last part fills all remaining bytes, so `2130706433`, `0x7f.1`,
    `0177.0.0.1` and `127.1` are all 127.0.0.1."""
    labels = host.split(".")
    if labels[-1] == "" and len(labels) > 1:
        labels.pop()
    if not _NUMERIC_LABEL.match(labels[-1]):
        return False
    if len(labels) > 4:
        return None
    nums = [_ipv4_part(label) for label in labels]
    if any(n is None for n in nums):
        return None
    *head, last = nums
    assert last is not None
    if any(n > 255 for n in head if n is not None) or last >= 256 ** (5 - len(nums)):
        return None
    value = last
    for i, n in enumerate(head):
        assert n is not None
        value += n * 256 ** (3 - i)
    return ipaddress.IPv4Address(value)


# The ONE list of address ranges refused as link targets. Written out (not `is_private`, which
# changes between Python minor versions) and kept identical to LOCAL_V4 / LOCAL_V6 in
# frontend/src/bulk.ts; testdata/target_url_vectors.json pins every range edge for both sides.
LOCAL_V4 = tuple(ipaddress.IPv4Network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "240.0.0.0/4",
))
LOCAL_V6 = tuple(ipaddress.IPv6Network(n) for n in (
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "2001:db8::/32", "2002::/16", "100::/64",
    "64:ff9b:1::/48",
))
# IPv6 prefixes that carry an IPv4 address in their last 32 bits: classify that address instead.
EMBEDS_V4 = tuple(ipaddress.IPv6Network(n) for n in (
    "::/96", "::ffff:0:0/96", "::ffff:0:0:0/96", "64:ff9b::/96",
))


def _is_local_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in n for n in LOCAL_V4)
    if any(ip in n for n in LOCAL_V6):
        return True
    if any(ip in n for n in EMBEDS_V4):  # ::127.0.0.1, ::ffff:127.0.0.1, 64:ff9b::7f00:1, ...
        return _is_local_ip(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return False


def _ignorable(c: str) -> bool:
    """Code points UTS46 (browsers, Node) deletes from a host: all format characters (Cf, which
    includes U+00AD, U+200B-200D, U+2060-2064, U+FEFF, U+1BCA0-1BCA3), the combining grapheme
    joiner and the Mongolian/variation selectors (Mn, so not Cf), and the old RFC 3454 B.1."""
    return (unicodedata.category(c) == "Cf" or stringprep.in_table_b1(c) or c == "\u034f"
            or "\u180b" <= c <= "\u180f" or "\ufe00" <= c <= "\ufe0f"
            or "\U000e0100" <= c <= "\U000e01ef")


def _map_host(hostname: str) -> str:
    """The host as a browser sees it (no DNS): percent-decoded, ignorable code points deleted
    (`local\u00adhost` is localhost), NFKC + casefold, ideographic dots as dots, no trailing dot.
    Only used for checks; the stored URL is never rewritten."""
    host = "".join(c for c in unquote(hostname) if not _ignorable(c))
    host = unicodedata.normalize("NFKC", host).casefold()
    for dot in "\u3002\uff0e\uff61":
        host = host.replace(dot, ".")
    return host.rstrip(".")


def _idna_form(host: str) -> str:
    """A host as a browser resolves it (UTS46, non-transitional), as lower-case ASCII, for
    comparing with own hosts: `bücher.example` and `xn--bcher-kva.example` are one host, but
    `straße.example` is not `strasse.example`. Falls back to `_map_host` when it cannot encode."""
    cleaned = "".join(c for c in unquote(host) if not _ignorable(c))
    for dot in "\u3002\uff0e\uff61":
        cleaned = cleaned.replace(dot, ".")
    try:
        return idna.encode(cleaned.rstrip("."), uts46=True, transitional=False).decode("ascii").lower()
    except (idna.IDNAError, UnicodeError):
        return _map_host(host)


def _check_target_host(raw_netloc: str, hostname: str) -> None:
    """Reject deceptive (userinfo) and local/private link targets; no DNS lookups."""
    # `\` is treated as `/` by browsers for http(s), so `https://paypal.com\@evil.example`
    # goes to paypal.com there while urlsplit sees host evil.example: refuse both characters.
    if "@" in raw_netloc:
        raise LinkError(422, "url must not contain a username or password")
    if "\\" in raw_netloc:
        raise LinkError(422, "url must be an absolute http(s) URL")
    host = _map_host(hostname)
    local = LinkError(422, "url must not point to a local or private address")
    if host == "localhost" or host.endswith(".localhost"):
        raise local
    if ":" in host:  # IPv6 literal (urlsplit already stripped the brackets)
        try:
            ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None | bool = ipaddress.IPv6Address(
                host.split("%")[0])
        except ValueError:
            raise LinkError(422, "url must be an absolute http(s) URL") from None
    else:
        ip = parse_ipv4_whatwg(host)
    if ip is None:
        raise LinkError(422, "url must be an absolute http(s) URL")
    if ip is not False and _is_local_ip(ip):  # type: ignore[arg-type]
        raise local


def validate_url(url: str, max_len: int, own_hosts: str | Collection[str]) -> None:
    """`own_hosts`: the primary host plus every verified custom domain (redirect loops)."""
    if len(url) > max_len:
        raise LinkError(422, f"url longer than {max_len} characters")
    try:  # urlsplit and .hostname raise ValueError for malformed brackets (`http://[::1`)
        parts = urlsplit(url)
        hostname, username, password = parts.hostname, parts.username, parts.password
        _ = parts.port  # ValueError for a non-numeric or out-of-range port; browsers refuse those
    except ValueError:
        raise LinkError(422, "url must be an absolute http(s) URL") from None
    if parts.scheme not in ("http", "https") or not hostname:
        raise LinkError(422, "url must be an absolute http(s) URL")
    if "[" in parts.netloc:  # a bracketed host must be a plain IPv6 literal (no IPvFuture, no zone)
        try:
            if "%" in hostname:
                raise ValueError
            ipaddress.IPv6Address(hostname)
        except ValueError:
            raise LinkError(422, "url must be an absolute http(s) URL") from None
    hosts = {own_hosts} if isinstance(own_hosts, str) else set(own_hosts)
    if _idna_form(hostname) in {_idna_form(h) for h in hosts}:
        raise LinkError(422, "cannot shorten links to this service")
    if username is not None or password is not None:
        raise LinkError(422, "url must not contain a username or password")
    _check_target_host(parts.netloc, hostname)


def is_expired(expires_at: datetime | None) -> bool:
    if expires_at is None:
        return False
    return as_utc(expires_at) <= datetime.now(UTC)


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
