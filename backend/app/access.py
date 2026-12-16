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
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, update

from . import apikeys, auth, observability, verification
from .config import API_KEY_LAST_USED_THROTTLE_SECONDS, Settings
from .context import Ctx, Session
from .models import ApiKey, User, as_utc, utcnow

SCOPES = ("links:read", "links:write", "stats:read")


@dataclass(frozen=True)
class Principal:
    user: User
    api_key: ApiKey | None = None  # None = a cookie session

    @property
    def rate_keys(self) -> list[str]:
        """The rate-limit buckets one limited call must pass. A cookie session spends the
        user's bucket. An API key call spends its own bucket (a runaway key is throttled on
        its own) AND the owner's: otherwise N keys would mean N times the budget, and N times
        the Safe Browsing quota spend."""
        user_bucket = f"user:{self.user.id}"
        if self.api_key is None:
            return [user_bucket]
        return [f"key:{self.api_key.id}", user_bucket]

    @property
    def via_key(self) -> bool:
        return self.api_key is not None


# --- session cookie ----------------------------------------------------------------------

def set_session_cookie(response: Response, user: User, settings: Settings) -> None:
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.create_token(
            user.id, settings.secret_key, settings.session_days, user.session_gen
        ),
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


def issued_before_revocation(user: User, iat: int) -> bool:
    """True when a session / pending-MFA cookie issued at `iat` was revoked: by a password
    change or reset, or by "log out everywhere" / enabling 2FA. `iat` has second resolution,
    so compare against the floor of the revocation time: the cookie re-issued by the very
    request that caused it carries the same second and must survive."""
    for moment in (user.password_changed_at, user.sessions_valid_after):
        moment = as_utc(moment)
        if moment is not None and iat < int(moment.timestamp()):
            return True
    return False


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
    claims = auth.decode_session(token, ctx.settings.secret_key)
    user = await s.get(User, claims[0]) if claims is not None else None
    if user is None:
        raise HTTPException(401, "not authenticated")
    assert claims is not None
    # `gen` must match exactly: it closes the same-second gap `iat` leaves (see session_gen).
    if claims[2] != user.session_gen or issued_before_revocation(user, claims[1]):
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

# `auto_error=False`: a missing header is not an error here (the cookie path may apply), and
# declaring the scheme as a dependency is what makes /docs show the lock on link routes only.
_bearer = HTTPBearer(
    auto_error=False, scheme_name="ApiKey", description="API key: shrt_<prefix>_<secret>"
)
_UNAUTHORIZED = {"WWW-Authenticate": "Bearer"}


async def _bearer_principal(
    token: str, scope: str, ctx: Ctx, s: Session, request: Request
) -> Principal:
    """Authenticate `Authorization: Bearer <key>`. No CSRF header: nothing attaches an API
    key to a request on its own, so a cross-site form can't forge one (unlike a cookie)."""
    digest = apikeys.parse(token)
    key = None
    if digest is not None:
        key = await s.scalar(select(ApiKey).where(ApiKey.key_hash == digest))
    now = utcnow()
    expires = as_utc(key.expires_at) if key is not None else None
    # One message for unknown / revoked / expired: don't tell a guesser which it was.
    if key is None or key.revoked_at is not None or (expires is not None and expires <= now):
        raise HTTPException(401, "invalid API key", headers=_UNAUTHORIZED)
    user = await s.get(User, key.user_id)
    if user is None:
        raise HTTPException(401, "invalid API key", headers=_UNAUTHORIZED)
    if not apikeys.has_scope(key.scopes, scope):
        raise HTTPException(403, f"API key lacks the {scope} scope")
    # Throttled `last_used_at`: the row is already loaded, so skip the write when the stored
    # value is fresh; the conditional UPDATE also keeps concurrent requests to one write.
    last = as_utc(key.last_used_at)
    throttle = timedelta(seconds=API_KEY_LAST_USED_THROTTLE_SECONDS)
    if last is None or now - last >= throttle:
        await s.execute(
            update(ApiKey)
            .where(
                ApiKey.id == key.id,
                ApiKey.last_used_at.is_(None) | (ApiKey.last_used_at <= now - throttle),
            )
            .values(last_used_at=now)
            .execution_options(synchronize_session=False)
        )
        await s.commit()
    observability.annotate(request, user_id=user.id, api_key_id=key.id)
    return Principal(user, key)


def require_link_scope(
    scope: str, *, verified: bool = False
) -> Callable[..., Awaitable[Principal]]:
    """Dependency factory for the link endpoints: `Depends(require_link_scope("links:read"))`.

    Accepts a session cookie (as `require_user`) OR `Authorization: Bearer shrt_...` holding
    `scope`. Both together is a 400: it is ambiguous which identity (and which budget) applies.
    An Authorization header with another scheme (e.g. Basic) is ignored. With `verified`,
    the email-verification policy applies to the key's owner too.
    """
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}")

    async def dependency(
        request: Request,
        ctx: Ctx,
        s: Session,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)] = None,
    ) -> Principal:
        has_cookie = bool(request.cookies.get(auth.COOKIE_NAME))
        if bearer is not None and has_cookie:
            raise HTTPException(400, "send either a session cookie or an API key, not both")
        if bearer is not None:
            principal = await _bearer_principal(bearer.credentials, scope, ctx, s, request)
        else:
            principal = await session_principal(request, ctx, s)
        if verified:
            verification.ensure_verified(ctx, principal)
        return principal

    return dependency


RequireUser = Annotated[Principal, Depends(require_user)]
RequireVerifiedUser = Annotated[Principal, Depends(require_verified_user)]
