"""Attach verified custom domains to the Vercel project (M7 feature D).

Why: on Vercel, a hostname is served only once it has been added to the Vercel project.
The app's own DNS check (TXT `_shrt-verify.<host>` + CNAME) proves that the user controls
the name. This module then adds the name to the project through the Vercel REST API, so a
domain the app calls "verified" is one that Vercel will actually serve.

Off unless both VERCEL_API_TOKEN and VERCEL_PROJECT_ID are set. Vercel sets
VERCEL_PROJECT_ID itself, so on Vercel the token alone switches this on. Docker deploys and
the test suite never call the API.

How attach() failures reach the user (as HTTPException; the domain stays unverified in the
app, so it serves nothing):
- 422  Vercel wants one more TXT record to prove ownership. The message names the record.
- 409  The name is already attached to another Vercel project.
- 502  Vercel could not be reached, or refused the request: bad token, missing team id,
       rate limit, 5xx, a body that isn't JSON.

The token is a SecretStr. Its value is read in one place (`_headers`), and nothing here logs
request headers. Logs carry the status code plus Vercel's error code and message, never the
token.

Backfill for domains verified before this feature shipped (they were attached by hand):
    python -m app.vercel_domains --backfill [--dry-run]
"""

import argparse
import asyncio
import logging
import sys
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .config import Settings, get_settings
from .context import AppContext
from .db import Database
from .models import Domain

log = logging.getLogger(__name__)

API = "https://api.vercel.com"
# These mean something is wrong with our token, account or quota, never with the user's
# DNS. The user can't fix them, so they always become 502 and never 422 "add a record".
ACCOUNT_ERRORS = {401, 402, 403, 429}


class VercelError(Exception):
    """Vercel was unreachable or gave an answer we can't act on. `status` is what the app
    returns, and str(e) is shown to the user. Both are built only from the status code and
    Vercel's error code, so the token can never end up in them."""

    status = 502


class VercelConflict(VercelError):
    status = 409  # the name is attached to another Vercel project


class VercelNeedsRecord(VercelError):
    status = 422  # Vercel's ownership challenge (a TXT record) isn't met yet


def enabled(settings: Settings) -> bool:
    return settings.vercel_api_token is not None and settings.vercel_project_id is not None


class VercelDomains:
    """The four project-domain endpoints this feature uses, bound to one project.

    Built from (settings, http) rather than the whole AppContext, so the backfill CLI can
    use it without building an app."""

    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self.settings = settings
        self.http = http
        # A team project needs ?teamId= on every call. Without it Vercel looks the project
        # up in the token owner's personal account and answers 404 or 403.
        self.params = {"teamId": settings.vercel_team_id} if settings.vercel_team_id else {}

    def _url(self, version: str, hostname: str | None = None, suffix: str = "") -> str:
        # The app has already normalised hostnames (lowercase ASCII/punycode). We quote them
        # with safe="" anyway, so a "/", "?" or "#" in a value could never point the request
        # at a different endpoint. The project id gets the same treatment.
        url = f"{API}/{version}/projects/{quote(self.settings.vercel_project_id, safe='')}"
        url += "/domains"
        if hostname is not None:
            url += "/" + quote(hostname, safe="")
        return url + suffix

    def _headers(self) -> dict[str, str]:
        # The only place the token's value is read. Never log this dict.
        token = self.settings.vercel_api_token.get_secret_value()
        return {"Authorization": f"Bearer {token}"}

    async def _send(
        self, method: str, url: str, op: str, hostname: str, body: dict | None = None
    ) -> httpx.Response:
        try:
            return await self.http.request(
                method, url, params=self.params, json=body, headers=self._headers()
            )
        except httpx.HTTPError as e:
            # Timeouts, refused connections, TLS errors. Only the exception type is logged
            # and shown. "from None": callers don't need the httpx exception, and it holds
            # the request (Authorization header included), so we don't pass it along.
            log.warning("vercel: %s %s failed: %s", op, hostname, type(e).__name__)
            raise VercelError(
                f"could not reach the Vercel API ({type(e).__name__}); try again later"
            ) from None

    async def get(self, hostname: str) -> dict | None:
        """The project domain, or None when it isn't on the project (404)."""
        r = await self._send("GET", self._url("v9", hostname), "get", hostname)
        if r.status_code == 404:
            # A wrong project id or a missing team id also gives 404 here. That still fails
            # loudly: the add that follows gets a 404 too, which becomes a 502.
            return None
        if r.status_code != 200:
            raise _unexpected(r, "get", hostname)
        return _domain(r, "get", hostname)

    async def add(self, hostname: str) -> dict:
        r = await self._send("POST", self._url("v10"), "add", hostname, {"name": hostname})
        if r.status_code == 200:
            return _domain(r, "add", hostname)
        if r.status_code == 409:
            # Attached to another project, in this account or someone else's. Whoever
            # controls that project has to remove it first; retrying from here can't help.
            # Vercel's wording goes to the log. The user gets a fixed message that says
            # nothing about the other project.
            code, message = _vercel_error(r)
            log.warning("vercel: add %s -> 409 %s: %s", hostname, code or "-", message or "-")
            raise VercelConflict(
                f"{hostname} is already used by another Vercel project; remove it there "
                "first, then verify again"
            )
        if r.status_code == 400:
            # Vercel answers 400 when the name is already on THIS project, which happens
            # when two verify clicks race. We don't match Vercel's message text, which can
            # change. We just read the domain again: if it's there, it's ours.
            existing = await self.get(hostname)
            if existing is not None:
                return existing
        raise _unexpected(r, "add", hostname)

    async def verify(self, hostname: str) -> dict | None:
        """Ask Vercel to check its ownership challenge again. Returns the domain on 200,
        or None while the challenge isn't met. Vercel signals that with a 4xx whose exact
        code isn't part of the documented API, so we don't depend on it."""
        r = await self._send("POST", self._url("v9", hostname, "/verify"), "verify", hostname)
        if r.status_code == 200:
            return _domain(r, "verify", hostname)
        if not 400 <= r.status_code < 500 or r.status_code in ACCOUNT_ERRORS:
            raise _unexpected(r, "verify", hostname)
        code, _ = _vercel_error(r)
        log.info("vercel: verify %s not yet satisfied (%s %s)", hostname, r.status_code, code)
        return None

    async def remove(self, hostname: str) -> str:
        r = await self._send("DELETE", self._url("v9", hostname), "remove", hostname)
        if r.status_code in (200, 204):
            return "removed"
        if r.status_code == 404:
            return "was not on the project"  # e.g. removed by hand: the state we wanted
        raise _unexpected(r, "remove", hostname)


def _vercel_error(r: httpx.Response) -> tuple[str, str]:
    """(code, message) from Vercel's `{"error": {"code": …, "message": …}}`, or "" for each
    when the body has a different shape. Capped, because they end up in logs."""
    try:
        err = r.json().get("error")
    except (ValueError, AttributeError):  # not JSON, or JSON that isn't an object
        return "", ""
    if not isinstance(err, dict):
        return "", ""
    return str(err.get("code") or "")[:100], str(err.get("message") or "")[:300]


def _unexpected(r: httpx.Response, op: str, hostname: str) -> VercelError:
    code, message = _vercel_error(r)
    log.warning(
        "vercel: %s %s -> HTTP %s %s: %s", op, hostname, r.status_code, code or "-",
        message or "-",
    )
    # The user sees only the status and Vercel's error code. That's enough for the
    # operator to find the matching log line, and it can't include anything secret.
    suffix = f", {code}" if code else ""
    return VercelError(f"Vercel API error (HTTP {r.status_code}{suffix}); try again later")


def _domain(r: httpx.Response, op: str, hostname: str) -> dict:
    try:
        data = r.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        log.warning("vercel: %s %s -> HTTP %s with a non-JSON body", op, hostname, r.status_code)
        raise VercelError("Vercel API error (invalid response); try again later")
    return data


def _text(value: Any) -> str:
    # Vercel's values are shown to the user as plain text (React escapes them). The cap
    # only stops an unexpected response from producing a huge message.
    return str(value).strip()[:255]


def challenge_message(hostname: str, challenges: Any) -> str:
    """One readable line naming the DNS record(s) Vercel wants. The frontend shows
    `detail` as plain text, so this is a string and not a structure. The record comes
    before the closing advice, after a dash, so no punctuation sticks to the value someone
    copies."""
    records = [
        f"{_text(c.get('type') or 'TXT')} {_text(c['domain'])} = {_text(c['value'])}"
        for c in (challenges if isinstance(challenges, list) else [])
        if isinstance(c, dict) and c.get("domain") and c.get("value")
    ]
    if not records:
        return (
            f"Vercel has not verified {hostname} yet and did not name a DNS record to add; "
            "try again in a few minutes"
        )
    if len(records) == 1:
        return (
            f"Vercel needs one more DNS record before it can serve {hostname}: {records[0]}"
            " — add it, then verify again"
        )
    # Vercel's docs: completing ANY ONE of the listed challenges verifies the domain.
    return (
        f"Vercel needs one of these DNS records before it can serve {hostname}: "
        + "; ".join(records) + " — add one, then verify again"
    )


async def ensure_attached(api: VercelDomains, hostname: str) -> str:
    """Make sure `hostname` is on the project AND verified by Vercel. Returns what was
    done, for logs and the backfill output. Raises VercelError (409/422/502) otherwise."""
    domain = await api.get(hostname)
    action = "already attached"
    if domain is None:
        domain = await api.add(hostname)
        action = "added to the project"
    if domain.get("verified") is True:
        return action
    # On the project, but Vercel wants its own proof of ownership. That typically happens
    # when the name, or its apex, is used by another Vercel account. Vercel won't serve the
    # name until then. Ask it to check now, in case the user already added the record.
    checked = await api.verify(hostname)
    if checked is not None and checked.get("verified") is True:
        return f"{action}, verified by Vercel"
    # We don't remove the domain from the project here. Vercel's challenge value is tied to
    # the pending entry, so the record the user adds next has to match the same entry on
    # their next try. The challenge doesn't change between our calls, so the newest
    # response we hold has the current list.
    raise VercelNeedsRecord(challenge_message(hostname, (checked or domain).get("verification")))


async def attach(ctx: AppContext, hostname: str) -> None:
    """Called by POST /domains/{id}/verify after the DNS check passed and BEFORE the domain
    is marked verified. Raises HTTPException (422 / 409 / 502) to keep it unverified.

    Each call is bounded by HTTP_TIMEOUT_SECONDS, and there are at most four of them (get,
    add, a re-get after a racing add, verify), all in the user's request. That's acceptable
    for a button someone clicks once per domain. The alternative, a background job, would
    need a "pending" state the app doesn't have."""
    if not enabled(ctx.settings):
        return
    try:
        action = await ensure_attached(VercelDomains(ctx.settings, ctx.http), hostname)
    except VercelError as e:
        raise HTTPException(e.status, str(e)) from None
    log.info("vercel: %s %s", hostname, action)


async def detach(ctx: AppContext, hostname: str) -> None:
    """Called by DELETE /domains/{id} after the local delete, as a background task, only
    for domains that were verified. Never raises: the 204 has already been sent, and an
    exception here would only become an unhandled error in the server log."""
    if not enabled(ctx.settings):
        return
    if hostname in ctx.primary_hosts:
        # main.py can't pass these (the primary host and Vercel's aliases can't be
        # registered as custom domains). But removing one would take the whole service
        # offline, so we check again here, where the damage would happen.
        log.error("vercel: refusing to detach %s: it is this service's own host", hostname)
        return
    try:
        result = await VercelDomains(ctx.settings, ctx.http).remove(hostname)
    except VercelError as e:
        # Already logged with the status and Vercel's code. Until someone removes it, Vercel
        # keeps routing the name here. Its short codes 404 (the host is gone from the DB),
        # but the SPA and API answer as they do on any unknown host. Hence the loud hint.
        log.warning("vercel: could not detach %s (%s); remove it in the dashboard", hostname, e)
        return
    except Exception:
        log.exception("vercel: detaching %s failed unexpectedly", hostname)
        return
    log.info("vercel: detach %s: %s", hostname, result)


# --- backfill CLI -----------------------------------------------------------------------


async def backfill(
    settings: Settings,
    http: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    dry_run: bool = False,
    out: Callable[[str], None] = print,
) -> int:
    """Attach every verified custom domain. Prints one line per domain and returns the
    number of failures.

    `verified_at` is never changed, even when attaching fails. Those domains were attached
    by hand (the README said to) and may well be serving right now, so un-verifying them
    would break live links to fix a bookkeeping problem. The operator reads the output and
    decides."""
    api = VercelDomains(settings, http)
    async with sessionmaker() as s:
        hosts = list(await s.scalars(
            select(Domain.hostname)
            .where(Domain.owner_id.is_not(None), Domain.verified_at.is_not(None))
            .order_by(Domain.hostname)
        ))
    # The session is closed before any HTTP call, so a slow API never holds a DB connection.
    failures = 0
    for host in hosts:
        try:
            result = await (_describe(api, host) if dry_run else ensure_attached(api, host))
        except VercelError as e:
            failures += 1
            result = f"FAILED ({e.status}) {e}"
        out(f"{host}: {result}")
    note = " (dry run: nothing changed)" if dry_run else ""
    out(f"{len(hosts)} verified custom domain(s), {failures} failed{note}")
    return failures


async def _describe(api: VercelDomains, hostname: str) -> str:
    """Dry run: a read-only GET that reports what a real run would do."""
    domain = await api.get(hostname)
    if domain is None:
        return "not on the project (would add)"
    if domain.get("verified") is True:
        return "already attached"
    return "on the project but not verified by Vercel (would ask Vercel to verify)"


async def run_backfill(
    settings: Settings, dry_run: bool, transport: httpx.AsyncBaseTransport | None = None
) -> int:
    """`transport`: tests pass an httpx.MockTransport. Otherwise this uses the real network,
    with the same timeout and no-redirect policy as the app's client."""
    db = Database(
        settings.database_url,
        pgbouncer=settings.db_pgbouncer,
        null_pool=settings.db_pool == "null",
    )
    try:
        async with httpx.AsyncClient(
            timeout=settings.http_timeout_seconds, follow_redirects=False, transport=transport
        ) as http:
            return await backfill(settings, http, db.sessionmaker, dry_run=dry_run)
    finally:
        await db.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.vercel_domains",
        description="Attach verified custom domains to the Vercel project.",
    )
    parser.add_argument(
        "--backfill", action="store_true",
        help="attach every verified custom domain (for domains verified before this feature)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="only read from Vercel and report",
    )
    args = parser.parse_args(argv)
    if not args.backfill:
        parser.print_help()
        return 2
    settings = get_settings()
    if not enabled(settings):
        print("VERCEL_API_TOKEN and VERCEL_PROJECT_ID must both be set", file=sys.stderr)
        return 2
    return 1 if asyncio.run(run_backfill(settings, args.dry_run)) else 0


if __name__ == "__main__":
    sys.exit(main())
