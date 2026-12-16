"""Account security routes: email verification, password reset and change, 2FA management.

Mounted under the same `/api/v1/auth` prefix as routes_auth.py (two routers, one URL space).
Enumeration policy: nothing here reveals whether an email address has an account. Forgot-
password answers 202 always and does all its work after the response; verify and reset use
one error message for unknown, used and expired tokens.
"""

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from . import account_emails, auth, crypto, email, observability, service, tokens, totp
from .access import RequireUser, set_session_cookie
from .config import RESET_TOKEN_TTL_SECONDS
from .context import AppContext, Ctx, Session
from .models import RecoveryCode, User
from .ratelimit import charge_all
from .schemas import (
    ChangePasswordIn,
    ForgotPasswordIn,
    ResetPasswordIn,
    TotpDisableIn,
    TotpEnableIn,
    TotpEnableOut,
    TotpSetupOut,
    UserOut,
    VerifyEmailIn,
    user_out,
)

router = APIRouter(prefix="/api/v1/auth", tags=["account"])
log = logging.getLogger("shrt.account")

BAD_LINK = "invalid or expired link"


# --- email verification --------------------------------------------------------------------

@router.post("/verify-email")
async def verify_email(body: VerifyEmailIn, ctx: Ctx, s: Session) -> dict[str, bool]:
    """POST only, on purpose: the emailed link opens the SPA, which posts the token. A GET
    that consumed it would be triggered by mail scanners and link previews."""
    user_id = await tokens.consume(s, body.token, tokens.VERIFY)
    if user_id is None:
        raise HTTPException(400, BAD_LINK)
    await s.execute(
        update(User).where(User.id == user_id, User.email_verified_at.is_(None))
        .values(email_verified_at=datetime.now(UTC))
    )
    await s.commit()
    return {"verified": True}


@router.post("/resend-verification", status_code=202)
async def resend_verification(
    principal: RequireUser, request: Request, ctx: Ctx, s: Session,
    background: BackgroundTasks,
) -> dict:
    user = principal.user
    await charge_all(
        ctx.email_limiter, f"resend:user:{user.id}", f"resend:ip:{ctx.client_ip(request)}"
    )
    if user.email_verified_at is None:  # already verified: same 202, nothing to send
        await account_emails.send_verification(ctx, s, background, user)
    return {}


# --- password reset ------------------------------------------------------------------------

async def _send_reset(ctx: AppContext, address: str) -> None:
    """Runs after the 202 is sent. Lookup, token and mail happen only here, so the response
    is identical (and equally fast) whether or not the address has an account."""
    try:
        async with ctx.db.sessionmaker() as s:
            user = await service.get_user_by_email(s, address)
            if user is None:
                return
            token = await tokens.issue(s, user.id, tokens.RESET, RESET_TOKEN_TTL_SECONDS)
            msg = account_emails.reset_email(ctx.settings, user.email, token)
        await ctx.email.send(msg)
    except Exception as exc:  # noqa: BLE001 - a background failure must never surface
        log.warning("password reset email failed error=%s", type(exc).__name__)
        observability.email_failed("reset")


@router.post("/forgot-password", status_code=202)
async def forgot_password(
    body: ForgotPasswordIn, request: Request, ctx: Ctx, background: BackgroundTasks
) -> dict:
    await charge_all(
        ctx.email_limiter, f"forgot:ip:{ctx.client_ip(request)}", f"forgot:email:{body.email}"
    )
    background.add_task(_send_reset, ctx, body.email)
    return {}


async def _set_password(s: AsyncSession, user: User, new_password: str, **extra: object) -> None:
    """Store the new hash, stamp `password_changed_at` and bump `session_gen` in ONE UPDATE:
    access.session_principal then rejects every session cookie issued before this moment
    (global logout), including one minted in the same second, which the whole-second iat
    floor alone cannot tell apart. The bump is SQL (atomic, no lost update); the row is
    refreshed afterwards because the Core UPDATE leaves the identity-mapped object stale."""
    await s.execute(
        update(User).where(User.id == user.id).values(
            password_hash=await auth.hash_password(new_password),
            password_changed_at=datetime.now(UTC),
            session_gen=User.session_gen + 1,
            **extra,
        )
    )
    await s.refresh(user)


@router.post("/reset-password", status_code=204)
async def reset_password(
    body: ResetPasswordIn, request: Request, ctx: Ctx, s: Session, background: BackgroundTasks
) -> Response:
    user_id = await tokens.consume(s, body.token, tokens.RESET)
    user = await s.get(User, user_id) if user_id is not None else None
    if user is None:
        raise HTTPException(400, BAD_LINK)
    # An unverified mailbox is marked verified in the same UPDATE: it just proved itself.
    verified = {} if user.email_verified_at is not None else {"email_verified_at": datetime.now(UTC)}
    await _set_password(s, user, body.password, **verified)
    await tokens.retire_all(s, user.id, tokens.RESET)
    await s.commit()
    email.send_in_background(background, ctx.email, account_emails.password_changed_email(user.email))
    # Deliberately no login and no 2FA bypass: the user logs in normally afterwards.
    return Response(status_code=204)


@router.post("/change-password", response_model=UserOut)
async def change_password(
    body: ChangePasswordIn, principal: RequireUser, response: Response, ctx: Ctx, s: Session,
    background: BackgroundTasks,
) -> UserOut:
    user = principal.user
    await charge_all(ctx.auth_limiter, f"pwchange:user:{user.id}")
    if not await auth.verify_password(user.password_hash, body.current_password):
        # 403, not 401: the SPA treats any 401 as "session expired" and logs out.
        raise HTTPException(403, "current password is incorrect")
    await _set_password(s, user, body.new_password)
    # An emailed reset link requested before this change must not outlive it.
    await tokens.retire_all(s, user.id, tokens.RESET)
    await s.commit()
    # Every other device is now logged out; this one gets a fresh cookie (new gen) in the same
    # response.
    set_session_cookie(response, user, ctx.settings)
    email.send_in_background(background, ctx.email, account_emails.password_changed_email(user.email))
    return user_out(user)


@router.post("/sessions/revoke-all", status_code=204)
async def revoke_all_sessions(principal: RequireUser, ctx: Ctx, s: Session) -> Response:
    """"Log out everywhere": every cookie issued before now stops working (cookie-only route,
    so CSRF applies and an API key is a 401). This device gets a fresh cookie in the same
    response and stays signed in."""
    user = principal.user
    await charge_all(ctx.auth_limiter, f"revoke:user:{user.id}")
    # The counter is bumped in SQL (atomic, no lost update), then read back for the new cookie:
    # a cookie minted in this same second still dies, which `sessions_valid_after` alone can't do.
    await s.execute(
        update(User).where(User.id == user.id)
        .values(sessions_valid_after=datetime.now(UTC), session_gen=User.session_gen + 1)
    )
    await s.commit()
    await s.refresh(user)  # the Core UPDATE left the identity-mapped row stale
    out = Response(status_code=204)
    set_session_cookie(out, user, ctx.settings)
    return out


# --- two-factor authentication -------------------------------------------------------------

@router.post("/2fa/setup", response_model=TotpSetupOut)
async def totp_setup(principal: RequireUser, ctx: Ctx, s: Session) -> TotpSetupOut:
    """Start enrolment. The seed is stored (encrypted) but 2FA stays OFF until a code from the
    app is confirmed, so a user who scans a wrong or lost QR cannot lock themselves out."""
    user = principal.user
    if user.totp_enabled_at is not None:
        raise HTTPException(409, "two-factor authentication is already enabled")
    secret = totp.new_secret()
    user.totp_secret_enc = crypto.encrypt_secret(ctx.settings.secret_key, secret)
    user.totp_last_step = None
    await s.commit()
    uri = totp.provisioning_uri(ctx.settings, secret, user.email)
    return TotpSetupOut(secret=secret, otpauth_uri=uri, qr_data_uri=totp.qr_data_uri(uri))


@router.post("/2fa/enable", response_model=TotpEnableOut)
async def totp_enable(
    body: TotpEnableIn, principal: RequireUser, request: Request, response: Response, ctx: Ctx,
    s: Session, background: BackgroundTasks,
) -> TotpEnableOut:
    user = principal.user
    await charge_all(ctx.auth_limiter, f"mfa:user:{user.id}", f"mfa:ip:{ctx.client_ip(request)}")
    if user.totp_enabled_at is not None:
        raise HTTPException(409, "two-factor authentication is already enabled")
    secret = totp.stored_secret(ctx.settings, user)
    step = totp.matching_step(secret, body.code) if secret else None
    if step is None:
        raise HTTPException(400, "invalid code")
    # The confirming code's step is stored so it cannot be replayed at the first login; the
    # `totp_enabled_at IS NULL` guard makes concurrent confirmations enable exactly once.
    result = await s.execute(
        update(User).where(User.id == user.id, User.totp_enabled_at.is_(None))
        .values(
            totp_enabled_at=datetime.now(UTC), totp_last_step=step,
            # Turning 2FA on logs every other session out: one that predates the second factor
            # (e.g. an attacker's) must not survive it. This device gets a fresh cookie below.
            sessions_valid_after=datetime.now(UTC),
            session_gen=User.session_gen + 1,  # SQL increment: also kills same-second cookies
        )
    )
    if result.rowcount != 1:
        await s.rollback()
        raise HTTPException(409, "two-factor authentication is already enabled")
    codes = await totp.replace_recovery_codes(s, user.id)
    await s.commit()
    await s.refresh(user)  # the Core UPDATE left the identity-mapped row stale (new session_gen)
    set_session_cookie(response, user, ctx.settings)
    email.send_in_background(background, ctx.email, account_emails.totp_enabled_email(user.email))
    return TotpEnableOut(recovery_codes=codes)


@router.post("/2fa/disable", status_code=204)
async def totp_disable(
    body: TotpDisableIn, principal: RequireUser, request: Request, ctx: Ctx, s: Session,
    background: BackgroundTasks,
) -> Response:
    """Needs the password AND a current code: a stolen session alone cannot remove 2FA."""
    user = principal.user
    await charge_all(ctx.auth_limiter, f"mfa:user:{user.id}", f"mfa:ip:{ctx.client_ip(request)}")
    if user.totp_enabled_at is None:
        raise HTTPException(409, "two-factor authentication is not enabled")
    if not await auth.verify_password(user.password_hash, body.password):
        raise HTTPException(403, "password or code is incorrect")
    if not await totp.check_second_factor(ctx.settings, s, user, body.code):
        raise HTTPException(403, "password or code is incorrect")
    user.totp_secret_enc = None
    user.totp_enabled_at = None
    user.totp_last_step = None
    await s.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    await s.commit()
    email.send_in_background(background, ctx.email, account_emails.totp_disabled_email(user.email))
    return Response(status_code=204)
