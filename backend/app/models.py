from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)  # stripped, lower
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Later (email verification): email_verified_at: DateTime | None


class Domain(Base):
    """A hostname that serves short links. The primary (BASE_URL) host is the row with
    owner_id NULL; every other row is a user's custom domain, usable once verified."""

    __tablename__ = "domains"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hostname: Mapped[str] = mapped_column(String(253), unique=True, index=True)  # lowercase
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Value the owner publishes as TXT `_shrt-verify.<hostname>`; NULL for the primary host.
    verification_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Link(Base):
    __tablename__ = "links"
    # A code is unique per domain: the same code can live on two hosts.
    __table_args__ = (UniqueConstraint("domain_id", "code", name="uq_links_domain_id_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), index=True)
    url: Mapped[str] = mapped_column(Text)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # NULL for v0.1 links created before accounts: they redirect, but nobody owns them.
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), nullable=True, index=True
    )
    # Soft delete: the row (and so the code) stays reserved; redirects return 410.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    domain_id: Mapped[int] = mapped_column(ForeignKey("domains.id"))
    # Always loaded with the link: short URLs and cache keys need the hostname.
    domain: Mapped[Domain] = relationship(lazy="joined")

    # --- M7: access control and threat flags ------------------------------------------
    # All additive (nullable, or NOT NULL with a server default): the previous release keeps
    # working against the migrated table while a deploy rolls out, because it never names
    # these columns and Postgres fills `uses` with 0 on its INSERTs.
    #
    # Argon2 hash of the link's password; NULL = no password. Visitors must unlock first.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Redirect budget; NULL = unlimited. `uses` counts redirects reserved against it (an
    # atomic conditional UPDATE, so concurrent visitors can never overshoot the limit).
    max_clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uses: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # Set while the target URL is on a threat feed (as of the last scan); the redirect then
    # serves a "link disabled" page. Cleared by a rescan that no longer matches, or by
    # editing the URL to one that passes the check.
    flagged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    flag_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


class Click(Base):
    """One redirect. No IP and no raw user agent: only coarse buckets (see useragent.py)."""

    __tablename__ = "clicks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    link_id: Mapped[int] = mapped_column(
        ForeignKey("links.id", ondelete="CASCADE"), index=True
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    referrer_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    device: Mapped[str] = mapped_column(String(16))
    browser: Mapped[str] = mapped_column(String(32))
    os: Mapped[str] = mapped_column(String(32))
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ThreatUrl(Base):
    """One known-malicious URL from a threat feed (URLhaus), as of the last refresh.

    Only a hash of the *normalized* URL is stored (see threats.normalize_url): lookups are
    an indexed equality match, and every spelling of the same URL maps to one row."""

    __tablename__ = "threat_urls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # sha256 hex
    source: Mapped[str] = mapped_column(String(32))  # e.g. "urlhaus"
    threat: Mapped[str] = mapped_column(String(64))  # e.g. "malware_download"
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
