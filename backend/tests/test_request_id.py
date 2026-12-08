"""M8 E: request IDs. Precedence, validation (shared vectors with the Go redirector), the
echo header, the request ID in 5xx bodies, and that the access-log line carries the same ID."""

import json
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from conftest import make_client, make_settings, offline_http
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app import logs
from app.main import create_app

VECTORS = json.loads(
    (Path(__file__).resolve().parents[2] / "testdata" / "request_id_vectors.json").read_text()
)
HEX32 = re.compile(r"[0-9a-f]{32}")
GOOD = "req-0123456789"
H = "X-Request-ID"


# --- the pattern, shared with Go and nginx ----------------------------------------------------

@pytest.mark.parametrize("value", VECTORS["valid"])
def test_valid_vectors(value):
    assert logs.valid_request_id(value)


@pytest.mark.parametrize("value", VECTORS["invalid"])
def test_invalid_vectors(value):
    assert not logs.valid_request_id(value)


def test_none_is_not_valid():
    assert not logs.valid_request_id(None)


# --- precedence --------------------------------------------------------------------------------

async def test_valid_incoming_id_is_kept_and_echoed(client):
    r = await client.get("/healthz", headers={H: GOOD})
    assert r.headers[H] == GOOD


@pytest.mark.parametrize("bad", ["short", "has space in it", "a" * 65, 'quote"quote123'])
async def test_invalid_incoming_id_is_replaced(client, bad):
    r = await client.get("/healthz", headers={H: bad})
    assert HEX32.fullmatch(r.headers[H])


async def test_missing_id_is_generated_and_unique(client):
    ids = {(await client.get("/healthz")).headers[H] for _ in range(3)}
    assert len(ids) == 3 and all(HEX32.fullmatch(i) for i in ids)


async def test_id_is_on_every_kind_of_response(auth_client):
    await auth_client.post("/api/v1/links", json={"url": "https://example.com/", "alias": "rid1"})
    for r in (
        await auth_client.get("/rid1"),  # 302
        await auth_client.get("/nope-nope"),  # 404
        await auth_client.get("/api/v1/auth/me"),  # 200
        await auth_client.post("/api/v1/links", json={}),  # 422
        await auth_client.get("/no/such/route"),  # unmatched
    ):
        assert HEX32.fullmatch(r.headers[H]), r.status_code


async def test_vercel_id_is_trusted_only_on_vercel(tmp_path):
    vid = "iad1::sfo1::abcde-1700000000000-0123456789ab"
    headers = {"x-vercel-id": vid, H: GOOD}
    on = make_settings(tmp_path, "on.db", vercel=True, auto_create_tables=True)
    async with make_client(on) as c:
        assert (await c.get("/healthz", headers=headers)).headers[H] == vid
        # no Vercel header on Vercel: the valid incoming one is next in line
        assert (await c.get("/healthz", headers={H: GOOD})).headers[H] == GOOD
        # a hostile x-vercel-id is not echoed
        evil = {"x-vercel-id": "bad id\twith space"}
        assert HEX32.fullmatch((await c.get("/healthz", headers=evil)).headers[H])
    async with make_client(make_settings(tmp_path, "off.db")) as c:
        # off Vercel the header is just another client-controlled header: ignored
        assert (await c.get("/healthz", headers={"x-vercel-id": vid})).headers[H] != vid
        assert (await c.get("/healthz", headers=headers)).headers[H] == GOOD


# --- 5xx ---------------------------------------------------------------------------------------

@asynccontextmanager
async def failing_client(tmp_path):
    """A client that gets the 500 response instead of the re-raised exception (uvicorn logs
    and swallows it the same way), on an app with two extra failing routes."""
    app = create_app(make_settings(tmp_path), http=offline_http())

    async def boom():
        raise RuntimeError("database password is hunter2")

    async def unavailable():
        raise HTTPException(503, "try later")

    async def teapot():
        raise HTTPException(418, "short and stout")

    # two path segments: the single-segment /{code} redirect route would shadow them
    app.add_api_route("/api/boom", boom)
    app.add_api_route("/api/unavailable", unavailable)
    app.add_api_route("/api/teapot", teapot)
    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://sho.rt"
    ) as c:
        yield c


async def test_unhandled_exception_returns_500_with_the_request_id(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    async with failing_client(tmp_path) as c:
        r = await c.get("/api/boom", headers={H: GOOD})
    assert r.status_code == 500
    assert r.json() == {"detail": "internal server error", "request_id": GOOD}
    assert r.headers[H] == GOOD
    assert "hunter2" not in r.text  # the exception text stays in the log
    # ...where it is logged with the same ID, and the access line says 500
    err = next(rec for rec in caplog.records if rec.name == "shrt.errors")
    assert err.request_id == GOOD and err.exc_info is not None
    access = [rec for rec in caplog.records if rec.name == "shrt.access"]
    assert access[-1].status == 500 and access[-1].request_id == GOOD


async def test_http_exception_5xx_gets_the_request_id_but_4xx_does_not(tmp_path):
    async with failing_client(tmp_path) as c:
        r = await c.get("/api/unavailable", headers={H: GOOD})
        assert r.status_code == 503
        assert r.json() == {"detail": "try later", "request_id": GOOD}
        r = await c.get("/api/teapot")
        assert r.status_code == 418 and r.json() == {"detail": "short and stout"}
        r = await c.get("/api/v1/links/x")  # a routed 4xx keeps FastAPI's usual body
        assert "request_id" not in r.json()


# --- the access line carries it ----------------------------------------------------------------

async def test_access_log_line_has_the_same_id(client, caplog):
    caplog.set_level(logging.DEBUG)
    # an ordinary route: /healthz lines are DEBUG (see test_logging)
    r = await client.get("/api/v1/auth/me", headers={H: GOOD})
    line = [rec for rec in caplog.records if rec.name == "shrt.access"][-1]
    assert line.request_id == r.headers[H] == GOOD


async def test_other_log_lines_get_the_id_from_context(client):
    """The ID is a contextvar while the request runs, so a log line written anywhere (a
    background task included) is stamped by the formatter."""
    token = logs.current_request_id.set(GOOD)
    try:
        rec = logging.LogRecord("shrt.x", logging.INFO, "f", 1, "hello", (), None)
        assert json.loads(logs.JsonFormatter().format(rec))["request_id"] == GOOD
    finally:
        logs.current_request_id.reset(token)
