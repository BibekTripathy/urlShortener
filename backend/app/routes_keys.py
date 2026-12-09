"""API keys: create, list, revoke. Cookie session only (+ CSRF header), never usable with a
key itself: a leaked key must not be able to mint more keys or revoke the owner's others.
Bearer authentication for the link endpoints lives in `access.require_link_scope`."""

from datetime import timedelta

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import func, select

from . import apikeys
from .access import RequireUser, RequireVerifiedUser
from .config import MAX_ACTIVE_API_KEYS
from .context import Ctx, Session
from .models import ApiKey, as_utc, utcnow
from .ratelimit import too_many_requests
from .schemas import ApiKeyCreate, ApiKeyCreated, ApiKeyOut

router = APIRouter(prefix="/api/v1/keys", tags=["keys"])


def _out(key: ApiKey) -> dict:
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "scopes": apikeys.split_scopes(key.scopes),
        "created_at": as_utc(key.created_at),
        "last_used_at": as_utc(key.last_used_at),
        "expires_at": as_utc(key.expires_at),
        "revoked_at": as_utc(key.revoked_at),
    }


def _active(now):
    """SQL for 'still usable': not revoked and not expired."""
    return (ApiKey.revoked_at.is_(None)) & (
        ApiKey.expires_at.is_(None) | (ApiKey.expires_at > now)
    )


@router.post("", status_code=201, response_model=ApiKeyCreated)
async def create_key(
    body: ApiKeyCreate, principal: RequireVerifiedUser, ctx: Ctx, s: Session
) -> ApiKeyCreated:
    if not await ctx.limiter.allow(f"user:{principal.user.id}"):
        raise too_many_requests(ctx.limiter, "rate limit exceeded")
    now = utcnow()
    active = await s.scalar(
        select(func.count()).select_from(ApiKey).where(
            ApiKey.user_id == principal.user.id, _active(now)
        )
    )
    if (active or 0) >= MAX_ACTIVE_API_KEYS:
        raise HTTPException(409, f"too many API keys (max {MAX_ACTIVE_API_KEYS} active)")
    full, prefix, digest = apikeys.generate()
    row = ApiKey(
        user_id=principal.user.id,
        name=body.name,
        prefix=prefix,
        key_hash=digest,
        scopes=apikeys.join_scopes(body.scopes),
        created_at=now,
        expires_at=now + timedelta(days=body.expires_in_days) if body.expires_in_days else None,
    )
    s.add(row)
    await s.commit()
    # The one and only time the secret leaves the server: it is not stored, only its hash.
    return ApiKeyCreated(**_out(row), key=full)


@router.get("", response_model=list[ApiKeyOut])
async def list_keys(principal: RequireUser, s: Session) -> list[dict]:
    rows = await s.scalars(
        select(ApiKey)
        .where(ApiKey.user_id == principal.user.id)
        .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
    )
    return [_out(k) for k in rows]


@router.delete("/{key_id}", status_code=204)
async def revoke_key(key_id: int, principal: RequireUser, s: Session) -> Response:
    key = await s.get(ApiKey, key_id)
    # 404 (not 403) for someone else's key: don't reveal which ids exist.
    if key is None or key.user_id != principal.user.id:
        raise HTTPException(404, "API key not found")
    if key.revoked_at is None:  # idempotent: keep the first revocation time
        key.revoked_at = utcnow()
        await s.commit()
    return Response(status_code=204)
