"""Password-protected and max-click ("one-time") links (M7 feature B).

redirect.py hands GET /{code} over to this module after the 404/410 and flagged checks:

- `protected_response`: the link has a password -> a small unlock form. Nothing is spent
  on a GET (no use, no click): a visit counts once the password has been accepted.
- `limited_response`: max_clicks without a password -> reserve one use in the database,
  then 302; 410 once the budget is spent.

`router` adds POST /{code}, the unlock: check the password and, if the link is ALSO
limited, reserve its use at that moment.

Why none of this can be answered from the cache: the cache only says THAT a link is
protected / limited (its `p` / `m` flags). The password hash and the remaining uses live
in the database and must be checked there on every visit, which is also why the Go
redirector proxies these links to Python instead of serving them.
"""

import ipaddress
import math
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import or_, update

from . import auth, moderation, observability, service, threats
from .cache import CachedLink
from .clicks import SOURCE_RE, click_event
from .context import AppContext, Ctx
from .models import Link
from .pages import esc, html_page
from .resolve import cache_link, live_entry, redirect_to
from .schemas import LINK_PASSWORD_MAX
from .useragent import parse_ua

# POST /{code} (unlock). Included by create_app before GET /{code}; it only handles POST,
# so it never shadows a GET route.
router = APIRouter()

# The form has one short field (passwords are at most 128 characters, 384 bytes even fully
# percent-encoded). 4 KB is generous for that and small enough that reading it whole costs
# nothing, so nobody can make us buffer megabytes on a public, unauthenticated endpoint.
MAX_FORM_BYTES = 4096
FORM_TYPE = "application/x-www-form-urlencoded"
LIMIT_REACHED = "this link has reached its click limit"

FORM_CSS = """
form { display: grid; gap: 8px; margin-top: 16px; }
label { font-size: 14px; font-weight: 600; }
input { font: inherit; width: 100%; padding: 10px 12px; color: var(--text);
  background: var(--bg); border: 1px solid var(--border); border-radius: 8px; }
input:focus { outline: 2px solid var(--accent); outline-offset: 1px; }
input[aria-invalid="true"] { border-color: var(--danger); }
button { font: inherit; font-weight: 600; margin-top: 4px; padding: 10px 12px; border: 0;
  border-radius: 8px; color: var(--bg); background: var(--accent); cursor: pointer; }
.error { margin: 0; color: var(--danger); font-size: 14px; }
.report { margin: 16px 0 0; font-size: 14px; }
a { color: var(--accent); }
"""


# --- pages ------------------------------------------------------------------------------

def form_action(code: str, src: str | None) -> str:
    """Where the unlock form posts: the same short URL, keeping a valid `?src=` so the
    click recorded at unlock time still carries its source (click_event reads it from the
    query string of the POST)."""
    return f"/{code}" + (f"?{urlencode({'src': src})}" if src else "")


def unlock_page(
    status: int,
    code: str,
    src: str | None,
    error: str | None = None,
    extra_headers: dict[str, str] | None = None,
    report_url: str | None = None,
) -> HTMLResponse:
    """The unlock form. Every interpolated value goes through esc(): the code is validated
    upstream and src matches SOURCE_RE, but escaping must not depend on that staying true.

    No JavaScript (the CSP forbids scripts anyway): a plain form POST works everywhere,
    and `required` / `autofocus` give the convenience a script would have. The page never
    names the target URL; that is exactly what the password protects."""
    invalid = ' aria-invalid="true" aria-describedby="pw-error"' if error else ""
    # role="alert" so screen readers announce the error on the re-rendered page.
    error_html = f'<p id="pw-error" class="error" role="alert">{esc(error)}</p>' if error else ""
    body = (
        "<h1>Password required</h1>"
        "<p>This link is protected. Enter its password to continue.</p>"
        f'<form method="post" action="{esc(form_action(code, src))}" accept-charset="utf-8">'
        '<label for="pw">Password</label>'
        f'<input id="pw" name="password" type="password" autocomplete="current-password"'
        f' maxlength="{LINK_PASSWORD_MAX}" required autofocus{invalid}>'
        f"{error_html}"
        '<button type="submit">Unlock</button>'
        "</form>"
    )
    if report_url:
        # BASE_URL-based (see moderation.report_page_url): the SPA is not served on custom hosts.
        body += (
            f'<p class="report"><a href="{esc(report_url)}" rel="noopener">Report this link</a></p>'
        )

    return html_page(
        status, "Password required", body, css=FORM_CSS, extra_headers=extra_headers
    )


def preview_page() -> HTMLResponse:
    """What link-preview bots get for a limited link: a neutral 200 with no target URL and
    no redirect. Slack, WhatsApp, iMessage, ... fetch a pasted link to unfurl it; if that
    fetch spent a use, pasting a one-time link into a chat would burn it before the
    recipient ever clicked. No click is recorded either: a click row means "a redirect
    was served", and this is not one (it also keeps crawlers from writing to the DB)."""
    return html_page(
        200, "Shared link", "<h1>Shared link</h1><p>Open this link in a browser to continue.</p>"
    )


# --- helpers ----------------------------------------------------------------------------

def valid_src(request: Request) -> str | None:
    """The `?src=` tag if click_event would keep it (same rule), else None: an invalid tag
    is dropped rather than carried into the page."""
    src = request.query_params.get("src", "").strip()
    return src if SOURCE_RE.fullmatch(src) else None


def is_bot(request: Request) -> bool:
    """Crawlers and link-preview fetchers, by the same parser the click stats use."""
    return parse_ua(request.headers.get("user-agent")).device == "bot"


def ip_bucket(ip: str) -> str:
    """The rate-limit identity of a client address. IPv4: the address. IPv6: its /64,
    because one ISP customer (or one cloud VM) typically gets a whole /64 and can pick a
    fresh address per request; per address, every guess would get its own bucket."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip  # e.g. "unknown": still a stable key
    if addr.version == 6:
        if addr.ipv4_mapped is not None:  # ::ffff:a.b.c.d is an IPv4 client
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


async def reserve_use(ctx: AppContext, link_id: int, *, unlocked: bool = False) -> str | None:
    """Spend one use of a max-clicks link. Returns its URL, or None when nothing is left
    (or, since the visitor's cache entry was read, the link was deleted, flagged, disabled,
    expired, lost its limit, or got a password while `unlocked` is False).

    Those extra conditions are a safety net: the caller decided from a cache entry, and the
    database is the truth. They cost nothing (same row, same statement), and a stale entry
    then fails closed (410) instead of redirecting past a new flag or password.

    ONE conditional UPDATE does the check and the increment together, so concurrent
    visitors can never overshoot the limit (no read-then-write race):
    - PostgreSQL: the row lock serialises the UPDATEs; under READ COMMITTED a waiting
      UPDATE re-evaluates `uses < max_clicks` against the row the winner just committed.
    - SQLite: one writer at a time for the whole database.
    The URL comes back via RETURNING from the very row we updated, never from a possibly
    stale cache entry.

    The UPDATE is the FIRST statement of its own short transaction, committed at once.
    That matters on SQLite: db.py opens transactions with an explicit (deferred) BEGIN. A
    SELECT first would take a SHARED lock; two such transactions both trying to upgrade to
    a write lock deadlock, and SQLite resolves that by failing one with SQLITE_BUSY
    ("database is locked") without waiting. An UPDATE as the first statement asks for the
    write lock straight away, so concurrent requests just queue on the busy timeout.

    Trade-off: the use is spent before the response is sent. If the client disconnects,
    that use is gone. "Never more than max_clicks redirects" is the guarantee that
    matters for a one-time link; occasionally one fewer is the safe direction."""
    conditions = [
        Link.id == link_id,
        Link.deleted_at.is_(None),
        Link.flagged_at.is_(None),
        Link.disabled_at.is_(None),  # a moderator's disable beats a stale cache entry too
        or_(Link.expires_at.is_(None), Link.expires_at > datetime.now(UTC)),
        Link.max_clicks.is_not(None),
        Link.uses < Link.max_clicks,
    ]
    if not unlocked:
        # The GET path: a link that has a password must go through the unlock form.
        conditions.append(Link.password_hash.is_(None))
    stmt = (
        update(Link)
        .where(*conditions)
        .values(uses=Link.uses + 1)
        .returning(Link.url)
        # Nothing to sync in a fresh session; with the default ("auto") SQLAlchemy could
        # pick a strategy that SELECTs first, which is exactly what must not happen here.
        .execution_options(synchronize_session=False)
    )
    async with ctx.db.sessionmaker() as s, s.begin():
        return (await s.execute(stmt)).scalar_one_or_none()


async def read_form(request: Request) -> str:
    """The urlencoded body, read by hand (no python-multipart dependency for one field),
    capped at MAX_FORM_BYTES: 415 for another content type, 413 if it is too big."""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != FORM_TYPE:
        raise HTTPException(415, f"expected {FORM_TYPE}")
    # Reject an honest oversized request before reading a byte...
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_FORM_BYTES:
        raise HTTPException(413, "form too large")
    # ...and don't trust the header (chunked bodies have none, and it can lie): count the
    # bytes as they arrive and stop as soon as the cap is passed, instead of
    # `await request.body()`, which would buffer the whole thing first.
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM_BYTES:
            raise HTTPException(413, "form too large")
    # Browsers percent-encode the value (UTF-8, the page's charset). A broken byte
    # sequence becomes U+FFFD and simply fails verification, no special error path.
    return body.decode("utf-8", errors="replace")


# --- GET /{code} hooks (called by redirect.py) ------------------------------------------

async def protected_response(
    ctx: AppContext, request: Request, background: BackgroundTasks, entry: CachedLink, code: str
) -> Response:
    """GET /{code} on a password-protected link: the unlock form (200). Bots get the same
    form (they can't unlock, so they can't spend a use either)."""
    return unlock_page(
        200, code, valid_src(request), report_url=moderation.report_page_url(ctx, request, code)
    )


async def limited_response(
    ctx: AppContext, request: Request, background: BackgroundTasks, entry: CachedLink
) -> Response:
    """GET /{code} on a max-clicks link without a password: reserve a use, then 302."""
    if is_bot(request):
        return preview_page()
    url = await reserve_use(ctx, entry.link_id)
    if url is None:
        # Not cached as anything new: the entry stays `limited`, so every later visit
        # re-checks the database (one cheap UPDATE by primary key matching no row). Raising
        # max_clicks via PATCH revives the link; `uses` is never reset.
        observability.redirect_outcome(request, "410")
        raise HTTPException(410, LIMIT_REACHED)
    await ctx.record_click(click_event(entry.link_id, request), background)
    observability.redirect_outcome(request, "redirect")
    return redirect_to(url)


# --- POST /{code}: unlock ---------------------------------------------------------------

@router.post("/{code}", include_in_schema=False)
async def unlock(
    code: str, request: Request, background: BackgroundTasks, ctx: Ctx
) -> Response:
    form = await read_form(request)  # 415 / 413 before touching the cache or the DB
    entry = await live_entry(ctx, request, code)  # 404 / 410 exactly as for GET
    if entry.flagged:
        # Flags beat passwords: the target itself is the danger, knowing the password
        # must not get anyone there.
        return await threats.flagged_response(ctx, request, entry)
    if not entry.protected:
        # POST on a short link only means "unlock". A link without a password has nothing
        # to unlock, and GET is its one way in; a second redirect path would have to
        # repeat every check (limits, bots) and stay in sync with it forever.
        raise HTTPException(405, "this link has no password", headers={"Allow": "GET"})

    src = valid_src(request)
    report = moderation.report_page_url(ctx, request, code)
    password = parse_qs(form).get("password", [""])[0]
    if not password:
        # 400, not 401: nothing was checked. Not charged to the limiter and no Argon2
        # work: an empty password can never be right (every link password has at least one
        # character; new ones need 8, older links may have 4), so there is nothing to guess.
        # Usually just Enter on an empty field without browser checks.
        return unlock_page(400, code, src, "Enter the password.", report_url=report)

    # Charge the limiter BEFORE verifying, so every guess counts, right or wrong: once the
    # budget (LOGIN_RATE_LIMIT_PER_MINUTE, 10 by default, shared with login: both throttle
    # online password guessing) is spent, even the right password is refused for the rest
    # of the minute. Keyed per (client network, link): one attacker can't lock everyone
    # else out of a link, and a visitor who mistypes on one link isn't blocked on others.
    bucket = ip_bucket(ctx.client_ip(request))
    # A second, global bucket per link (any client) stops many addresses from guessing one
    # short password together. Both are always charged (no short-circuit), so a refusal by
    # one never leaves the other uncounted.
    per_client = await ctx.auth_limiter.allow(f"unlock:{bucket}:{entry.link_id}")
    per_link = await ctx.unlock_limiter.allow(f"unlock:link:{entry.link_id}")
    if not (per_client and per_link):
        refusing = ctx.auth_limiter if not per_client else ctx.unlock_limiter
        return unlock_page(
            429, code, src, "Too many attempts. Wait a minute and try again.",
            {"Retry-After": str(math.ceil(refusing.window))}, report,
        )

    # The hash is only in the database (never cached). Read the row in its own short
    # session, closed before the slow Argon2 check and before the reservation: no
    # connection is held (NullPool on Vercel) and no SQLite lock is kept meanwhile.
    async with ctx.db.sessionmaker() as s:
        link = await s.get(Link, entry.link_id)
    if link is None:  # hard-deleted with its custom domain since it was cached
        raise HTTPException(404, "link not found")
    if (
        link.deleted_at is not None
        or link.flagged_at is not None
        or link.disabled_at is not None
        or link.password_hash is None
        or service.is_expired(link.expires_at)
    ):
        # The cache entry was out of date: the link was deleted, flagged, disabled, expired or lost
        # its password after being cached (possible with the in-process cache of another
        # worker). Don't verify against, or redirect from, a state the database no longer
        # has: refresh the entry and send the visitor back to GET /{code}, which applies
        # every check in its usual order.
        # A `set` of the database's state, not a delete: see cache.py (the refill race).
        await cache_link(ctx, link)
        return redirect_to(form_action(code, src), 303)

    if not await auth.verify_password(link.password_hash, password):
        return unlock_page(401, code, src, "Wrong password. Try again.", report_url=report)

    observability.redirect_outcome(request, "unlock")
    url = link.url
    if link.max_clicks is not None:
        # Password + limit: the use is spent here, on a successful unlock (a GET of the
        # form spends nothing), with the same atomic reservation as a plain limited link.
        url = await reserve_use(ctx, link.id, unlocked=True)
        if url is None:
            raise HTTPException(410, LIMIT_REACHED)
    await ctx.record_click(click_event(link.id, request), background)
    # 303 See Other: "follow with a GET", by definition. A 307 would re-send the POST,
    # password included, to the target site; a 302 becomes a GET only by browser
    # convention. `no-store` as for every redirect: the next visit asks again.
    return redirect_to(url, 303)
