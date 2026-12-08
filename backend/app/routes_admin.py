"""Admin moderation: report triage, disabling and re-enabling links.

Gate (`require_admin`): `users.is_admin` AND two-factor enabled, on top of `RequireUser`, so an
API key (or any `Authorization` header) can never reach it and POSTs need the CSRF header.
`is_admin` is derived from ADMIN_EMAILS at startup and login, so it can be revoked by config.
Two factors because an admin session can disable anyone's links: a stolen password alone must
not be enough.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query

from . import moderation
from .access import Principal, RequireUser
from .context import Ctx, Session
from .models import as_utc
from .schemas import DisableIn, DismissIn, ReportDetailOut, ReportGroupsOut

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

NEEDS_2FA = "admin access requires two-factor authentication"


async def require_admin(principal: RequireUser) -> Principal:
    if not principal.user.is_admin:
        raise HTTPException(403, "admin only")
    if principal.user.totp_enabled_at is None:
        raise HTTPException(403, NEEDS_2FA)
    return principal


Admin = Annotated[Principal, Depends(require_admin)]


@router.get("/reports", response_model=ReportGroupsOut)
async def list_reports(
    _: Admin, ctx: Ctx, s: Session,
    status: Literal["open", "dismissed", "actioned"] = "open",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
) -> ReportGroupsOut:
    return await moderation.report_groups(ctx, s, status, limit, cursor)


# Declared before `/reports/{host}/{code}`: different method and segment count, but keeping
# the literal path first means it can never be read as a host.
@router.post("/reports/dismiss")
async def dismiss_reports(body: DismissIn, admin: Admin, s: Session) -> dict:
    n = await moderation.dismiss(s, admin.user, body.host.lower(), body.code)
    return {"updated": n}


@router.get("/reports/{host}/{code}", response_model=ReportDetailOut)
async def report_detail(host: str, code: str, _: Admin, ctx: Ctx, s: Session) -> ReportDetailOut:
    return await moderation.report_detail(ctx, s, host.lower(), code)


@router.post("/links/{link_id}/disable")
async def disable_link(
    link_id: int, body: DisableIn, background: BackgroundTasks, admin: Admin, ctx: Ctx, s: Session
) -> dict:
    link = await moderation.disable_link(ctx, s, background, admin.user, link_id, body.reason)
    if link is None:
        raise HTTPException(404, "link not found")
    return {"link_id": link.id, "disabled_at": as_utc(link.disabled_at)}


@router.post("/links/{link_id}/enable")
async def enable_link(link_id: int, _: Admin, ctx: Ctx, s: Session) -> dict:
    if await moderation.enable_link(ctx, s, link_id) is None:
        raise HTTPException(404, "link not found")
    return {"link_id": link_id}
