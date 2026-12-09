"""Outgoing email: message building, two senders and a fire-and-forget helper.

Why a Protocol and two senders: production sends through Resend, but dev and CI must never
reach the network (or write working reset links to a log). `make_sender` picks Resend only
when both the API key and a From address are configured; otherwise the `ConsoleSender` logs a
one-line note. Tests inject a recording sender through `create_app(email_sender=...)`.

`EmailSender.delivers` says whether a real mailbox receives the message. It drives the
default for "is email verification required" (config `REQUIRE_VERIFIED_EMAIL`): requiring
verification when no mail can be sent would lock every new user out.
"""

import asyncio
import html
import logging
import math
import random
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

import httpx
from fastapi import BackgroundTasks

from . import observability
from .config import Settings

# Not `__name__`: the logger name is part of the operator-facing contract (README).
log = logging.getLogger("shrt.email")

RESEND_URL = "https://api.resend.com/emails"
KINDS = ("verify", "reset", "password_changed", "2fa_enabled", "2fa_disabled", "link_disabled")


@dataclass(frozen=True)
class Email:
    kind: str  # one of KINDS: also the metric label, so keep it a bounded set
    to: str
    subject: str
    text: str
    html: str


class EmailSender(Protocol):
    delivers: bool  # True = a real mailbox receives the message

    async def send(self, msg: Email) -> None:
        """Send or raise. Callers that must not fail use `send_in_background`."""
        ...


class ConsoleSender:
    """Logs that a message would have been sent, never what it said.

    Message bodies hold working verify / reset links. A deployment without a mail key (the
    Docker default) would otherwise write usable account-takeover tokens into its logs, so
    the body is logged only when LOG_EMAIL_BODIES is on (local development)."""

    delivers = False

    def __init__(self, log_bodies: bool = False) -> None:
        self.log_bodies = log_bodies

    async def send(self, msg: Email) -> None:
        domain = msg.to.rpartition("@")[2]  # the address itself is personal data
        log.info("email kind=%s to_domain=%s subject=%r", msg.kind, domain, msg.subject)
        if self.log_bodies:
            log.info("email body (LOG_EMAIL_BODIES):\n%s", msg.text)


class ResendSender:
    """Sends through the Resend HTTP API, using the app's shared outbound client.

    Transient failures are retried with jittered exponential backoff. Every `send()` call
    makes one `Idempotency-Key` and reuses it (with a byte-identical body) on each retry, so
    Resend delivers the email at most once even when a timeout hides a request that did go
    through. A fresh key per call keeps two deliberate sends of the same message distinct.

    Worst case, with the defaults: 3 attempts, each bounded by the client timeout
    (HTTP_TIMEOUT_SECONDS, 10s), plus two waits of at most `max_delay` (5s) each, which is what
    a `Retry-After` is capped at (backoff alone is at most 0.5s + 1s). That is roughly
    3 x 10s + 2 x 5s = 40s. Roughly, because httpx applies the timeout per phase (connect,
    write, read, pool), not to the request as a whole. The serverless function's maximum
    duration has to allow it, since this runs in a background task. A `Retry-After` longer
    than `max_delay` is not waited for: the send fails instead."""

    delivers = True

    # Statuses worth another try. A 429 or 409 is judged by the error name as well.
    _RETRY_STATUS = frozenset({500, 502, 503, 504})
    # Quota errors reset hours or days later; a reused key with another body never succeeds.
    _FINAL_NAMES = frozenset({
        "daily_quota_exceeded", "monthly_quota_exceeded", "invalid_idempotent_request",
    })

    def __init__(
        self,
        api_key: str,
        sender: str,
        http: httpx.AsyncClient,
        *,
        max_attempts: int = 3,
        base_delay: float = 0.5,
        max_delay: float = 5.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[], float] = random.random,  # injected so tests are deterministic
    ) -> None:
        if max_attempts < 1:  # the loop would never run and send() would "succeed" silently
            raise ValueError("max_attempts must be at least 1")
        if base_delay < 0 or max_delay < 0:
            raise ValueError("base_delay and max_delay must not be negative")
        self._api_key, self._from, self._http = api_key, sender, http
        self._max_attempts, self._base_delay, self._max_delay = max_attempts, base_delay, max_delay
        self._sleep, self._rand = sleep, rand

    async def send(self, msg: Email) -> None:
        # Never log the key or the body: both are secrets in practice.
        key = f"{msg.kind}/{uuid.uuid4()}"
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = await self._http.post(
                    RESEND_URL,
                    headers={"Authorization": f"Bearer {self._api_key}", "Idempotency-Key": key},
                    json={
                        "from": self._from, "to": [msg.to], "subject": msg.subject,
                        "html": msg.html, "text": msg.text,
                    },
                )
                response.raise_for_status()
                return
            except httpx.HTTPStatusError as exc:
                error, reason = exc, str(exc.response.status_code)
                delay = self._status_delay(exc.response, attempt)
            except httpx.TransportError as exc:  # timeouts and connect errors: safe via the key
                error, reason, delay = exc, type(exc).__name__, self._backoff(attempt)
            if delay is None or attempt == self._max_attempts:
                raise error
            log.warning(
                "email send retry kind=%s attempt=%d/%d reason=%s delay=%.1fs",
                msg.kind, attempt, self._max_attempts, reason, delay,
            )
            await self._sleep(delay)

    def _backoff(self, attempt: int) -> float:
        jitter = 0.5 + self._rand() / 2  # 0.5..1.0 of the step, so clients do not retry in sync
        return min(self._base_delay * 2 ** (attempt - 1) * jitter, self._max_delay)

    def _status_delay(self, response: httpx.Response, attempt: int) -> float | None:
        """Seconds to wait before retrying this response, or None if it should not be retried."""
        status = response.status_code
        name = _error_name(response)
        if name in self._FINAL_NAMES:
            return None
        # Unknown 429: Resend's per-second rate limit is the common case. Unknown 409: be safe.
        if status == 409 and name != "concurrent_idempotent_requests":
            return None
        if status not in self._RETRY_STATUS and status not in (409, 429):
            return None
        wait = _retry_after(response)
        if wait is None:
            return self._backoff(attempt)
        return wait if wait <= self._max_delay else None  # too long to hold a function open


def _error_name(response: httpx.Response) -> str | None:
    """The `name` of Resend's error body; None for a missing, non-JSON or odd body."""
    try:
        name = response.json().get("name")
    except (ValueError, AttributeError):
        return None
    return name if isinstance(name, str) else None


def _retry_after(response: httpx.Response) -> float | None:
    """The Retry-After header in seconds, or None unless it is a finite number >= 0."""
    try:
        wait = float(response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return wait if math.isfinite(wait) and wait >= 0 else None


def make_sender(settings: Settings, http: httpx.AsyncClient) -> EmailSender:
    if settings.email_configured:
        assert settings.resend_api_key is not None  # narrowed by email_configured
        return ResendSender(
            settings.resend_api_key.get_secret_value(), settings.email_from.strip(), http
        )
    if settings.resend_api_key is not None:
        log.warning("RESEND_API_KEY is set but EMAIL_FROM is empty: emails are not sent")
    return ConsoleSender(settings.log_email_bodies)


def link_url(settings: Settings, path: str, **query: str) -> str:
    """An absolute link into the web app, built from BASE_URL (never from a request Host:
    that header is attacker-controlled, and these links go into emails)."""
    url = settings.base_url.rstrip("/") + path
    return f"{url}?{urlencode(query)}" if query else url


def build(
    kind: str,
    to: str,
    subject: str,
    paragraphs: list[str],
    button: tuple[str, str] | None = None,
) -> Email:
    """A plain-text and an HTML body from the same paragraphs. `button` is (label, url);
    build urls with `link_url`. Every dynamic value is HTML-escaped, so an email address or
    a link reason containing markup cannot inject anything into the HTML part."""
    text_parts = list(paragraphs)
    html_parts = [f'<p style="margin:0 0 16px">{html.escape(p)}</p>' for p in paragraphs]
    if button is not None:
        label, url = button
        text_parts.append(f"{label}: {url}")
        html_parts.append(
            f'<p style="margin:0 0 16px"><a href="{html.escape(url, quote=True)}" '
            'style="display:inline-block;padding:10px 16px;border-radius:8px;'
            'background:#2563eb;color:#ffffff;text-decoration:none;font-weight:600">'
            f"{html.escape(label)}</a></p>"
            f'<p style="margin:0 0 16px;font-size:13px;color:#555">If the button does not '
            f"work, open this link: {html.escape(url)}</p>"
        )
    body_html = (
        '<div style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;font-size:15px;'
        f'line-height:1.5;color:#111;max-width:520px">{"".join(html_parts)}</div>'
    )
    return Email(kind, to, subject, "\n\n".join(text_parts), body_html)


async def _send_quietly(sender: EmailSender, msg: Email) -> None:
    try:
        await sender.send(msg)
    except Exception as exc:  # noqa: BLE001 - a mail failure must never change a response
        # Exception type only: the message can carry the address or an API response body.
        log.warning("email send failed kind=%s error=%s", msg.kind, type(exc).__name__)
        observability.email_failed(msg.kind)


def send_in_background(background: BackgroundTasks, sender: EmailSender, msg: Email) -> None:
    """Send after the response, swallowing failures. Doing it after the response also keeps
    the response time identical whether or not an email goes out (no account probing)."""
    background.add_task(_send_quietly, sender, msg)
