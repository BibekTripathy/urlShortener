"""Registration, login, logout and "who am I": the core of the account API.

Moved verbatim out of main.py by the M8 foundation (same paths, status codes and messages);
the verification, reset and 2FA management routes live in routes_account.py.
"""

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from sqlalchemy import select

from . import account_emails, auth, email, service, tokens, totp
from .access import RequireUser, clear_session_cookie, set_session_cookie
from .config import VERIFY_TOKEN_TTL_SECONDS
from .context import Ctx, Session
from .models import User, as_utc
from .ratelimit import too_many_requests
from .schemas import (
    LoginIn,
    MeOut,
    MfaLoginIn,
    MfaRequiredOut,
    RegisterIn,
    UserOut,
    me_out,
    user_out,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


async def check_auth_rate(ctx: Ctx, endpoint: str, request: Request, email: str) -> None:
    # Both buckets are always charged, so neither can be probed independently.
    by_ip = await ctx.auth_limiter.allow(f"{endpoint}:ip:{ctx.client_ip(request)}")
    by_email = await ctx.auth_limiter.allow(f"{endpoint}:email:{email}")
    if not (by_ip and by_email):
        raise too_many_requests(ctx.auth_limiter, "too many attempts, try again later")


@router.post("/register", status_code=201, response_model=UserOut)
async def register(
    body: RegisterIn, request: Request, response: Response, ctx: Ctx, s: Session,
    background: BackgroundTasks,
):
    await check_auth_rate(ctx, "register", request, body.email)
    if await service.get_user_by_email(s, body.email) is not None:
        raise HTTPException(409, "email already registered")
    hashed = await auth.hash_password(body.password)
    try:
        user = await service.create_user(s, body.email, hashed)
    except service.LinkError as e:
        raise HTTPException(e.status, e.detail) from None
    # Sent even without a real sender (the console sender just logs): the flow stays the same.
    token = await tokens.issue(s, user.id, tokens.VERIFY, VERIFY_TOKEN_TTL_SECONDS)
    email.send_in_background(
        background, ctx.email, account_emails.verify_email(ctx.settings, user.email, token)
    )
    set_session_cookie(response, user, ctx.settings)
    return user_out(user)


@router.post("/login", response_model=UserOut | MfaRequiredOut)
async def login(body: LoginIn, request: Request, response: Response, ctx: Ctx, s: Session):
    await check_auth_rate(ctx, "login", request, body.email)
    user = await service.get_user_by_email(s, body.email)
    if user is None:
        await auth.verify_dummy(body.password)  # same cost as a real check
        ok = False
    else:
        verified_hash = user.password_hash
        ok = await auth.verify_password(verified_hash, body.password)
        # Argon2 is slow: a password reset may have landed while we were verifying the OLD
        # password, and a cookie issued now would carry `iat >= password_changed_at` and so
        # survive it. A column query (not `user.password_hash`, which is the cached row)
        # sees the current hash; if it moved, this login is stale: same answer as a wrong password.
        ok = ok and await s.scalar(
            select(User.password_hash).where(User.id == user.id)
        ) == verified_hash
    if not ok:
        raise HTTPException(401, "invalid email or password")
    if user.totp_enabled_at is not None:
        # Step one of two: the password alone must not open a session. The signed, short-lived
        # `shrt_mfa` cookie only proves "this browser just passed the password step".
        totp.set_mfa_cookie(response, user, ctx.settings)
        return MfaRequiredOut()
    set_session_cookie(response, user, ctx.settings)
    return user_out(user)


@router.post("/login/mfa", response_model=UserOut)
async def login_mfa(
    body: MfaLoginIn, request: Request, response: Response, ctx: Ctx, s: Session
):
    """Step two: a TOTP code or a recovery code, plus the `shrt_mfa` cookie from step one.
    No CSRF header is needed (like /login): there is no session yet, and the pending cookie
    alone can do nothing but finish a login that still needs the second factor."""
    # Charge the per-IP bucket before looking at the cookie, so cookie-less probing is limited.
    if not await ctx.auth_limiter.allow(f"mfa:ip:{ctx.client_ip(request)}"):
        raise too_many_requests(ctx.auth_limiter, "too many attempts, try again later")
    pending = totp.read_mfa_cookie(request, ctx.settings)
    user = await s.get(User, pending[0]) if pending else None
    changed = as_utc(user.password_changed_at) if user else None
    if (
        pending is None or user is None or user.totp_enabled_at is None
        # A password change/reset between the two steps cancels the half-finished login.
        or (changed is not None and pending[1] < int(changed.timestamp()))
    ):
        raise HTTPException(401, "login expired, start again")
    if not await ctx.auth_limiter.allow(f"mfa:user:{user.id}"):
        raise too_many_requests(ctx.auth_limiter, "too many attempts, try again later")
    if not await totp.check_second_factor(ctx.settings, s, user, body.code):
        raise HTTPException(401, "invalid code")
    totp.clear_mfa_cookie(response, ctx.settings)
    set_session_cookie(response, user, ctx.settings)
    return user_out(user)


@router.post("/logout", status_code=204)
async def logout(request: Request, ctx: Ctx) -> Response:
    if request.cookies.get(auth.COOKIE_NAME) and (
        request.headers.get(auth.CSRF_HEADER) != auth.CSRF_VALUE
    ):
        raise HTTPException(403, f"missing {auth.CSRF_HEADER} header")
    response = Response(status_code=204)
    clear_session_cookie(response, ctx.settings)
    return response


@router.get("/me", response_model=MeOut)
async def me(principal: RequireUser, ctx: Ctx) -> MeOut:
    return me_out(principal.user, ctx)
