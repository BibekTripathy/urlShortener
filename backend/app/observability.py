"""Observability: structured access logs, request IDs and Prometheus metrics (M8 E).

The hooks keep the signatures the foundation froze, and their call sites are plain
one-liners in the feature code, so no feature module knows what is measured or how.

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

Per-request state lives in `scope["shrt_obs"]`, a dict the middleware creates. Every Request
object built for one call shares the scope, and a nested dict survives a middleware that
copies the scope, so a hook can reach it from any `Request`.

Label values must stay bounded (fixed enums, route templates), never raw paths or user input.
"""

import hmac
import logging
import re
import time
import uuid
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import logs
from .ratelimit import Limiter

if TYPE_CHECKING:  # context.py imports email.py which imports this module
    from .context import AppContext
    from .metrics import Metrics

log = logging.getLogger("shrt.access")
err_log = logging.getLogger("shrt.errors")

# E maps "redirect" to hit / miss using what `cache_lookup` recorded for the same request.
Outcome = Literal["redirect", "404", "410", "403", "unlock"]

_KEY = "shrt_obs"  # the scope key holding the per-request dict
REQUEST_ID_HEADER = "X-Request-ID"
QUIET_ROUTES = frozenset({"/healthz", "/metrics"})  # probes and scrapes: DEBUG, not INFO
# Fields annotate() may not overwrite: the middleware sets them itself.
_RESERVED = frozenset({"request_id", "method", "route", "status", "duration_ms", "outcome"})

# The metrics of the app most recently built. Hooks that get no Request (click flush, email
# failure, ...) have nowhere else to look; production runs one app per process, and tests
# build apps one after another.
_metrics: "Metrics | None" = None


def _state(request: Request) -> dict[str, Any] | None:
    return request.scope.get(_KEY)


def request_id_of(request: Request) -> str | None:
    state = _state(request)
    return state["request_id"] if state else None


def choose_request_id(headers: dict[str, str], *, trust_vercel: bool) -> str:
    """Order: Vercel's own `x-vercel-id` (only on Vercel, where the edge sets it and a client
    cannot reach us any other way), else a valid incoming `X-Request-ID`, else a new one.
    A client-supplied ID is never trusted blindly: it ends up in every log line and in a
    response header, so it must match the narrow pattern in logs.REQUEST_ID_RE."""
    if trust_vercel:
        vid = headers.get("x-vercel-id")
        if vid is not None and logs.VERCEL_ID_RE.fullmatch(vid):
            return vid
    incoming = headers.get("x-request-id")
    if incoming is not None and logs.valid_request_id(incoming):
        return incoming
    return uuid.uuid4().hex


class AccessLogMiddleware:
    """Pure ASGI, deliberately not BaseHTTPMiddleware: that one runs the app in a separate
    task, which breaks BackgroundTasks and cancellation (the click write and the emails run
    as background tasks, after the response). Here the request ID, the status and the log
    line are plain bookkeeping around the ONE call to the app."""

    def __init__(self, app: ASGIApp, *, trust_vercel: bool, metrics: "Metrics | None") -> None:
        self.app, self.trust_vercel, self.metrics = app, trust_vercel, metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # lifespan, websocket
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        rid = choose_request_id(headers, trust_vercel=self.trust_vercel)
        state: dict[str, Any] = {"request_id": rid, "cache_hit": None, "outcome": None}
        scope[_KEY] = state
        token = logs.current_request_id.set(rid)
        status = 0

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = rid
            await send(message)

        start = time.perf_counter()
        try:
            await self.app(scope, receive, send_with_id)
        except BaseException:
            # The catch-all handler (ServerErrorMiddleware, outside us) turns this into a
            # 500 response; here we only make sure the access line says so.
            if status == 0:
                status = 500
            raise
        finally:
            try:
                self._record(scope, state, status or 500, time.perf_counter() - start)
            finally:
                logs.current_request_id.reset(token)

    def _record(self, scope: Scope, state: dict[str, Any], status: int, seconds: float) -> None:
        route = getattr(scope.get("route"), "path", None) or "unmatched"
        method = scope["method"]
        fields: dict[str, Any] = {
            "request_id": state["request_id"],
            "method": method[:16],
            "route": route,
        }
        # The short code of a redirect, from the matched path parameter. It is not a secret
        # (it is in every short URL); the raw path is never logged otherwise.
        if route == "/{code}" and state.get("outcome") is not None:
            code = scope.get("path_params", {}).get("code")
            if isinstance(code, str):
                fields["code"] = code[:64]
        fields["status"] = status
        fields["duration_ms"] = round(seconds * 1000, 2)
        for key, value in state.items():
            if key not in _RESERVED and key != "cache_hit" and value is not None:
                fields[key] = value
        if state.get("outcome") is not None:
            fields["outcome"] = state["outcome"]
        if route in QUIET_ROUTES:
            level = logging.DEBUG
        elif status >= 500:
            level = logging.ERROR
        else:
            level = logging.INFO
        log.log(level, "request", extra=fields)
        if self.metrics is not None:
            from .metrics import bounded_method, status_class

            self.metrics.http_duration.labels(
                bounded_method(method), route, status_class(status)
            ).observe(seconds)


# --- 5xx bodies ------------------------------------------------------------------------------

async def _unhandled(request: Request, exc: Exception) -> Response:
    """The catch-all: a JSON body with the request ID (so a user can quote it and an
    operator can grep the log for it), never the exception text."""
    rid = request_id_of(request) or uuid.uuid4().hex
    # exc_info: the traceback goes to the log (sanitised by the formatter), not the client.
    err_log.error("unhandled exception", exc_info=exc, extra={"request_id": rid})
    return JSONResponse(
        {"detail": "internal server error", "request_id": rid}, status_code=500,
        headers={REQUEST_ID_HEADER: rid},
    )


async def _http_exception(request: Request, exc: Any) -> Response:
    """4xx unchanged (FastAPI's own handler); a 5xx HTTPException also gets `request_id`."""
    if exc.status_code < 500:
        return await http_exception_handler(request, exc)
    body = {"detail": exc.detail, "request_id": request_id_of(request)}
    return JSONResponse(body, status_code=exc.status_code, headers=exc.headers)


# --- /metrics --------------------------------------------------------------------------------

def _register_metrics_route(app: FastAPI, token: str, metrics: "Metrics") -> None:
    from .metrics import CONTENT_TYPE_LATEST, render

    expected = token.encode()

    async def scrape(request: Request) -> Response:
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        # compare_digest: constant time, so the token cannot be guessed byte by byte.
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            given.strip().encode(), expected
        ):
            return Response("unauthorized", status_code=401, headers={"WWW-Authenticate": "Bearer"})
        return Response(render(metrics.registry), media_type=CONTENT_TYPE_LATEST)

    app.add_api_route("/metrics", scrape, methods=["GET"], include_in_schema=False)


def install(app: FastAPI, ctx: "AppContext") -> None:
    """Logging config, request-ID + access-log middleware, the catch-all 5xx handlers and
    the /metrics route (only when `ctx.settings.metrics_token` is set and not on Vercel)."""
    global _metrics
    settings = ctx.settings
    logs.configure_logging(settings.log_level)

    metrics = None
    token = settings.metrics_token.get_secret_value() if settings.metrics_token else ""
    if token and settings.vercel:
        # Counters live in one of many serverless instances that are frozen or discarded at
        # any moment: a scrape would see a random one. On Vercel the access-log lines ARE
        # the metrics (query them in the log drain).
        logging.getLogger("shrt.metrics").info(
            "metrics disabled on Vercel: per-instance counters are meaningless, "
            "use the structured logs"
        )
    elif token:
        from .metrics import Metrics

        metrics = Metrics()
        _register_metrics_route(app, token, metrics)
    _metrics = metrics
    app.state.metrics = metrics

    app.add_exception_handler(Exception, _unhandled)
    app.add_exception_handler(HTTPException, _http_exception)
    # Added last in create_app, so this is the outermost user middleware: the request ID
    # exists before CORS, the host guard or any route runs.
    app.add_middleware(AccessLogMiddleware, trust_vercel=settings.vercel, metrics=metrics)


# --- hooks (signatures frozen by the foundation) ----------------------------------------------

def annotate(request: Request, **fields: object) -> None:
    """Attach fields (`user_id`, `api_key_id`, ...) to this request's log line."""
    state = _state(request)
    if state is not None:
        state.update({k: v for k, v in fields.items() if k not in _RESERVED})


def cache_lookup(request: Request, hit: bool) -> None:
    """One redirect-cache lookup (feeds the hit ratio)."""
    state = _state(request)
    if state is not None:
        state["cache_hit"] = hit
    if _metrics is not None:
        _metrics.cache_lookups.labels("hit" if hit else "miss").inc()


def redirect_outcome(request: Request, outcome: Outcome) -> None:
    """How a redirect request ended. "redirect" becomes hit or miss from what `cache_lookup`
    saw for this request, so the label says whether the cache served it."""
    state = _state(request)
    label: str = outcome
    if outcome == "redirect":
        label = "hit" if state is not None and state.get("cache_hit") else "miss"
    if state is not None:
        state["outcome"] = label
    if _metrics is not None:
        _metrics.redirects.labels(label).inc()


def click_flush(batch_size: int, lag_seconds: float | None) -> None:
    """One click batch was written. `lag_seconds` = now - the oldest event in the batch
    (None when the batch had no events, only counter increments)."""
    if _metrics is None:
        return
    _metrics.click_batch.observe(batch_size)
    if lag_seconds is not None:
        _metrics.click_lag.observe(lag_seconds)


def threat_scan(*, scanned: int, flagged: int, unflagged: int, errors: int, partial: bool) -> None:
    """One threat refresh + rescan finished (the same summary the cron / scheduled logs use)."""
    if _metrics is None:
        return
    for result, n in (
        ("runs", 1), ("partial", int(partial)), ("scanned", scanned), ("flagged", flagged),
        ("unflagged", unflagged), ("errors", errors),
    ):
        if n:
            _metrics.threat_scan.labels(result).inc(n)


_KIND_RE = re.compile(r"[a-z0-9_]{1,32}")


def email_failed(kind: str) -> None:
    """An email of this kind failed to send (the failure itself is swallowed)."""
    if _metrics is not None:
        # `kind` comes from email.KINDS; the guard keeps the label bounded even if a caller
        # ever passes something else.
        _metrics.email_failures.labels(kind if _KIND_RE.fullmatch(kind) else "other").inc()


class _CountingLimiter:
    """Delegates to the real limiter and counts rejections. The metrics are looked up per
    call: the limiters are built before `install` runs, and a limiter must not care."""

    def __init__(self, inner: Limiter, name: str) -> None:
        self._inner, self._name = inner, name

    async def allow(self, key: str) -> bool:
        allowed = await self._inner.allow(key)
        if not allowed and _metrics is not None:
            _metrics.rate_limited.labels(self._name).inc()
        return allowed

    def __getattr__(self, name: str):  # `limit`, `window`, tests poking at `_hits`, ...
        return getattr(self._inner, name)


def observe_limiter(limiter: Limiter, name: str) -> Limiter:
    """Wrap `limiter` so every rejected `allow` is counted under `name` ("links", "auth",
    "email", "report")."""
    return _CountingLimiter(limiter, name)  # type: ignore[return-value]
