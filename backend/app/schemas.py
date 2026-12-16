import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from .admins import is_admin
from .auth import normalize_email

if TYPE_CHECKING:
    from .context import AppContext
    from .models import User

def _reject_nul(v: str) -> str:
    # Postgres text columns refuse \x00 (a 500 from the driver), SQLite accepts it, so tests
    # alone would never notice. Rejecting it here makes it an ordinary 422 for every free-text
    # field that reaches the database.
    if "\x00" in v:
        raise ValueError("must not contain NUL characters")
    return v


NoNul = Annotated[str, AfterValidator(_reject_nul)]


ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
# Codes that would collide with a service path. `metrics` has an exact nginx location
# (like healthz / docs), so a link with that code would be unreachable in Docker.
RESERVED = {
    "api", "app", "docs", "redoc", "openapi.json", "healthz", "assets", "static",
    "favicon.ico", "metrics",
}

# Link passwords are a light gate for a shared link, not account credentials. The minimum
# was 4 and is 8 now; it is checked on NEW passwords only (create, PATCH, bulk), so older
# links may still have a 4-7 character one and unlock as before. The upper bound keeps
# Argon2 input (and the unlock form body) small.
LINK_PASSWORD_MIN, LINK_PASSWORD_MAX = 8, 128
MAX_CLICKS_LIMIT = 1_000_000


class LinkCreate(BaseModel):
    url: str = Field(min_length=1)
    alias: str | None = None
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)
    # A verified custom domain of yours; omitted = the primary host.
    domain_id: int | None = Field(default=None, ge=1)
    # Visitors must enter this before being redirected (stored as an Argon2 hash only).
    # Not stripped: spaces are legitimate password characters.
    password: str | None = Field(
        default=None, min_length=LINK_PASSWORD_MIN, max_length=LINK_PASSWORD_MAX
    )
    # The link stops redirecting (410) after this many uses; omitted = unlimited.
    max_clicks: int | None = Field(default=None, ge=1, le=MAX_CLICKS_LIMIT)

    @field_validator("url")
    @classmethod
    def strip_url(cls, v: str) -> str:
        return v.strip()

    @field_validator("alias")
    @classmethod
    def check_alias(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        if not ALIAS_RE.fullmatch(v):
            raise ValueError("alias must be 3-32 chars: letters, digits, '-' or '_'")
        if v.lower() in RESERVED:
            raise ValueError("alias is reserved")
        return v


MAX_EXPIRY_DAYS = 3650


class LinkUpdate(BaseModel):
    """PATCH body. Omitted fields stay unchanged; `expires_at: null` means never expires,
    `password: null` removes the password and `max_clicks: null` removes the limit.
    The code is immutable, so unknown fields (e.g. `code`) are rejected."""

    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(default=None, min_length=1)
    expires_at: datetime | None = None
    password: str | None = Field(
        default=None, min_length=LINK_PASSWORD_MIN, max_length=LINK_PASSWORD_MAX
    )
    max_clicks: int | None = Field(default=None, ge=1, le=MAX_CLICKS_LIMIT)

    @field_validator("url")
    @classmethod
    def strip_url(cls, v: str | None) -> str | None:
        return v.strip() if isinstance(v, str) else v

    @field_validator("expires_at")
    @classmethod
    def check_expiry(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return None
        if v.tzinfo is None:  # naive timestamps are taken as UTC
            v = v.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        if v <= now:
            raise ValueError("expires_at must be in the future")
        if v > now + timedelta(days=MAX_EXPIRY_DAYS):
            raise ValueError(f"expires_at must be within {MAX_EXPIRY_DAYS} days")
        return v.astimezone(UTC)

    @model_validator(mode="after")
    def check_fields(self) -> "LinkUpdate":
        if not self.model_fields_set:
            raise ValueError(
                "nothing to update: send url, expires_at, password and/or max_clicks"
            )
        if "url" in self.model_fields_set and self.url is None:
            raise ValueError("url cannot be null")
        return self


class LinkOut(BaseModel):
    code: str
    domain_id: int
    domain: str  # hostname the short URL lives on
    short_url: str
    url: str
    clicks: int
    created_at: datetime
    expires_at: datetime | None
    # M7. Never the hash itself: only whether a password is set.
    has_password: bool = False
    max_clicks: int | None = None
    uses: int = 0  # redirects reserved against max_clicks
    flagged: bool = False  # target URL is on a threat feed: redirects are disabled
    flag_reason: str | None = None  # e.g. "URLhaus: malware_download"
    # M8. A moderator disabled this link; owners cannot undo it. `flagged` stays threat-only.
    disabled: bool = False
    disabled_reason: str | None = None


class LinkList(BaseModel):
    items: list[LinkOut]
    total: int


BULK_MAX = 100


class BulkCreate(BaseModel):
    """Items are validated one by one (as `LinkCreate`) so a bad item fails alone."""

    items: list[dict[str, Any]] = Field(min_length=1, max_length=BULK_MAX)


class BulkError(BaseModel):
    status: int  # what the single-create endpoint would have answered
    detail: str


class BulkResult(BaseModel):
    index: int  # position in the request
    ok: bool
    link: LinkOut | None = None
    error: BulkError | None = None


class BulkOut(BaseModel):
    results: list[BulkResult]  # in input order
    created: int
    failed: int


class _Credentials(BaseModel):
    email: EmailStr

    @field_validator("email", mode="before")
    @classmethod
    def strip_email(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("email")
    @classmethod
    def lower_email(cls, v: str) -> str:
        return normalize_email(v)


class RegisterIn(_Credentials):
    password: str = Field(min_length=8, max_length=128)


class LoginIn(_Credentials):
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    """What register and login return. Its shape is a stable contract (tests pin the keys),
    so account-state flags are NOT added here: they live on `MeOut` (GET /auth/me)."""

    id: int
    email: str
    created_at: datetime


class MeOut(UserOut):
    """GET /auth/me: the user plus account state, which the SPA reads on load.
    `verification_required` is a deployment fact (is a real mail sender configured), so the
    "verify your email" banner shows only where verification can happen."""

    email_verified: bool = False
    totp_enabled: bool = False
    is_admin: bool = False
    verification_required: bool = False


def user_out(user: "User") -> UserOut:
    return UserOut(id=user.id, email=user.email, created_at=user.created_at)


def me_out(user: "User", ctx: "AppContext") -> MeOut:
    return MeOut(
        id=user.id,
        email=user.email,
        created_at=user.created_at,
        email_verified=user.email_verified_at is not None,
        totp_enabled=user.totp_enabled_at is not None,
        is_admin=is_admin(ctx, user),
        verification_required=ctx.verification_required,
    )


class DayCount(BaseModel):
    date: str  # YYYY-MM-DD (UTC)
    count: int


class Bucket(BaseModel):
    name: str
    count: int


class LinkStats(BaseModel):
    """Human clicks in the last `days` UTC days (today included). Bots are excluded from
    every figure and reported separately in `bots`."""

    code: str
    days: int
    total: int
    bots: int
    by_day: list[DayCount]
    referrers: list[Bucket]
    devices: list[Bucket]
    browsers: list[Bucket]
    os: list[Bucket]
    sources: list[Bucket]


class DomainCreate(BaseModel):
    hostname: str = Field(min_length=1, max_length=300)


class DomainOut(BaseModel):
    """A custom domain plus the DNS records that verify it."""

    id: int
    hostname: str
    verified: bool
    verified_at: datetime | None
    created_at: datetime
    txt_name: str  # TXT record name: _shrt-verify.<hostname>
    txt_value: str  # ... whose value must be this token
    cname_target: str  # the hostname must be a CNAME to this host


class PrimaryDomain(BaseModel):
    id: int
    hostname: str


class DomainList(BaseModel):
    primary: PrimaryDomain
    items: list[DomainOut]


# Request/response models added by the M8 feature agents. One banner each, so parallel
# branches append in their own region and merge without touching each other's lines.

# ---- M8 A ----

class MfaRequiredOut(BaseModel):
    """Login step one for an account with 2FA: no session yet, finish at /auth/login/mfa."""

    mfa_required: bool = True


class MfaLoginIn(BaseModel):
    code: str = Field(min_length=6, max_length=32)  # 6 digits, or a recovery code


class VerifyEmailIn(BaseModel):
    token: str = Field(min_length=1, max_length=256)


class ForgotPasswordIn(_Credentials):
    """Only the (normalised, validated) email."""


class ResetPasswordIn(BaseModel):
    token: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=8, max_length=128)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class TotpSetupOut(BaseModel):
    secret: str  # for manual entry when the QR cannot be scanned
    otpauth_uri: str
    qr_data_uri: str


class TotpEnableIn(BaseModel):
    code: str = Field(min_length=6, max_length=6)


class TotpEnableOut(BaseModel):
    recovery_codes: list[str]  # shown once


class TotpDisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=6, max_length=32)  # TOTP or recovery code


# ---- M8 B ----

class ApiKeyCreate(BaseModel):
    """Create-key body. `Literal` scopes make an unknown scope a 422 for free; the key never
    gets more than the three link scopes (keys can't manage keys, domains or the account)."""

    name: NoNul = Field(min_length=1, max_length=100)
    scopes: list[Literal["links:read", "links:write", "stats:read"]] = Field(min_length=1)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name must not be blank")
        return v


class ApiKeyOut(BaseModel):
    """A key as listed: never the secret or its hash, only the public prefix."""

    id: int
    name: str
    prefix: str
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreated(ApiKeyOut):
    """The create response: the only time the full key is ever returned."""

    key: str

# ---- M8 D ----

REPORT_DETAILS_MAX = 1000
DISABLE_REASON_MAX = 255


class ReportIn(BaseModel):
    """POST /reports. `website` is the honeypot: a hidden form field no human fills."""

    short_url: NoNul = Field(max_length=2048)
    category: str = Field(pattern=r"^(phishing|malware|spam|illegal|other)$")
    details: NoNul = Field("", max_length=REPORT_DETAILS_MAX)
    reporter_email: EmailStr | None = None
    website: str = ""

    @field_validator("reporter_email", mode="before")
    @classmethod
    def _blank_email_is_none(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v


class ReportGroupOut(BaseModel):
    host: str
    code: str
    link_id: int | None
    short_url: str
    url_host: str | None  # destination host only: the full URL may itself be malicious
    owner_email: str | None
    count: int
    categories: dict[str, int]
    first_at: datetime
    last_at: datetime
    disabled: bool
    sample_details: list[str]


class ReportGroupsOut(BaseModel):
    groups: list[ReportGroupOut]
    next_cursor: str | None = None


class ReportItemOut(BaseModel):
    id: int
    category: str
    details: str
    reporter_email: str | None
    created_at: datetime
    status: str


class ReportLinkOut(BaseModel):
    id: int
    short_url: str
    url: str
    owner_email: str | None
    disabled: bool
    disabled_reason: str | None
    disabled_at: datetime | None
    flagged: bool


class ReportDetailOut(BaseModel):
    reports: list[ReportItemOut]
    link: ReportLinkOut | None


class DismissIn(BaseModel):
    host: NoNul = Field(max_length=253)
    code: NoNul = Field(max_length=32)


class DisableIn(BaseModel):
    reason: NoNul = Field(min_length=1, max_length=DISABLE_REASON_MAX)

    @field_validator("reason")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("a reason is required")
        return v
