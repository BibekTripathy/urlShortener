"""Resolve `Host` + code to a live cache entry: the shared first half of every redirect.

Used by GET /{code} (redirect.py) and by POST /{code} (the password unlock, protect.py), so
both apply the same host rules, cache, tombstones and expiry. A separate module (not
redirect.py) so protect.py can import it without a circular import.
"""

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse

from . import observability, service
from .cache import CachedLink, link_key
from .context import AppContext
from .domains import request_host
from .models import Link
from .schemas import ALIAS_RE


async def live_entry(ctx: AppContext, request: Request, code: str) -> CachedLink:
    """The cached (or freshly loaded) entry for this host + code. Raises 404 for unknown
    codes or hosts, 410 for deleted or expired links. Flags are NOT checked here: the
    caller decides what a flagged / protected / limited link gets."""
    host = request_host(request.headers.get("host"))
    if not host or not ALIAS_RE.fullmatch(code):
        observability.redirect_outcome(request, "404")
        raise HTTPException(404, "link not found")
    if host in ctx.aliases:
        host = ctx.own_host  # same links, same cache entries
    key = link_key(host, code)
    entry = await ctx.cache.get(key)
    observability.cache_lookup(request, entry is not None)
    if entry is None:
        async with ctx.db.sessionmaker() as s:
            link = await service.resolve_link(
                s, host, code, ctx.primary_domain_id, ctx.own_host
            )
        if link is None:  # unknown code, or unknown / unverified host
            observability.redirect_outcome(request, "404")
            raise HTTPException(404, "link not found")
        entry = service.cache_entry(link)  # TOMBSTONE for a deleted link
        # add = set-if-absent: if an edit committed after our read, its own cache write
        # (the link's new state) must win over our possibly stale copy. See cache.py.
        await ctx.cache.add(key, entry)
    if entry.url is None or entry.link_id is None:
        observability.redirect_outcome(request, "410")
        raise HTTPException(410, "link deleted")
    if service.is_expired(entry.expires_at):
        observability.redirect_outcome(request, "410")
        raise HTTPException(410, "link expired")
    return entry


async def cache_link(ctx: AppContext, link: Link) -> None:
    """Write the link's committed state to the cache (a tombstone once deleted). Every
    change does this after its commit instead of deleting the key: a redirect that
    missed the cache just before the change only fills an EMPTY key (cache.add), so it
    can't put the pre-change entry back (e.g. a link served without its new password).
    Also what moderation uses after disabling or re-enabling a link."""
    await ctx.cache.set(link_key(link.domain.hostname, link.code), service.cache_entry(link))


def redirect_to(url: str, status_code: int = 302) -> RedirectResponse:
    """`no-store`: browsers must not cache a redirect, or repeat visits would skip us
    (no click recorded, and edits / deletes / limits would be ignored)."""
    return RedirectResponse(url, status_code=status_code, headers={"Cache-Control": "no-store"})
