"""Malicious-URL scanning (M7 feature A).

FOUNDATION STUB. The hooks below are already wired into main.py / redirect.py with these
exact signatures; feature A replaces the bodies (and may add anything else to this module).
Until then nothing is ever flagged, and flagged links (which can't exist yet) get a plain
403 page.
"""

import asyncio
from typing import NamedTuple

from fastapi import APIRouter, Request
from fastapi.responses import Response

from .cache import CachedLink
from .context import AppContext
from .pages import html_page
from .service import LinkError

# Routes (e.g. the Vercel Cron refresh endpoint). Included by create_app before /{code}.
router = APIRouter()


class Verdict(NamedTuple):
    """Why a URL is considered malicious."""

    source: str  # e.g. "URLhaus", "Google Safe Browsing"
    threat: str  # e.g. "malware_download", "SOCIAL_ENGINEERING"

    @property
    def reason(self) -> str:
        """Stored in links.flag_reason and shown in the UI."""
        return f"{self.source}: {self.threat}"


async def scan_urls(ctx: AppContext, urls: list[str]) -> dict[str, Verdict]:
    """Check many URLs in one batch. Returns ONLY the flagged ones, keyed by the input
    string exactly as given. Must fail open: on any feed / API error, log and treat the
    URL as clean (never raise)."""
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


async def flagged_response(ctx: AppContext, request: Request, entry: CachedLink) -> Response:
    """What GET /{code} serves for a flagged link: a 403 page with no way through (no
    link to the target, not even as text)."""
    return html_page(403, "Link disabled", "<h1>Link disabled</h1>")


def start_background(ctx: AppContext) -> "asyncio.Task | None":
    """Called once per worker at startup (lifespan). Return a task to be cancelled at
    shutdown, or None when there is nothing to run (e.g. on Vercel)."""
    return None
