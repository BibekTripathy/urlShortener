"""Who is calling, and what may they do: the one place routes get their authenticated user.

Two kinds of credential exist, and they must never be mixed up:
- the session cookie (browser): protected against CSRF by a custom header on every mutating
  method, because browsers attach cookies to cross-site requests on their own;
- an API key (`Authorization: Bearer ...`, added by agent B): no CSRF header needed, because
  nothing attaches it ambiently, but limited to the link endpoints and to its scopes.

Every route asks for a `Principal` (the user, plus the API key when one was used) through one
of the dependencies below. Cookie-only routes (account, keys, domains, admin) use
`RequireUser` / `RequireVerifiedUser` and never even read `Authorization`. Link routes use
`require_link_scope(scope)`, whose signature is frozen: agent B changes only its body.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response

from . import auth, observability, verification
from .config import Settings
from .context import Ctx, Session
from .models import ApiKey, User, as_utc

SCOPES = ("links:read", "links:write", "stats:read")


@dataclass(frozen=True)
class Principal:
    user: User
    api_key: ApiKey | None = None  # None = a cookie session

    @property
    def rate_key(self) -> str:
        """The rate-limit bucket: one budget per API key, so a leaked or runaway key cannot
        starve the owner's browser session (and vice versa)."""
        return f"key:{self.api_key.id}" if self.api_key is not None else f"user:{self.user.id}"

    @property
    def via_key(self) -> bool:
        return self.api_key is not None


# --- session cookie ----------------------------------------------------------------------

def set_session_cookie(response: Response, user: User, settings: Settings) -> None:
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.create_token(user.id, settings.secret_key, settings.session_days),
        max_age=settings.session_days * 86400,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        auth.COOKIE_NAME, path="/", httponly=True, samesite="lax", secure=settings.cookie_secure
    )


async def session_principal(request: Request, ctx: Ctx, s: Session) -> Principal:
    """The cookie path: 401 without a cookie, 403 without the CSRF header on a mutating
    method, 401 for a bad / expired / superseded token or an unknown user."""
    token = request.cookies.get(auth.COOKIE_NAME)
    if not token:
        raise HTTPException(401, "not authenticated")
    # CSRF: a cross-site form can't set custom headers, so require one on mutations.
    if request.method in auth.MUTATING and (
        request.headers.get(auth.CSRF_HEADER) != auth.CSRF_VALUE
    ):
        raise HTTPException(403, f"missing {auth.CSRF_HEADER} header")
    claims = auth.decode_claims(token, ctx.settings.secret_key)
    user = await s.get(User, claims[0]) if claims is not None else None
    if user is None:
        raise HTTPException(401, "not authenticated")
    assert claims is not None
    changed = as_utc(user.password_changed_at)
    # A password change or reset logs out every session issued before it. `iat` has second
    # resolution, so compare against the floor of the change time: the cookie re-issued by
    # the very request that changed the password carries the same second and must survive.
    if changed is not None and claims[1] < int(changed.timestamp()):
        raise HTTPException(401, "not authenticated")
    observability.annotate(request, user_id=user.id)
    return Principal(user)


async def require_user(request: Request, ctx: Ctx, s: Session) -> Principal:
    """Cookie sessions only. Never reads `Authorization`, so an API key is a plain 401 here."""
    return await session_principal(request, ctx, s)


async def require_verified_user(request: Request, ctx: Ctx, s: Session) -> Principal:
    """`require_user` plus the email-verification policy (verification.ensure_verified)."""
    principal = await session_principal(request, ctx, s)
    verification.ensure_verified(ctx, principal)
    return principal


# --- link endpoints: agent B edits ONLY `require_link_scope` below (and adds bearer helpers) ---

def require_link_scope(
    scope: str, *, verified: bool = False
) -> Callable[..., Awaitable[Principal]]:
    """Dependency factory for the link endpoints: `Depends(require_link_scope("links:read"))`.

    FOUNDATION BEHAVIOUR: identical to `require_user` (plus `ensure_verified` when
    `verified`). Agent B replaces the body so that it also accepts `Authorization: Bearer`:
    cookie + Bearer together is a 400, a Bearer key needs `scope` (else 403) and no CSRF
    header, and `observability.annotate(request, api_key_id=...)` is called. The signature
    (`scope`, keyword-only `verified`, returns an async dependency yielding a `Principal`)
    is what main.py and the tests rely on: keep it.
    """
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}")

    async def dependency(request: Request, ctx: Ctx, s: Session) -> Principal:
        principal = await session_principal(request, ctx, s)
        if verified:
            verification.ensure_verified(ctx, principal)
        return principal

    return dependency


RequireUser = Annotated[Principal, Depends(require_user)]
RequireVerifiedUser = Annotated[Principal, Depends(require_verified_user)]
