"""Admin moderation: report triage, disabling and re-enabling links.

FOUNDATION STUB, owned by agent D, who also writes `require_admin` here: `is_admin` and
two-factor enabled (403 "admin access requires two-factor authentication" otherwise), built
on `access.RequireUser`, so an API key can never reach it.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])
