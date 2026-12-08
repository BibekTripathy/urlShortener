"""Email-verification policy: which actions need a verified address.

FOUNDATION STUB. Owned by agent A (account security), who fills in `ensure_verified`.
"""

from typing import TYPE_CHECKING

from .context import AppContext

if TYPE_CHECKING:  # access.py imports this module, so a runtime import would be circular
    from .access import Principal


def ensure_verified(ctx: AppContext, principal: "Principal") -> None:
    """Raise 403 "verify your email address to <action>" when the account may not do this
    yet.

    CONTRACT for the implementation:
    - Enforced only when `ctx.verification_required` and `principal.user.email_verified_at
      is None`. With no real mail sender configured nothing is required, so a deployment
      that cannot send mail never locks anyone out.
    - Applies to the key owner too when the call came in through an API key.
    - Used for creating links (single and bulk), domains and API keys, and nothing else:
      reading, editing, deleting and logging in stay open to unverified users.
    - The message is a fixed string per call site (it is shown to the user), e.g.
      "verify your email address to create links".
    Wired through `access.require_verified_user` and `access.require_link_scope(...,
    verified=True)`, so route code never calls this directly.
    """
    return
