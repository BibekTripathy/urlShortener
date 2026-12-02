import re
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator

from .auth import normalize_email

ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
RESERVED = {"api", "app", "docs", "redoc", "openapi.json", "healthz", "assets", "static", "favicon.ico"}


class LinkCreate(BaseModel):
    url: str = Field(min_length=1)
    alias: str | None = None
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)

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


class LinkOut(BaseModel):
    code: str
    short_url: str
    url: str
    clicks: int
    created_at: datetime
    expires_at: datetime | None


class LinkList(BaseModel):
    items: list[LinkOut]
    total: int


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
    id: int
    email: str
    created_at: datetime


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
