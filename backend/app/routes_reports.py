"""Public abuse reports (`POST /api/v1/reports`).

Public: no session and no CSRF header. Contract: always 202 with an identical body for every
well-formed request (stored, deduplicated, dropped or about an unknown link), so it cannot be
used to probe which codes exist; 422 only for schema errors; 429 from `ctx.report_limiter`
(charged on every call, before anything else). The processing lives in `moderation`.
"""

from fastapi import APIRouter, HTTPException, Request

from . import moderation
from .context import Ctx, Session
from .protect import ip_bucket
from .schemas import ReportIn

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


@router.post("", status_code=202)
async def create_report(body: ReportIn, request: Request, ctx: Ctx, s: Session) -> dict:
    bucket = ip_bucket(ctx.client_ip(request))
    if not await ctx.report_limiter.allow(f"report:{bucket}"):
        raise HTTPException(429, "too many reports; try again later")
    await moderation.submit_report(ctx, s, body, bucket)
    return {}
