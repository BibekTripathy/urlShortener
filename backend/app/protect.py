"""Password-protected and max-click links (M7 feature B).

FOUNDATION STUB. redirect.py already calls these hooks with these exact signatures;
feature B replaces the bodies and adds the POST /{code} unlock route to `router`.
Until then, protected or limited links are refused (403), never redirected: a stub must
not be a bypass.
"""

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response

from .cache import CachedLink
from .context import AppContext
from .pages import html_page

# POST /{code} (unlock). Included by create_app; only POST, so it can't shadow GET routes.
router = APIRouter()


def _refuse() -> Response:
    return html_page(403, "Unavailable", "<h1>This link is not available</h1>")


async def protected_response(
    ctx: AppContext, request: Request, background: BackgroundTasks, entry: CachedLink, code: str
) -> Response:
    """GET /{code} on a password-protected link (the unlock form)."""
    return _refuse()


async def limited_response(
    ctx: AppContext, request: Request, background: BackgroundTasks, entry: CachedLink
) -> Response:
    """GET /{code} on a max-clicks link without a password (reserve a use, then redirect)."""
    return _refuse()
