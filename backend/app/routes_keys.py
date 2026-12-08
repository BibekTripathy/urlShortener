"""API keys: create, list, revoke (cookie session only, never usable with a key itself).

FOUNDATION STUB, owned by agent B. The one route below exists so the wiring is visible and
answers 501 until B replaces it; `GET ""` and `DELETE "/{key_id}"` are B's to add (contract in
the M8 plan: create returns the key once, list never does, delete is an idempotent revoke).
"""

from fastapi import APIRouter, HTTPException

from .access import RequireVerifiedUser

router = APIRouter(prefix="/api/v1/keys", tags=["keys"])


@router.post("", status_code=201)
async def create_key(principal: RequireVerifiedUser) -> None:
    raise HTTPException(501, "API keys are not implemented yet")
