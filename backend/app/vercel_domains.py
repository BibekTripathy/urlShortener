"""Attach verified custom domains to the Vercel project (M7 feature D).

FOUNDATION STUB. main.py already calls attach() / detach() with these exact signatures;
feature D replaces the bodies. While VERCEL_API_TOKEN or VERCEL_PROJECT_ID is unset this
module must do nothing at all (Docker deploys, tests).
"""

from .config import Settings
from .context import AppContext


def enabled(settings: Settings) -> bool:
    return settings.vercel_api_token is not None and settings.vercel_project_id is not None


async def attach(ctx: AppContext, hostname: str) -> None:
    """Called by POST /domains/{id}/verify after the DNS check passed and BEFORE the domain
    is marked verified. Raise HTTPException (422 / 409 / 502) to keep it unverified."""
    return


async def detach(ctx: AppContext, hostname: str) -> None:
    """Called by DELETE /domains/{id} after the local delete, only for domains that were
    verified. Must never raise: log failures (the local delete already happened)."""
    return
