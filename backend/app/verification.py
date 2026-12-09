"""Email-verification policy: which actions need a verified address."""

from typing import TYPE_CHECKING

from fastapi import HTTPException

from .context import AppContext

if TYPE_CHECKING:  # access.py imports this module, so a runtime import would be circular
    from .access import Principal

# One fixed message (it is shown to the user): the gated actions are links, domains and keys.
MESSAGE = "verify your email address to create links, domains or API keys"


def ensure_verified(ctx: AppContext, principal: "Principal") -> None:
    """403 when the account may not create things yet.

    Enforced only when `ctx.verification_required` (a real mail sender is configured, or
    REQUIRE_VERIFIED_EMAIL forces it): a deployment that cannot send mail must not lock
    anyone out. NULL `email_verified_at` means unverified, with no special case for old
    accounts (the migration backfilled everyone who existed). Applies to the key owner as
    well when the call came in through an API key. Reading, editing, deleting and logging in
    stay open. Wired through `access.require_verified_user` and
    `access.require_link_scope(..., verified=True)`, so routes never call this directly.
    """
    if ctx.verification_required and principal.user.email_verified_at is None:
        raise HTTPException(403, MESSAGE)
