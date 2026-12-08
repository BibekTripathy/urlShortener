"""M8 E: structured logs. The JSON formatter, the access-log line, and the redaction policy:
a test that drives real flows and fails if any secret reaches a log record or the output."""

import json
import logging
import re
from datetime import UTC, datetime

import pytest
from conftest import (
    PASSWORD,
    RecordingSender,
    link_id,
    login_as,
    make_client,
    make_settings,
    register,
)
from fastapi import BackgroundTasks, Request
from sqlalchemy import update

from app import email as mail
from app import logs, observability
from app.cache import link_key
from app.models import Link

LINKS = "/api/v1/links"


def access_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "shrt.access"]


def fields(rec: logging.LogRecord) -> dict:
    """The access-line fields (what `extra=` carried)."""
    return {k: v for k, v in rec.__dict__.items() if k in ACCESS_FIELDS}


ACCESS_FIELDS = {
    "request_id", "method", "route", "code", "status", "duration_ms", "user_id", "api_key_id",
    "outcome",
}


# --- the formatter -----------------------------------------------------------------------------

def test_json_formatter_shape():
    rec = logging.LogRecord("shrt.x", logging.WARNING, "f.py", 1, "hello %s", ("world",), None)
    rec.route = "/{code}"
    rec.status = 302
    out = json.loads(logs.JsonFormatter().format(rec))
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", out["ts"])
    assert out["level"] == "WARNING" and out["logger"] == "shrt.x"
    assert out["msg"] == "hello world"
    assert out["route"] == "/{code}" and out["status"] == 302
    assert "exc_type" not in out


def test_json_formatter_exception_has_type_and_traceback_without_locals():
    def fail():
        local_value = "LOCAL" + "VALUE"
        raise ValueError(f"bad input ({len(local_value)})")

    try:
        fail()
    except ValueError:
        import sys

        rec = logging.LogRecord("x", logging.ERROR, "f", 1, "oops", (), sys.exc_info())
    out = json.loads(logs.JsonFormatter().format(rec))
    assert out["exc_type"] == "ValueError"
    assert "Traceback" in out["exc"] and "bad input (10)" in out["exc"]
    assert "LOCALVALUE" not in out["exc"]  # no local variables, just the stack
    assert "\n" not in logs.JsonFormatter().format(rec)  # one line, newlines are escaped


def test_message_with_newlines_cannot_forge_a_second_log_line():
    rec = logging.LogRecord("x", logging.INFO, "f", 1, 'a\n{"level":"ERROR","msg":"fake"}', (), None)
    line = logs.JsonFormatter().format(rec)
    assert "\n" not in line and len(json.loads(line)) == 4


def test_configure_logging_is_idempotent_and_sets_our_levels_only():
    root = logging.getLogger()
    logs.configure_logging("INFO")
    logs.configure_logging("WARNING")
    ours = [h for h in root.handlers if getattr(h, "_shrt_json_handler", False)]
    assert len(ours) == 1
    assert logging.getLogger("shrt").level == logging.WARNING
    assert logging.getLogger("app").level == logging.WARNING
    assert logging.getLogger("httpx").level != logging.INFO  # third parties untouched
    logs.configure_logging("INFO")  # leave the process as create_app would


# --- the access line -------------------------------------------------------------------------

async def test_one_access_line_per_request_with_the_documented_fields(client, caplog):
    caplog.set_level(logging.INFO)
    for _ in range(3):
        await client.get("/api/v1/auth/me")
    lines = access_records(caplog)
    assert len(lines) == 3
    f = fields(lines[0])
    assert f["method"] == "GET" and f["route"] == "/api/v1/auth/me" and f["status"] == 401
    assert isinstance(f["duration_ms"], float) and f["duration_ms"] >= 0
    assert len(f["request_id"]) == 32
    assert "user_id" not in f and "outcome" not in f and "code" not in f  # None = omitted


async def test_access_line_json_output(client, capsys):
    await client.get("/api/v1/auth/me", headers={"X-Request-ID": "req-0123456789"})
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    access = next(x for x in lines if x["logger"] == "shrt.access")
    assert access["request_id"] == "req-0123456789" and access["status"] == 401
    assert access["level"] == "INFO" and access["msg"] == "request"


async def test_route_is_the_template_never_the_raw_path(auth_client, caplog):
    caplog.set_level(logging.INFO)
    await auth_client.post(LINKS, json={"url": "https://example.com/t", "alias": "tmpl1"})
    await auth_client.get(f"{LINKS}/tmpl1/stats?window=7")
    await auth_client.get("/no/such/route?token=SECRETQUERY")
    routes = [fields(r)["route"] for r in access_records(caplog)]
    assert "/api/v1/links/{code}/stats" in routes
    assert routes[-1] == "unmatched"
    blob = " ".join(json.dumps(fields(r)) for r in access_records(caplog))
    assert "tmpl1" not in blob and "SECRETQUERY" not in blob and "window" not in blob


async def test_user_id_and_api_key_id_are_attached(auth_client, caplog):
    caplog.set_level(logging.INFO)
    await auth_client.get("/api/v1/auth/me")
    assert fields(access_records(caplog)[-1])["user_id"] == 1

    async def keyed(request: Request):
        observability.annotate(request, api_key_id=7, status=999, password="x")
        return {}

    auth_client.app.add_api_route("/api/keyed", keyed)
    await auth_client.get("/api/keyed")
    f = fields(access_records(caplog)[-1])
    assert f["api_key_id"] == 7
    assert f["status"] == 200  # annotate cannot overwrite what the middleware sets


async def test_healthz_and_metrics_lines_are_debug(client, caplog):
    caplog.set_level(logging.DEBUG, logger="shrt")
    await client.get("/healthz")
    line = access_records(caplog)[-1]
    assert line.levelno == logging.DEBUG and line.route == "/healthz"
    caplog.clear()
    logging.getLogger("shrt").setLevel(logging.INFO)  # the production default
    await client.get("/healthz")
    assert access_records(caplog) == []


async def test_5xx_is_logged_at_error_level(tmp_path, caplog):
    from test_request_id import failing_client

    async with failing_client(tmp_path) as c:
        await c.get("/api/boom")
    assert access_records(caplog)[-1].levelno == logging.ERROR


# --- redirect outcomes -------------------------------------------------------------------------

async def make_link(c, alias, **extra):
    r = await c.post(LINKS, json={"url": f"https://example.com/{alias}", "alias": alias, **extra})
    assert r.status_code == 201, r.text


async def test_redirect_line_has_code_and_hit_or_miss(auth_client, caplog):
    caplog.set_level(logging.INFO)
    await make_link(auth_client, "hitmiss")
    await auth_client.get("/hitmiss")  # the create warmed the cache
    f = fields(access_records(caplog)[-1])
    assert (f["route"], f["code"], f["status"], f["outcome"]) == ("/{code}", "hitmiss", 302, "hit")

    await auth_client.app.state.cache.delete(link_key("sho.rt", "hitmiss"))
    await auth_client.get("/hitmiss")
    assert fields(access_records(caplog)[-1])["outcome"] == "miss"  # DB fallback


async def test_404_410_403_and_unlock_outcomes(auth_client, caplog):
    caplog.set_level(logging.INFO)
    c = auth_client

    async def outcome(path, method="get", **kw):
        await getattr(c, method)(path, **kw)
        return fields(access_records(caplog)[-1])

    assert (await outcome("/nothere"))["outcome"] == "404"

    await make_link(c, "gone01")
    await c.delete(f"{LINKS}/gone01")
    f = await outcome("/gone01")
    assert (f["outcome"], f["status"]) == ("410", 410)

    await make_link(c, "flagd1")
    lid = await link_id(c.app, "flagd1")
    async with c.app.state.db.sessionmaker() as s:
        await s.execute(
            update(Link).where(Link.id == lid).values(flagged_at=datetime.now(UTC), flag_reason="x")
        )
        await s.commit()
    await c.app.state.cache.delete(link_key("sho.rt", "flagd1"))
    f = await outcome("/flagd1")
    assert (f["outcome"], f["status"]) == ("403", 403)

    await make_link(c, "locked", password="open sesame")
    f = await outcome("/locked", "post", data={"password": "open sesame"})
    assert (f["outcome"], f["status"]) == ("unlock", 303)


# --- redaction: unit level ---------------------------------------------------------------------

KEY = "shrt_0123abcd_" + "A1b2C3d4E5" * 3
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"


@pytest.mark.parametrize(
    "text",
    [
        f"key {KEY} used",
        "Authorization: Bearer abc.def-123",
        f"cookie shrt_session={JWT}",
        "GET /app/verify-email?token=rawtokenvalue123&x=1",
        "password=hunter2 failed",
    ],
)
def test_scrub_text_masks_secret_shapes(text):
    out = logs.scrub_text(text)
    for secret in (KEY, "abc.def-123", JWT, "rawtokenvalue123", "hunter2"):
        assert secret not in out


def test_scrub_text_reduces_urls_to_the_host():
    out = logs.scrub_text("fetch https://evil.example/path/secret?key=1 failed")
    assert "evil.example" in out and "secret" not in out and "key=1" not in out


def test_scrub_value_masks_by_key_but_keeps_ids():
    out = logs.scrub_value(
        {"password": "p", "Authorization": "Bearer x", "nested": {"api_key": "k", "n": 1},
         "api_key_id": 5, "user_id": 3, "items": ["Bearer zzz"], "set-cookie": "a=b"}
    )
    assert out["password"] == out["Authorization"] == out["set-cookie"] == logs.MASK
    assert out["nested"] == {"api_key": logs.MASK, "n": 1}
    assert out["api_key_id"] == 5 and out["user_id"] == 3
    assert out["items"] == ["Bearer [redacted]"]


def test_log_host_keeps_only_the_host():
    assert logs.log_host("https://user:pw@Example.com:8080/a/b?q=secret#frag") == "example.com"
    assert logs.log_host("") is None and logs.log_host(None) is None


def test_handler_masks_extra_fields_and_exception_text(capsys):
    logs.configure_logging("INFO")
    log = logging.getLogger("shrt.redaction-unit")
    try:
        raise RuntimeError(f"upstream said {KEY} and https://x.example/p?token=abc12345")
    except RuntimeError:
        log.exception("failed", extra={"password": "hunter2", "headers": {"cookie": "s=1"},
                                       "api_key_id": 4})
    out = capsys.readouterr().out
    for secret in ("hunter2", KEY, "token=abc12345", "s=1", "/p?"):
        assert secret not in out
    parsed = json.loads(out.splitlines()[-1])
    assert parsed["api_key_id"] == 4 and parsed["password"] == logs.MASK


def test_the_filter_does_not_hide_a_leak_from_other_handlers(caplog):
    """caplog sees the ORIGINAL record: this is what lets the flow test below catch an app
    that logs a secret even though the output handler would have masked it."""
    logs.configure_logging("INFO")
    logging.getLogger("shrt.x").warning("api key %s", KEY)
    assert KEY in caplog.text


# --- redaction: real flows ---------------------------------------------------------------------

class Secrets:
    """Everything a flow produced that must never be logged."""

    def __init__(self) -> None:
        self.values: set[str] = set()

    def add(self, *values: str) -> None:
        self.values.update(v for v in values if v)


def captured_blob(caplog, capsys_out: str) -> str:
    """Everything that was logged, as raw as possible: the original records (message, args,
    every extra attribute, the traceback) and what the JSON handler wrote to stdout."""
    parts = [capsys_out]
    for rec in caplog.records:
        parts.append(rec.getMessage())
        parts.append(json.dumps(rec.__dict__, default=str))
        if rec.exc_info:
            parts.append(logging.Formatter().formatException(rec.exc_info))
    return "\n".join(parts)


def assert_no_secrets(blob: str, secrets: Secrets) -> None:
    leaked = sorted(s for s in secrets.values if s in blob)
    assert not leaked, f"secrets reached the logs: {leaked}"


WRONG_LINK_PW = "wrong-link-password"
LINK_PW = "open sesame 42"
DEST_PATH = "private-path-segment"
DEST_QUERY = "dest-secret-query-value"
BEARER = "shrt_deadbeef_" + "Zz9Yy8Xx7W" * 3


async def flow_register_and_login(c, secrets: Secrets):
    token = await register(c, "flow1@example.com")
    r = await c.post("/api/v1/auth/login", json={"email": "flow1@example.com",
                                                    "password": PASSWORD})
    assert r.status_code == 200
    bad = await c.post("/api/v1/auth/login", json={"email": "flow1@example.com",
                                                      "password": "not-the-password"})
    assert bad.status_code == 401
    secrets.add(PASSWORD, "not-the-password", token)


async def flow_link_with_password_unlock_and_redirect(c, secrets: Secrets):
    await login_as(c, "flow2@example.com")
    dest = f"https://example.com/{DEST_PATH}?access={DEST_QUERY}"
    r = await c.post(LINKS, json={"url": dest, "alias": "flowpw", "password": LINK_PW})
    assert r.status_code == 201, r.text
    assert (await c.post("/flowpw", data={"password": WRONG_LINK_PW})).status_code == 401
    ok = await c.post("/flowpw?src=SRCSECRET", data={"password": LINK_PW})
    assert ok.status_code == 303
    r = await c.post(LINKS, json={"url": dest, "alias": "flowplain"})
    assert (await c.get("/flowplain?utm_campaign=CAMPAIGNSECRET")).status_code == 302
    assert (await c.get("/flowplain", headers={"Referer": f"https://r.example/{DEST_PATH}?a=1"})
            ).status_code == 302
    secrets.add(LINK_PW, WRONG_LINK_PW, DEST_PATH, DEST_QUERY, "SRCSECRET", "CAMPAIGNSECRET")


async def flow_bearer_header_even_when_rejected(c, secrets: Secrets):
    r = await c.get(LINKS, headers={"Authorization": f"Bearer {BEARER}"})
    assert r.status_code in (200, 400, 401, 403)
    await c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {BEARER}",
                                            "Cookie": "shrt_session=COOKIESECRETVALUE"})
    secrets.add(BEARER, "COOKIESECRETVALUE")


async def flow_email_through_the_console_and_a_recording_sender(c, secrets: Secrets):
    raw_token = "raw-email-token-" + "q" * 24
    msg = mail.build("reset", "victim@example.com", "Reset your password",
                     ["Use the link below."],
                     button=("Reset", f"https://sho.rt/app/reset-password?token={raw_token}"))
    sender = RecordingSender()
    tasks = BackgroundTasks()
    mail.send_in_background(tasks, c.app.state.ctx.email, msg)  # the app's own sender
    mail.send_in_background(tasks, sender, msg)

    class Broken:
        delivers = True

        async def send(self, m):
            raise RuntimeError(f"smtp rejected {m.to} with token {raw_token}")

    mail.send_in_background(tasks, Broken(), msg)  # the failure path logs a warning
    await tasks()
    assert sender.token("reset") == raw_token
    secrets.add(raw_token)


FLOWS = [
    flow_register_and_login,
    flow_link_with_password_unlock_and_redirect,
    flow_bearer_header_even_when_rejected,
    flow_email_through_the_console_and_a_recording_sender,
    # The orchestrator adds the flows of M8 A (verify, forgot, reset, MFA), B (create key,
    # Bearer call) and D (report) here, one line each.
]


@pytest.fixture
async def flow_client(tmp_path):
    async with make_client(make_settings(tmp_path)) as c:
        yield c


@pytest.mark.parametrize("flow", FLOWS, ids=lambda f: f.__name__.removeprefix("flow_"))
async def test_no_secret_reaches_the_logs(flow, flow_client, caplog, capsys):
    # Every line our own loggers can write, down to DEBUG. Not the root logger: that would also
    # switch on aiosqlite's DEBUG records (SQL with bound parameters), which production never
    # emits because the root stays at WARNING (see DEVLOG M8 E).
    caplog.set_level(logging.DEBUG, logger="shrt")
    caplog.set_level(logging.DEBUG, logger="app")
    secrets = Secrets()
    await flow(flow_client, secrets)
    assert secrets.values, "a flow must register at least one secret to look for"
    blob = captured_blob(caplog, capsys.readouterr().out)
    assert len(blob) > 200  # the capture is not empty (a vacuous pass would hide a bug)
    assert_no_secrets(blob, secrets)


async def test_negative_control_the_check_can_fail(flow_client, caplog, capsys):
    """Proves the assertion above is not vacuous: a secret logged on purpose IS detected,
    both by the raw-record check and (masked, shrt_ key shape) by the output handler."""
    caplog.set_level(logging.DEBUG, logger="shrt")
    secrets = Secrets()
    await flow_register_and_login(flow_client, secrets)
    secrets.add(KEY)
    logging.getLogger("shrt.leaky").warning("oops, logged the key %s", KEY)
    out = capsys.readouterr().out
    with pytest.raises(AssertionError, match="secrets reached the logs"):
        assert_no_secrets(captured_blob(caplog, out), secrets)
    # ...while the handler's own output was masked: the filter is the second line of defence
    assert KEY not in out and "shrt_[redacted]" in out


async def test_the_session_cookie_and_password_are_not_in_the_login_response_log(
    flow_client, caplog, capsys
):
    """The access line never contains header or body data, whatever the request carried."""
    caplog.set_level(logging.DEBUG, logger="shrt")
    token = await register(flow_client, "hdr@example.com")
    out = capsys.readouterr().out
    assert token not in out and PASSWORD not in out
    assert "set-cookie" not in out.lower() and "cookie" not in out.lower()
    assert "authorization" not in out.lower()
