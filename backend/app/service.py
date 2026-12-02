import secrets
import string
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, literal_column, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Click, Link, User

ALPHABET = string.ascii_letters + string.digits


class LinkError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        self.status, self.detail = status, detail


def new_code(length: int) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def validate_url(url: str, max_len: int, own_host: str) -> None:
    if len(url) > max_len:
        raise LinkError(422, f"url longer than {max_len} characters")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LinkError(422, "url must be an absolute http(s) URL")
    if parts.hostname.lower() == own_host.lower():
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
    owner_id: int | None = None,
) -> Link:
    expires_at = datetime.now(UTC) + timedelta(days=expires_in_days) if expires_in_days else None
    attempts = 1 if alias else 5
    for _ in range(attempts):
        link = Link(
            code=alias or new_code(code_len),
            url=url,
            expires_at=expires_at,
            clicks=0,
            owner_id=owner_id,
        )
        s.add(link)
        try:
            await s.commit()
            return link
        except IntegrityError:
            await s.rollback()
    if alias:
        raise LinkError(409, "alias already taken")
    raise LinkError(503, "could not allocate a code, try again")


async def get_link(s: AsyncSession, code: str) -> Link | None:
    """Any link with this code, deleted ones included (the redirect needs those for 410)."""
    return (await s.execute(select(Link).where(Link.code == code))).scalar_one_or_none()


async def update_link(s: AsyncSession, link: Link, changes: dict) -> Link:
    for field in ("url", "expires_at"):
        if field in changes:
            setattr(link, field, changes[field])
    await s.commit()
    return link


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
