"""Who is an admin: decided live from the CURRENT settings, never from a stored flag.

Preview and production deployments share one database but can have different `ADMIN_EMAILS`,
so a copy of the list in `users.is_admin` would let one deployment rewrite the other's admins
(and a removed admin would keep access until the copy was refreshed). Deciding per request
makes removal immediate and keeps a cold start from writing anything to `users`.
`users.is_admin` still exists (migrations are additive-only) but no code reads it.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .context import AppContext
    from .models import User


def is_admin(ctx: "AppContext", user: "User") -> bool:
    """Listed in ADMIN_EMAILS (case-insensitive) and, where verification is enforced, with a
    proven mailbox: anyone can register a listed address before its owner does."""
    if user.email.lower() not in ctx.settings.admin_email_set:
        return False
    return not (ctx.verification_required and user.email_verified_at is None)
