"""Malicious-URL scanning (M7 feature A).

Two sources:
- URLhaus (abuse.ch): its plain-text list of malware distribution URLs is downloaded into
  `threat_urls` (sha256 of the normalized URL, see threat_feeds.normalize_url), so a check
  is one indexed lookup in our own database, with no third-party call per link.
- Google Safe Browsing v4 Lookup API, when SAFE_BROWSING_API_KEY is set: one request per
  500 URLs.

Where it's used:
- create / edit / bulk (hooks in main.py): a flagged target is refused with 422.
  Bulk calls `scan_urls` once for the whole batch, never once per item.
- rescans (`refresh_and_rescan`): refresh the feed, then re-check every live link, so
  `links.flagged_at` / `flag_reason` mirror the sources as of that scan. Run by a daily
  Vercel Cron call (`GET /api/v1/internal/threats/refresh`) or, in Docker, by a background
  loop that one worker at a time wins through a Redis lock.
- GET /{code} on a flagged link: a 403 "link disabled" page (`flagged_response`).

FAIL OPEN. If a source errors (feed down, API 500, timeout, database hiccup) we log it and
treat the URL as clean: creating links keeps working when abuse.ch or Google doesn't, at
the price that a malicious URL may get through until the next rescan flags it. A source
that failed during a rescan never *unflags* anything (its silence means "unknown", not
"clean").
"""

import asyncio
import hmac
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NamedTuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import delete, insert, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from . import moderation, observability
from .cache import CachedLink, link_key
from .context import AppContext, Ctx
from .models import Domain, Link, ThreatUrl
from .pages import esc, html_page
from .service import LinkError, cache_entry
from .threat_feeds import (
    SAFE_BROWSING_BATCH,
    SourceError,
    fetch_urlhaus_feed,
    normalize_url,
    parse_feed,
    safe_browsing_batch,
    url_hash,
)

log = logging.getLogger(__name__)
# httpx logs every request at INFO *with the full URL*, and the URLhaus export URL has the
# Auth-Key in its path. Done here because main.py imports this module before any request is
# made, so it covers every outbound call of the app (Vercel API calls included).
logging.getLogger("httpx").setLevel(logging.WARNING)

# Display names: they appear in 422 messages, in `flag_reason` ("URLhaus: malware_download")
# and on the "link disabled" page; `_flag_source` parses them back out of a stored reason.
URLHAUS = "URLhaus"
SAFE_BROWSING = "Google Safe Browsing"
SOURCES = (URLHAUS, SAFE_BROWSING)
# How URLhaus rows are tagged in threat_urls. The text list has no threat column: every
# entry is a malware distribution site, which is what URLhaus collects.
URLHAUS_DB_SOURCE = "urlhaus"
URLHAUS_THREAT = "malware_download"
DB_SOURCE_NAMES = {URLHAUS_DB_SOURCE: URLHAUS}

LOOKUP_CHUNK = 500  # hashes per `IN (...)`: keeps every statement small on any database
INSERT_CHUNK = 5_000  # rows per INSERT call (SQLAlchemy splits further by driver limits)
RESCAN_PAGE = 500  # links per keyset page = one Safe Browsing request
# A Vercel function is killed at its max duration (300 s by default with Fluid compute).
# Stop starting new pages well before that and report `partial: true`; the next run starts
# from the beginning again, and flags written so far are already committed.
RESCAN_BUDGET_SECONDS = 240.0

# Docker background loop
LOCK_KEY = "threats:refresh:lock"
STARTUP_DELAY_SECONDS = 20.0  # let the app finish starting (and migrations settle) first
LOCK_POLL_SECONDS = 300.0  # how often each worker tries to take the lock

# Routes. Included by create_app before /{code}.
router = APIRouter()


class Verdict(NamedTuple):
    """Why a URL is considered malicious."""

    source: str  # e.g. "URLhaus", "Google Safe Browsing"
    threat: str  # e.g. "malware_download", "SOCIAL_ENGINEERING"

    @property
    def reason(self) -> str:
        """Stored in links.flag_reason and shown in the UI."""
        return f"{self.source}: {self.threat}"


@dataclass
class ScanResult:
    verdicts: dict[str, Verdict] = field(default_factory=dict)  # flagged inputs only
    failed: set[str] = field(default_factory=set)  # sources that errored this time


def _describe(exc: BaseException) -> str:
    """What may be logged about an exception. SourceError messages are ours and safe; for
    anything else only the type: an httpx error's text contains the request URL (and so the
    URLhaus key), a database error's text can contain users' URLs as bound parameters."""
    return str(exc) if isinstance(exc, SourceError) else type(exc).__name__


def _flag_source(reason: str | None) -> str | None:
    """The source a stored flag_reason came from ("URLhaus: x" -> "URLhaus"); None if it
    isn't one of ours."""
    source = (reason or "").partition(": ")[0]
    return source if source in SOURCES else None


def _chunks(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start:start + size]


# --- lookups -------------------------------------------------------------------------------

async def _urlhaus_lookup(ctx: AppContext, normalized: list[str]) -> dict[str, Verdict]:
    """Normalized URL -> Verdict for those present in threat_urls. Raises on DB errors."""
    by_hash = {url_hash(n): n for n in normalized}
    found: dict[str, Verdict] = {}
    async with ctx.db.sessionmaker() as s:
        for chunk in _chunks(list(by_hash), LOOKUP_CHUNK):
            rows = await s.execute(
                select(ThreatUrl.url_hash, ThreatUrl.source, ThreatUrl.threat)
                .where(ThreatUrl.url_hash.in_(chunk))
            )
            for digest, source, threat in rows:
                found[by_hash[digest]] = Verdict(DB_SOURCE_NAMES.get(source, source), threat)
    return found


async def _scan(ctx: AppContext, urls: list[str]) -> ScanResult:
    """The scan behind scan_urls and the rescan: verdicts plus which sources failed (the
    rescan needs the latter so a failed source can't unflag links)."""
    result = ScanResult()
    # De-duplicate, drop what isn't an http(s) URL, and remember every input spelling of
    # each normalized URL: verdicts are keyed by the caller's exact strings.
    inputs: dict[str, list[str]] = {}
    for url in dict.fromkeys(urls):
        normalized = normalize_url(url) if isinstance(url, str) else None
        if normalized is not None:
            inputs.setdefault(normalized, []).append(url)
    if not inputs:
        return result

    hits: dict[str, Verdict] = {}
    try:
        hits.update(await _urlhaus_lookup(ctx, list(inputs)))
    except Exception as exc:  # noqa: BLE001
        # Fail open. Broad on purpose: any failure here must mean "unknown", never a 500
        # on link creation. Logged without a traceback: see _describe().
        result.failed.add(URLHAUS)
        log.warning("threat check: %s lookup failed (%s); treating URLs as clean",
                    URLHAUS, _describe(exc))

    key = ctx.settings.safe_browsing_api_key
    if key is not None:
        # We send the *normalized* URL, not the user's spelling: Google canonicalizes on
        # its side anyway (so detection is the same), duplicates collapse into one entry,
        # and the userinfo (credentials) and #fragment (often tokens) of users' URLs never
        # leave our server. URLs URLhaus already flagged aren't sent (saves quota).
        pending = [n for n in inputs if n not in hits]
        for batch in _chunks(pending, SAFE_BROWSING_BATCH):
            try:
                matches = await safe_browsing_batch(ctx.http, key.get_secret_value(), batch)
            except Exception as exc:  # noqa: BLE001 - fail open, as above
                # Stop at the first failure: an API that is down or out of quota would
                # fail the remaining batches too. Matches already found still count.
                result.failed.add(SAFE_BROWSING)
                log.warning("threat check: %s failed (%s); treating URLs as clean",
                            SAFE_BROWSING, _describe(exc))
                break
            for normalized, threat in matches.items():
                hits[normalized] = Verdict(SAFE_BROWSING, threat)

    for normalized, verdict in hits.items():
        for url in inputs[normalized]:
            result.verdicts[url] = verdict
    return result


async def scan_urls(ctx: AppContext, urls: list[str]) -> dict[str, Verdict]:
    """Check many URLs in one batch. Returns ONLY the flagged ones, keyed by the input
    string exactly as given. Fails open: on any feed / API / DB error it logs and treats
    the URL as clean (never raises)."""
    try:
        return (await _scan(ctx, urls)).verdicts
    except Exception as exc:  # noqa: BLE001 - belt and braces: a hook must never 500
        log.warning("threat check failed (%s); treating URLs as clean", _describe(exc))
        return {}


def rejection_detail(verdict: Verdict) -> str:
    """The 422 message for create / edit / bulk: names the source and the threat."""
    return f"url is flagged as malicious by {verdict.source} ({verdict.threat})"


async def check_target(
    ctx: AppContext, url: str, verdicts: dict[str, Verdict] | None = None
) -> None:
    """Raise LinkError(422) if `url` is flagged. Bulk passes `verdicts` from its single
    pre-loop scan_urls() call, so nothing is looked up per item."""
    verdict = verdicts.get(url) if verdicts is not None else (await scan_urls(ctx, [url])).get(url)
    if verdict is not None:
        raise LinkError(422, rejection_detail(verdict))


# --- URLhaus feed refresh ------------------------------------------------------------------

_warned_no_key = False  # "URLhaus is off" is logged once per process, not every run


async def refresh_urlhaus(ctx: AppContext) -> int | None:
    """Download the URLhaus list and replace its rows in threat_urls.

    Returns the number of rows stored, or None when skipped (no URLHAUS_AUTH_KEY: abuse.ch
    no longer serves the list without one, so that's "off", not an error). Raises
    SourceError if the list couldn't be fetched or stored; the previous rows stay.

    Atomic for readers: the DELETE of the old URLhaus rows and the INSERT of the new ones
    run in ONE transaction. Thanks to Postgres MVCC, a concurrent lookup sees either the
    complete old list or the complete new one, never an empty or half-filled table. Two
    refreshes racing each other are harmless: the loser hits the UNIQUE url_hash index on
    the winner's rows and rolls back."""
    global _warned_no_key
    key = ctx.settings.urlhaus_auth_key
    if key is None:
        if not _warned_no_key:
            log.warning("URLHAUS_AUTH_KEY is not set: skipping the URLhaus feed refresh")
            _warned_no_key = True
        return None
    text = await fetch_urlhaus_feed(ctx.http, ctx.settings.urlhaus_feed_url,
                                    key.get_secret_value())
    urls = parse_feed(text)
    if not urls:
        # A 200 with no URLs at all (an error page, an empty file) is far more likely a
        # glitch than a world without malware: don't wipe the list because of it.
        raise SourceError("feed contained no URLs; keeping the previous list")
    now = datetime.now(UTC)
    rows = [
        {"url_hash": url_hash(u), "source": URLHAUS_DB_SOURCE, "threat": URLHAUS_THREAT,
         "fetched_at": now}
        for u in urls
    ]
    try:
        async with ctx.db.sessionmaker() as s, s.begin():  # commit on success, else rollback
            await s.execute(delete(ThreatUrl).where(ThreatUrl.source == URLHAUS_DB_SOURCE))
            for chunk in _chunks(rows, INSERT_CHUNK):
                await s.execute(insert(ThreatUrl), chunk)
    except SQLAlchemyError as exc:
        raise SourceError(f"storing the feed failed ({type(exc).__name__})") from None
    return len(rows)


# --- rescan --------------------------------------------------------------------------------

@dataclass
class _Change:
    link_id: int
    url: str  # the URL we scanned: the compare-and-set condition
    cache_key: str
    reason: str | None  # None = unflag
    newly_flagged: bool


def _decide(row: Any, verdict: Verdict | None, failed: set[str]) -> _Change | None:
    """What the scan means for one link, or None for "leave it alone"."""
    key = link_key(row.hostname, row.code)
    if verdict is not None:
        if row.flagged_at is None or row.flag_reason != verdict.reason:
            return _Change(row.id, row.url, key, verdict.reason, row.flagged_at is None)
        return None
    if row.flagged_at is None:
        return None
    # Flagged, and no source matches now. Unflag only if the source that flagged it really
    # answered in this run: a failed source must not silently unflag (we failed open, we
    # don't *know* it's clean). A reason we can't attribute needs every source to be fine.
    source = _flag_source(row.flag_reason)
    source_unsure = source in failed if source is not None else bool(failed)
    if source_unsure:
        return None
    return _Change(row.id, row.url, key, None, False)


async def _live_links_page(ctx: AppContext, after_id: int, now: datetime) -> list:
    """The next keyset page of live links (not deleted, not expired). Keyset (`id > last`)
    rather than OFFSET: each page is an index range scan, and links created or deleted
    meanwhile can't shift rows between pages."""
    async with ctx.db.sessionmaker() as s:
        rows = await s.execute(
            select(Link.id, Link.code, Link.url, Link.flagged_at, Link.flag_reason,
                   Domain.hostname)
            .join(Domain, Domain.id == Link.domain_id)
            .where(
                Link.id > after_id,
                Link.deleted_at.is_(None),
                or_(Link.expires_at.is_(None), Link.expires_at > now),
            )
            .order_by(Link.id)
            .limit(RESCAN_PAGE)
        )
        return list(rows)


async def _apply(ctx: AppContext, changes: list[_Change], now: datetime) -> list[_Change]:
    """Write flag changes with compare-and-set; returns the ones that applied.

    `WHERE id = :id AND url = :url_seen AND deleted_at IS NULL`: if the owner edited the
    URL (or deleted the link) between our read and this write, the verdict is about a URL
    the link no longer has, so the UPDATE matches nothing and their edit wins."""
    applied: list[_Change] = []
    async with ctx.db.sessionmaker() as s:
        for c in changes:
            values: dict[str, Any] = {"flag_reason": c.reason}
            if c.reason is None:
                values["flagged_at"] = None
            elif c.newly_flagged:
                values["flagged_at"] = now  # a reason change keeps the original time
            result = await s.execute(
                update(Link)
                .where(Link.id == c.link_id, Link.url == c.url, Link.deleted_at.is_(None))
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount:
                applied.append(c)
        await s.commit()
    return applied


async def refresh_and_rescan(
    ctx: AppContext, budget_seconds: float = RESCAN_BUDGET_SECONDS
) -> dict:
    """Refresh the URLhaus list, then re-check every live link so flags mirror the sources
    as of this scan: newly matching links get flagged, links that no longer match get
    unflagged (unless the source that flagged them failed this time).

    Returns a summary: {feed_rows, scanned, flagged, unflagged, errors, partial}.
    `feed_rows` is None when the refresh was skipped or failed. Never raises for a source
    or database error (they go to `errors`)."""
    started = time.monotonic()
    summary: dict[str, Any] = {"feed_rows": None, "scanned": 0, "flagged": 0,
                               "unflagged": 0, "errors": [], "partial": False}
    errors: list[str] = summary["errors"]
    refresh_failed: set[str] = set()
    try:
        summary["feed_rows"] = await refresh_urlhaus(ctx)
    except SourceError as exc:
        # The old rows are still there and still valid, but we can't vouch that a URL
        # missing from them is clean today: URLhaus may not unflag in this run.
        refresh_failed.add(URLHAUS)
        errors.append(f"{URLHAUS} feed: {exc}")
        log.warning("threat refresh: %s feed failed: %s", URLHAUS, exc)

    now = datetime.now(UTC)
    last_id = 0
    while True:
        if time.monotonic() - started > budget_seconds:
            summary["partial"] = True
            log.warning("threat rescan stopped after %.0f s (time budget); %d links scanned",
                        budget_seconds, summary["scanned"])
            break
        try:
            page = await _live_links_page(ctx, last_id, now)
            if not page:
                break
            last_id = page[-1].id
            scan = await _scan(ctx, [row.url for row in page])
            failed = scan.failed | refresh_failed
            for source in sorted(scan.failed):
                if f"{source} lookup failed" not in errors:
                    errors.append(f"{source} lookup failed")
            changes = [
                c for row in page
                if (c := _decide(row, scan.verdicts.get(row.url), failed)) is not None
            ]
            applied = await _apply(ctx, changes, now) if changes else []
        except SQLAlchemyError as exc:
            errors.append(f"database error during rescan ({type(exc).__name__})")
            log.warning("threat rescan aborted: database error (%s)", type(exc).__name__)
            summary["partial"] = True
            break
        summary["scanned"] += len(page)
        summary["flagged"] += sum(1 for c in applied if c.newly_flagged)
        summary["unflagged"] += sum(1 for c in applied if c.reason is None)
        if applied:
            await _recache(ctx, applied)
    observability.threat_scan(
        scanned=summary["scanned"], flagged=summary["flagged"], unflagged=summary["unflagged"],
        errors=len(errors), partial=summary["partial"],
    )
    return summary


async def _recache(ctx: AppContext, applied: list[_Change]) -> None:
    """Write the committed state of links whose flag changed to the cache, each on its
    own host's key. After the commit, and a `set` rather than a delete: a redirect that
    missed the cache just before our UPDATE only fills an empty key (cache.add), so it
    can't put the unflagged entry back. The rows are re-read so the entry also reflects a
    concurrent edit that won the compare-and-set race."""
    try:
        async with ctx.db.sessionmaker() as s:
            ids = [c.link_id for c in applied]
            links = list(await s.scalars(select(Link).where(Link.id.in_(ids))))
        for link in links:
            await ctx.cache.set(link_key(link.domain.hostname, link.code), cache_entry(link))
    except Exception as exc:  # noqa: BLE001
        # The flags are committed either way. Fall back to dropping the keys so the next
        # redirect re-reads the database; if Redis is down, the cache TTL catches up.
        log.warning("threat rescan: cache update failed (%s)", _describe(exc))
        for c in applied:
            try:
                await ctx.cache.delete(c.cache_key)
            except Exception:  # noqa: BLE001, S110 - best effort, already logged above
                pass


# --- Vercel Cron endpoint ------------------------------------------------------------------

@router.get("/api/v1/internal/threats/refresh", include_in_schema=False)
async def cron_refresh(request: Request, ctx: Ctx) -> dict:
    """Vercel Cron calls this daily with `Authorization: Bearer $CRON_SECRET`.

    - CRON_SECRET unset: 404 with FastAPI's own body, indistinguishable from a route that
      doesn't exist (no hint that there's something to brute-force).
    - wrong or missing token: 401. Compared with hmac.compare_digest (constant time) so the
      response time doesn't reveal how many leading characters were right.
    It lives under /api, which custom_host_guard never serves on a custom domain."""
    secret = ctx.settings.cron_secret
    if secret is None:
        raise HTTPException(404, "Not Found")
    given = request.headers.get("authorization", "").encode()
    expected = f"Bearer {secret.get_secret_value()}".encode()
    if not hmac.compare_digest(given, expected):
        raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})
    summary = await refresh_and_rescan(ctx)
    log.info("threat refresh (cron): %s", summary)
    return summary


# --- "link disabled" page ------------------------------------------------------------------

DISABLED_CSS = """
h1 { color: var(--danger); }
a { color: var(--accent); }
.report { font-size: 14px; margin-top: 16px; }
"""


async def flagged_response(ctx: AppContext, request: Request, entry: CachedLink) -> Response:
    """What GET /{code} serves for a flagged or moderator-disabled link: a 403 page with no
    way through. No link to the target and not even its text: showing a malware URL is an
    invitation to copy it.

    The cache entry only knows *that* the link is not servable (the two causes share one
    bit, so the Go redirector needs no change); which cause, and the threat source, are read
    from the database (one query, on a rare path). A moderator's reason is never shown to
    visitors: it is for the owner and the admins. Only a known source name is shown, escaped.

    Both pages carry a "report this link" anchor built from BASE_URL (not the request host,
    because the SPA is not served on custom hosts)."""
    observability.redirect_outcome(request, "403")
    source = None
    disabled = False
    try:
        async with ctx.db.sessionmaker() as s:
            row = (await s.execute(
                select(Link.flag_reason, Link.disabled_at).where(Link.id == entry.link_id)
            )).first()
        if row is not None:
            source = _flag_source(row[0])
            disabled = row[1] is not None
    except SQLAlchemyError:
        pass  # the generic wording below is fine
    if disabled:
        body = (
            "<h1>Link disabled</h1>"
            "<p>This link was disabled by a moderator after a report.</p>"
            "<p>It no longer redirects.</p>"
        )
    else:
        by = f" by {esc(source)}" if source else ""
        body = (
            "<h1>Link disabled</h1>"
            f"<p>This short link was disabled because its destination was reported as "
            f"malicious{by}.</p>"
            "<p>For your safety it no longer redirects.</p>"
        )
    code = request.url.path.strip("/")
    report = moderation.report_page_url(ctx, request, code)
    body += f'<p class="report"><a href="{esc(report)}" rel="noopener">Report this link</a></p>'
    return html_page(403, "Link disabled", body, css=DISABLED_CSS)


# --- Docker: periodic refresh --------------------------------------------------------------

async def _take_lock(ctx: AppContext, interval_seconds: float) -> bool:
    """Whether this worker should run now.

    `SET threats:refresh:lock 1 NX EX <interval>`: only one worker can create the key, and
    because it lives for the whole INTERVAL (and is never released), it is the schedule
    too: nobody runs again until it expires. It also survives restarts, so redeploying
    doesn't trigger an extra refresh. Without Redis (dev, a single process) there is
    nobody to coordinate with."""
    if ctx.redis is None:
        return True
    return bool(await ctx.redis.set(LOCK_KEY, "1", nx=True, ex=max(1, int(interval_seconds))))


async def run_scheduled(ctx: AppContext, interval_seconds: float) -> dict | None:
    """One scheduled attempt: refresh + rescan if this worker wins the lock. Returns the
    summary, or None if skipped. Never raises: it runs inside a worker's background task,
    and an exception there would end the loop for good."""
    try:
        if not await _take_lock(ctx, interval_seconds):
            return None
        summary = await refresh_and_rescan(ctx)
        log.info("threat refresh (scheduled): %s", summary)
        return summary
    except Exception as exc:  # noqa: BLE001 - must not kill the worker's loop
        log.warning("threat refresh failed (%s)", _describe(exc))
        return None


async def _refresh_loop(ctx: AppContext, interval_seconds: float) -> None:
    await asyncio.sleep(STARTUP_DELAY_SECONDS)
    # With Redis every worker polls the lock often (whoever comes first after it expires
    # runs, so a dead worker can't stall the schedule by more than one poll). Without
    # Redis, just run once per interval.
    poll = min(interval_seconds, LOCK_POLL_SECONDS) if ctx.redis is not None else interval_seconds
    while True:
        await run_scheduled(ctx, interval_seconds)
        await asyncio.sleep(poll)


def start_background(ctx: AppContext) -> "asyncio.Task | None":
    """Called once per worker at startup (lifespan). Returns the refresh loop task (cancelled
    at shutdown), or None when there is nothing to run: THREAT_REFRESH_HOURS <= 0, or on
    Vercel, where no process lives between requests and the daily cron does this instead."""
    hours = ctx.settings.threat_refresh_hours
    if ctx.settings.vercel or hours <= 0:
        return None
    return asyncio.create_task(_refresh_loop(ctx, hours * 3600), name="threat-refresh")
