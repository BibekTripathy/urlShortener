from datetime import UTC, date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes; they are UTC."""
    return dt.replace(tzinfo=UTC) if dt is not None and dt.tzinfo is None else dt


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)  # stripped, lower
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # --- M8: account security ---------------------------------------------------------
    # All additive (nullable, or NOT NULL with a server default) because the M7 release keeps
    # running against the migrated table until it is promoted: its INSERTs name none of these.
    #
    # NULL = unverified: the one rule, no special case by date (migration 0007 backfills
    # existing users with `created_at`).
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Sessions issued before this moment are rejected (password change / reset logs out
    # every other device). Compared with the JWT `iat` at second resolution, so it is the
    # second layer: the same-second gap is closed by `session_gen`, which the same UPDATE bumps.
    password_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # "Log out everywhere" / 2FA enabled: sessions (and pending MFA logins) issued before this
    # moment are rejected, same second-floor rule as password_changed_at. NULL = never revoked.
    sessions_valid_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Session generation: bumped (in SQL) by all four revocation paths: "log out everywhere",
    # 2FA enable, password change and password reset. Session and pending-MFA cookies carry it
    # as `gen`; a mismatch is a 401. Unlike the `iat` comparison above it has no same-second gap.
    session_gen: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0
    )
    # Legacy, informational only: admin rights are decided live by `admins.is_admin`; nothing
    # writes or trusts this column (it stays because migrations are additive-only).
    is_admin: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Fernet token (crypto.encrypt_secret) of the TOTP seed. Pending until totp_enabled_at.
    totp_secret_enc: Mapped[str | None] = mapped_column(String(255), nullable=True)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Last accepted 30 s TOTP step: a code can be used once (replay guard).
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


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

    # --- M8: moderation ---------------------------------------------------------------
    # A moderator's decision. Deliberately NOT `flagged_at`: the daily threat rescan mirrors
    # the feeds and would clear a flag it did not set. Same cache bit though (see
    # service.cache_entry), and owners cannot change either column.
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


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


# --- M8 ---------------------------------------------------------------------------------


class ApiKey(Base):
    """A bearer credential for the link endpoints. Only a SHA-256 of the key is stored (the
    key has 256 bits of entropy, so there is nothing to brute-force); `prefix` is the
    non-secret part shown in the UI so users can tell their keys apart."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(16))  # not unique, display only
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # lookup key
    scopes: Mapped[str] = mapped_column(String(255))  # space-separated, sorted
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserToken(Base):
    """A single-use emailed token (kind `verify` or `reset`). Only its SHA-256 is stored."""

    __tablename__ = "user_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RecoveryCode(Base):
    """One of a user's ten 2FA recovery codes, stored as a SHA-256 of the normalised code."""

    __tablename__ = "recovery_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    code_hash: Mapped[str] = mapped_column(String(64))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Report(Base):
    """A public abuse report about a short link. No raw IP: `ip_hash` is a keyed hash of the
    reporter's network bucket, used only for the once-per-day dedupe below."""

    __tablename__ = "reports"
    __table_args__ = (
        # Race-safe "one report per reporter per link per day": the insert itself decides.
        UniqueConstraint("host", "code", "ip_hash", "report_day", name="uq_reports_dedupe"),
        Index("ix_reports_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # NULL when the code is unknown or the link was deleted (the report is still kept).
    link_id: Mapped[int | None] = mapped_column(
        ForeignKey("links.id", ondelete="SET NULL"), nullable=True, index=True
    )
    host: Mapped[str] = mapped_column(String(253))
    code: Mapped[str] = mapped_column(String(32))
    category: Mapped[str] = mapped_column(String(16))
    details: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    reporter_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    ip_hash: Mapped[str] = mapped_column(String(64))
    report_day: Mapped[date] = mapped_column(Date)  # UTC day
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
