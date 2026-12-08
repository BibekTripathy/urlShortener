"""Outgoing email: message building, two senders and a fire-and-forget helper.

Why a Protocol and two senders: production sends through Resend, but dev and CI must never
reach the network (or write working reset links to a log). `make_sender` picks Resend only
when both the API key and a From address are configured; otherwise the `ConsoleSender` logs a
one-line note. Tests inject a recording sender through `create_app(email_sender=...)`.

`EmailSender.delivers` says whether a real mailbox receives the message. It drives the
default for "is email verification required" (config `REQUIRE_VERIFIED_EMAIL`): requiring
verification when no mail can be sent would lock every new user out.
"""

import html
import logging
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
    """Sends through the Resend HTTP API, using the app's shared outbound client."""

    delivers = True

    def __init__(self, api_key: str, sender: str, http: httpx.AsyncClient) -> None:
        self._api_key, self._from, self._http = api_key, sender, http

    async def send(self, msg: Email) -> None:
        # Never log the key or the body: both are secrets in practice.
        response = await self._http.post(
            RESEND_URL,
            headers={"Authorization": f"Bearer {self._api_key}"},
            json={
                "from": self._from, "to": [msg.to], "subject": msg.subject,
                "html": msg.html, "text": msg.text,
            },
        )
        response.raise_for_status()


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
