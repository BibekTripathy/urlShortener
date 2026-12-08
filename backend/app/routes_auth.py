"""Registration, login, logout and "who am I": the core of the account API.

Moved verbatim out of main.py by the M8 foundation (same paths, status codes and messages);
agent A owns this file from here on and adds the verification, MFA and recovery flows.
"""

from fastapi import APIRouter, HTTPException, Request, Response

from . import auth, service
from .access import RequireUser, clear_session_cookie, set_session_cookie
from .context import Ctx, Session
from .schemas import LoginIn, RegisterIn, UserOut, user_out

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


async def check_auth_rate(ctx: Ctx, endpoint: str, request: Request, email: str) -> None:
    # Both buckets are always charged, so neither can be probed independently.
    by_ip = await ctx.auth_limiter.allow(f"{endpoint}:ip:{ctx.client_ip(request)}")
    by_email = await ctx.auth_limiter.allow(f"{endpoint}:email:{email}")
    if not (by_ip and by_email):
        raise HTTPException(429, "too many attempts, try again later")


@router.post("/register", status_code=201, response_model=UserOut)
async def register(
    body: RegisterIn, request: Request, response: Response, ctx: Ctx, s: Session
):
    await check_auth_rate(ctx, "register", request, body.email)
    if await service.get_user_by_email(s, body.email) is not None:
        raise HTTPException(409, "email already registered")
    hashed = await auth.hash_password(body.password)
    try:
        user = await service.create_user(s, body.email, hashed)
    except service.LinkError as e:
        raise HTTPException(e.status, e.detail) from None
    await service.sync_admin_flag(ctx.settings, s, user)
    set_session_cookie(response, user, ctx.settings)
    return user_out(user, ctx)


@router.post("/login", response_model=UserOut)
async def login(body: LoginIn, request: Request, response: Response, ctx: Ctx, s: Session):
    await check_auth_rate(ctx, "login", request, body.email)
    user = await service.get_user_by_email(s, body.email)
    if user is None:
        await auth.verify_dummy(body.password)  # same cost as a real check
        ok = False
    else:
        ok = await auth.verify_password(user.password_hash, body.password)
    if not ok:
        raise HTTPException(401, "invalid email or password")
    await service.sync_admin_flag(ctx.settings, s, user)
    set_session_cookie(response, user, ctx.settings)
    return user_out(user, ctx)


@router.post("/logout", status_code=204)
async def logout(request: Request, ctx: Ctx) -> Response:
    if request.cookies.get(auth.COOKIE_NAME) and (
        request.headers.get(auth.CSRF_HEADER) != auth.CSRF_VALUE
    ):
        raise HTTPException(403, f"missing {auth.CSRF_HEADER} header")
    response = Response(status_code=204)
    clear_session_cookie(response, ctx.settings)
    return response


@router.get("/me", response_model=UserOut)
async def me(principal: RequireUser, ctx: Ctx) -> UserOut:
    return user_out(principal.user, ctx)
