"""Structured (JSON) logging with redaction, and request-ID helpers (M8 E).

One JSON object per line on stdout: that is what Docker's log driver, Vercel's log drain and
`jq` all want, and it needs nothing but the stdlib `logging` module.

Redaction is defence in depth. The primary rule is that app code never passes a secret to a
logger in the first place (the access log has a fixed field list and never sees headers,
bodies or query strings). The filter below is the second line: if someone later logs a
header dict or an exception message by accident, the secret-shaped parts are masked before
the line is written. tests/test_logging.py proves both lines hold.
"""

import contextvars
import copy
import json
import logging
import re
import sys
import traceback
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

# --- request IDs ---------------------------------------------------------------------------

# The same pattern nginx (frontend/nginx.conf) and the Go redirector accept, driven by the
# shared testdata/request_id_vectors.json. Narrow on purpose: an ID is echoed in a response
# header and written into every log line, so no spaces, quotes or newlines (log injection).
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._-]{8,64}")
# x-vercel-id looks like "iad1::sfo1::abcde-1700000000000-0123456789ab": colons are legal
# there. It is set by Vercel's edge, so it is trusted, but still bounded and printable.
VERCEL_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")

# The request ID of the request being handled, so ANY log line written meanwhile (also from
# a background task, which runs inside the same ASGI call) can carry it.
current_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "shrt_request_id", default=None
)


def valid_request_id(value: str | None) -> bool:
    return value is not None and REQUEST_ID_RE.fullmatch(value) is not None


# --- redaction ------------------------------------------------------------------------------

MASK = "[redacted]"
# Keys whose VALUE is always masked, whatever it looks like.
SENSITIVE_KEY_RE = re.compile(
    r"pass(word|wd)|token|secret|authorization|cookie|api[_-]?key|key_hash|code_hash|csrf"
    r"|credential|otp|totp",
    re.IGNORECASE,
)
# Plain ids that merely contain a sensitive-looking word: safe, and wanted in the logs.
SAFE_KEYS = frozenset({"api_key_id"})
# Secret-shaped substrings, masked wherever they appear in a message or traceback.
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"shrt_[0-9a-f]{8}_[A-Za-z0-9_-]{20,}"), "shrt_[redacted]"),  # API keys
    (re.compile(r"\bBearer\s+\S+", re.IGNORECASE), "Bearer [redacted]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"), "[redacted-jwt]"),
    # token=..., password=..., key=... in a query string or a "k=v" log message
    (re.compile(r"(?i)\b((?:token|password|passwd|secret|api_?key|code)=)[^\s&\"']+"),
     r"\1[redacted]"),
    # SQLAlchemy appends the bound values to DB errors; the engine hides them, this is the
    # second line of defence for an error that bypassed it.
    (re.compile(r"\[parameters: [^\n]*"), "[parameters: redacted]"),
    # A full URL is the destination (or carries a query): keep scheme and host only.
    (re.compile(r"(https?://[^\s/\"'<>?#]+)[^\s\"'<>]*"), r"\1/[redacted]"),
)


def scrub_text(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def scrub_value(value: Any, key: str | None = None) -> Any:
    """Mask a value by its key name, and secret-shaped parts of any string inside it."""
    if key is not None and key not in SAFE_KEYS and SENSITIVE_KEY_RE.search(key):
        return MASK
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        return {str(k): scrub_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [scrub_value(v) for v in value]
    if isinstance(value, bytes):
        return MASK  # raw bytes in a log line are never something we want to keep
    return value


def log_host(url: str | None) -> str | None:
    """The only part of a destination URL that may be logged: its host. Path and query can
    carry tokens, session ids or personal data."""
    if not url:
        return None
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


# Attributes every LogRecord has: everything else on a record came from `extra=`.
_STANDARD = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
) | {"message", "asctime", "taskName"}


class RedactingFilter(logging.Filter):
    """Attached to the handler, so every record is masked on its way out, whichever logger
    wrote it (a filter on a logger would miss records from child loggers)."""

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:  # type: ignore[override]
        # A COPY: handlers share one record, and masking the original would also hide a
        # leak from the other handlers (pytest's caplog in particular, which is how the
        # redaction test sees what the app itself logged). Returning a record from a filter
        # replaces it for this handler only (Python 3.12+).
        clean = copy.copy(record)
        clean.msg = scrub_text(record.getMessage())
        clean.args = None
        for key in set(clean.__dict__) - _STANDARD:
            clean.__dict__[key] = scrub_value(clean.__dict__[key], key)
        return clean


# --- the formatter -------------------------------------------------------------------------

class JsonFormatter(logging.Formatter):
    """One JSON object per record: `ts` (UTC, ms), `level`, `logger`, `msg`, any `extra`
    fields, and for exceptions `exc_type` plus the traceback text (no local variables:
    `traceback` never prints them)."""

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": scrub_text(record.getMessage()),
        }
        rid = record.__dict__.get("request_id") or current_request_id.get()
        if rid:
            out["request_id"] = rid
        for key, value in record.__dict__.items():
            if key not in _STANDARD and key != "request_id":
                out[key] = scrub_value(value, key)
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            out["exc_type"] = type(exc).__name__
            # The message of an exception is the likeliest place for an accidental secret
            # (a URL with a key, a request body): run the text through the same masks.
            out["exc"] = scrub_text("".join(traceback.format_exception(*record.exc_info)))
        return json.dumps(out, default=str, ensure_ascii=False, separators=(",", ":"))


class _StdoutHandler(logging.StreamHandler):
    """Looks `sys.stdout` up on every write instead of keeping the object it had at
    construction: pytest and uvicorn both swap streams, and a stale one means lost lines."""

    def __init__(self) -> None:
        super().__init__(sys.stdout)

    @property  # type: ignore[override]
    def stream(self):
        return sys.stdout

    @stream.setter
    def stream(self, _value) -> None:  # StreamHandler.__init__ assigns it
        pass


_HANDLER_MARK = "_shrt_json_handler"


def configure_logging(level: str = "INFO") -> None:
    """Install the JSON handler on the root logger. Idempotent: calling it again (every
    `create_app`, i.e. every test) updates the existing handler instead of stacking
    another, which would print each line twice.

    Only OUR loggers (`shrt.*`, `app.*`) get `level`; third-party loggers keep the root's
    WARNING, so httpx / sqlalchemy chatter at INFO does not flood the output."""
    root = logging.getLogger()
    handler = next((h for h in root.handlers if getattr(h, _HANDLER_MARK, False)), None)
    if handler is None:
        handler = _StdoutHandler()
        setattr(handler, _HANDLER_MARK, True)
        handler.addFilter(RedactingFilter())
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
    numeric = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
    for name in ("shrt", "app"):
        logging.getLogger(name).setLevel(numeric)


def reset_logging() -> None:
    """Remove the handler again (tests)."""
    root = logging.getLogger()
    for h in [h for h in root.handlers if getattr(h, _HANDLER_MARK, False)]:
        root.removeHandler(h)
