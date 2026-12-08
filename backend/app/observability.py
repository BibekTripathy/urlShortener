"""Observability hooks: structured logs, request IDs and Prometheus metrics (agent E).

FOUNDATION STUB. Every function here is a no-op with its final signature. The call sites
are already placed in the code (see the table below), so agent E only replaces the bodies:
no other module has to change, and no feature agent has to know what is measured.

Call sites (re-locate by grep for `observability.`):
- `install`           main.create_app, right after the custom-host middleware, so it ends up
                      the OUTERMOST middleware (the request ID is visible to everything).
- `observe_limiter`   main.create_app, wrapping each limiter as it is built.
- `cache_lookup`      resolve.live_entry: hit when the cache answered, miss on the DB fallback.
- `redirect_outcome`  resolve.live_entry (404, 410), threats.flagged_response (403),
                      protect.limited_response (410 / redirect), protect.unlock ("unlock"),
                      redirect.redirect ("redirect").
- `click_flush`       clicks.write_batch and clicks.write_click.
- `threat_scan`       threats.refresh_and_rescan, once per run.
- `email_failed`      email.send_in_background, in its except block.
- `annotate`          access.session_principal (user_id) and the API-key path (api_key_id).

Label values must stay bounded (fixed enums, route templates), never raw paths or user input.
"""

from typing import TYPE_CHECKING, Literal

from fastapi import FastAPI, Request

from .ratelimit import Limiter

if TYPE_CHECKING:  # context.py imports email.py which imports this module
    from .context import AppContext

# E maps "redirect" to hit / miss using what `cache_lookup` recorded for the same request.
Outcome = Literal["redirect", "404", "410", "403", "unlock"]


def install(app: FastAPI, ctx: "AppContext") -> None:
    """E: logging config, request-ID + access-log middleware, and the /metrics route
    (registered only when `ctx.settings.metrics_token` is set and not on Vercel)."""


def annotate(request: Request, **fields: object) -> None:
    """E: attach fields (`user_id`, `api_key_id`, `code`, ...) to this request's log line."""


def cache_lookup(request: Request, hit: bool) -> None:
    """E: one redirect-cache lookup (feeds the hit ratio)."""


def redirect_outcome(request: Request, outcome: Outcome) -> None:
    """E: how a redirect request ended (counter + log field)."""


def click_flush(batch_size: int, lag_seconds: float | None) -> None:
    """E: one click batch was written. `lag_seconds` = now - the oldest event in the batch
    (None when the batch had no events, only counter increments)."""


def threat_scan(*, scanned: int, flagged: int, unflagged: int, errors: int, partial: bool) -> None:
    """E: one threat refresh + rescan finished (the same summary the cron / scheduled logs use)."""


def email_failed(kind: str) -> None:
    """E: an email of this kind failed to send (the failure itself is swallowed)."""


def observe_limiter(limiter: Limiter, name: str) -> Limiter:
    """E: wrap `limiter` so every rejected `allow` is counted under `name` ("links", "auth",
    "email", "report"). Returns the limiter unchanged until then."""
    return limiter
