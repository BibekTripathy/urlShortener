"""Account security routes: email verification, password reset and change, 2FA.

FOUNDATION STUB, owned by agent A. Mounted under the same `/api/v1/auth` prefix as
routes_auth.py (two routers, one URL space) so the moved login/register code stays untouched.
Use `access.RequireUser` / `RequireVerifiedUser` for cookie-only routes and
`ctx.email_limiter` / `ctx.auth_limiter` for throttling; send mail with
`email.send_in_background`.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1/auth", tags=["account"])
