"""ResendSender retries: which failures, how long it waits, and the idempotency key."""

import logging
import re

import httpx
import pytest
from fastapi import BackgroundTasks

from app import email, observability

ADDRESS = "private.person@example.com"
API_KEY = "re_super_secret"
BODY_TEXT = "a very distinctive body sentence"


def msg(kind: str = "verify") -> email.Email:
    return email.build(kind, ADDRESS, "Subj", [BODY_TEXT])


class Harness:
    """A MockTransport that answers from a script (the last answer repeats), plus a sleep
    that records its delays instead of waiting."""

    def __init__(self, *responses):
        self.script = list(responses)
        self.requests: list[httpx.Request] = []
        self.delays: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return item

    async def sleep(self, delay: float) -> None:
        self.delays.append(delay)

    def sender(self, http: httpx.AsyncClient, **kw) -> email.ResendSender:
        kw.setdefault("rand", lambda: 1.0)  # jitter factor 1.0: delays are exact
        return email.ResendSender(API_KEY, "a@b.co", http, sleep=self.sleep, **kw)


def err(status: int, name: str | None = None, **headers) -> httpx.Response:
    body = {"statusCode": status, "name": name, "message": "m"} if name else None
    return httpx.Response(status, json=body, headers=headers)


async def run(harness: Harness, message: email.Email | None = None, **kw) -> None:
    transport = httpx.MockTransport(harness.handler)
    async with httpx.AsyncClient(transport=transport) as http:
        await harness.sender(http, **kw).send(message or msg())


OK = httpx.Response(200, json={"id": "1"})


async def test_request_carries_an_idempotency_key():
    h = Harness(OK)
    await run(h, msg("reset"))
    [req] = h.requests
    assert re.fullmatch(r"reset/[0-9a-f-]{36}", req.headers["idempotency-key"])


async def test_503_then_200_reuses_key_and_body():
    h = Harness(err(503), OK)
    await run(h)
    assert len(h.requests) == 2
    a, b = h.requests
    assert a.headers["idempotency-key"] == b.headers["idempotency-key"]
    assert a.content == b.content
    assert h.delays == [0.5]


async def test_transport_error_is_retried():
    h = Harness(httpx.ConnectError("boom"), OK)
    await run(h)
    assert len(h.requests) == 2 and len(h.delays) == 1


async def test_transport_error_every_time_raises_it():
    h = Harness(httpx.ReadTimeout("slow"))
    with pytest.raises(httpx.ReadTimeout):
        await run(h)
    assert len(h.requests) == 3


async def test_429_rate_limit_honours_retry_after():
    h = Harness(err(429, "rate_limit_exceeded", **{"retry-after": "2"}), OK)
    await run(h)
    assert h.delays == [2.0] and len(h.requests) == 2


async def test_429_with_retry_after_beyond_the_cap_is_not_retried():
    h = Harness(err(429, "rate_limit_exceeded", **{"retry-after": "60"}), OK)
    with pytest.raises(httpx.HTTPStatusError):
        await run(h)
    assert len(h.requests) == 1 and h.delays == []


@pytest.mark.parametrize("header", ["abc", "-3", "nan", "inf", ""])
async def test_429_with_unusable_retry_after_falls_back_to_backoff(header):
    h = Harness(err(429, "rate_limit_exceeded", **{"retry-after": header}), OK)
    await run(h)
    assert h.delays == [0.5]


async def test_unknown_429_without_a_json_body_is_retried():
    h = Harness(httpx.Response(429, content=b"<html>not json</html>"), OK)
    await run(h)
    assert len(h.requests) == 2


@pytest.mark.parametrize("name", ["daily_quota_exceeded", "monthly_quota_exceeded"])
async def test_429_quota_is_final(name):
    h = Harness(err(429, name))
    with pytest.raises(httpx.HTTPStatusError):
        await run(h)
    assert len(h.requests) == 1


async def test_409_concurrent_request_is_retried():
    h = Harness(err(409, "concurrent_idempotent_requests"), OK)
    await run(h)
    assert len(h.requests) == 2


@pytest.mark.parametrize("response", [err(409, "invalid_idempotent_request"), err(409)])
async def test_other_409_is_final(response):
    h = Harness(response)
    with pytest.raises(httpx.HTTPStatusError):
        await run(h)
    assert len(h.requests) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 405, 422])
async def test_client_errors_are_final(status):
    h = Harness(err(status, "validation_error"))
    with pytest.raises(httpx.HTTPStatusError):
        await run(h)
    assert len(h.requests) == 1 and h.delays == []


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_server_errors_are_retried(status):
    h = Harness(err(status), OK)
    await run(h)
    assert len(h.requests) == 2


async def test_always_500_stops_after_max_attempts_with_capped_exponential_delays():
    h = Harness(err(500, "application_error"))
    with pytest.raises(httpx.HTTPStatusError):
        await run(h, max_attempts=5, base_delay=1.0, max_delay=3.0)
    assert len(h.requests) == 5
    assert h.delays == [1.0, 2.0, 3.0, 3.0]  # 1, 2, 4, 8 -> capped at 3
    assert len({r.headers["idempotency-key"] for r in h.requests}) == 1


async def test_jitter_scales_the_delay():
    h = Harness(err(500))
    with pytest.raises(httpx.HTTPStatusError):
        await run(h, rand=lambda: 0.0)  # lowest jitter: half of each step
    assert h.delays == [0.25, 0.5]


async def test_separate_sends_get_different_keys():
    h = Harness(OK)
    await run(h)
    await run(h)
    assert len({r.headers["idempotency-key"] for r in h.requests}) == 2


async def test_retry_warning_has_no_personal_data(caplog):
    h = Harness(err(503, "application_error"), OK)
    with caplog.at_level(logging.WARNING, logger="shrt.email"):
        await run(h)
    [line] = [r.getMessage() for r in caplog.records]
    assert "kind=verify" in line and "reason=503" in line and "attempt=1/3" in line
    for secret in (ADDRESS, API_KEY, BODY_TEXT, "application_error"):
        assert secret not in caplog.text


async def test_background_send_that_always_fails_is_counted_once(monkeypatch):
    failed: list[str] = []
    monkeypatch.setattr(observability, "email_failed", failed.append)
    h = Harness(err(500))
    transport = httpx.MockTransport(h.handler)
    async with httpx.AsyncClient(transport=transport) as http:
        background = BackgroundTasks()
        email.send_in_background(background, h.sender(http), msg("reset"))
        await background()
    assert len(h.requests) == 3  # all attempts made, still a single failure recorded
    assert failed == ["reset"]
