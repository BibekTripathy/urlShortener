"""GET /{code}: the public redirect.

Included LAST by create_app: `/{code}` matches any single path segment, so every literal
route must be registered before it.

Order of the checks (each one is a deliberate decision):
1. unknown → 404, deleted / expired → 410             (resolve.live_entry)
2. flagged → "link disabled" page (403)                 even with the password: the target
                                                        itself is the danger
3. password protected → unlock form                     a limited+protected link spends its
                                                        use at unlock time, not here
4. max-clicks limited → reserve a use in the DB, or 410
5. plain → record the click, 302

Only case 5 can be answered from the cache alone, which is why the Go redirector
(redirector/) serves exactly that case and proxies everything else here.
"""

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response

from . import observability, protect, threats
from .clicks import click_event
from .context import Ctx
from .resolve import live_entry, redirect_to

router = APIRouter()


@router.get("/{code}", include_in_schema=False)
async def redirect(code: str, request: Request, background: BackgroundTasks, ctx: Ctx) -> Response:
    entry = await live_entry(ctx, request, code)
    if entry.flagged:
        return await threats.flagged_response(ctx, request, entry)
    if entry.protected:
        return await protect.protected_response(ctx, request, background, entry, code)
    if entry.limited:
        return await protect.limited_response(ctx, request, background, entry)
    await ctx.record_click(click_event(entry.link_id, request), background)
    observability.redirect_outcome(request, "redirect")
    return redirect_to(entry.url)
