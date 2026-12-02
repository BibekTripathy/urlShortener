import asyncio

import pytest
from conftest import login_as, make_client
from fakeredis import FakeAsyncRedis

from app.clicks import ClickEvent, MemoryClickBuffer, RedisClickBuffer, flush


@pytest.fixture(params=["memory", "redis"])
def buf(request):
    return MemoryClickBuffer() if request.param == "memory" else RedisClickBuffer(FakeAsyncRedis())


async def test_buffer_counts_and_drains(buf):
    for c in ["a", "a", "b"]:
        await buf.record(ClickEvent(c, device="desktop", source="qr"))
    await buf.record(ClickEvent("a", device="bot"))  # stored, but not counted
    assert await buf.pending("a") == 2
    batch = await buf.drain()
    assert batch.counts == {"a": 2, "b": 1}
    assert [(e.code, e.device) for e in batch.events] == [
        ("a", "desktop"), ("a", "desktop"), ("b", "desktop"), ("a", "bot")
    ]
    assert batch.events[0].source == "qr"
    empty = await buf.drain()
    assert not empty and empty.counts == {} and empty.events == []
    assert await buf.pending("a") == 0


async def test_concurrent_incr_while_draining_loses_nothing(buf):
    total, events = 0, 0

    async def clicker():
        for _ in range(200):
            await buf.record(ClickEvent("x"))
            await asyncio.sleep(0)

    async def drainer():
        nonlocal total, events
        for _ in range(20):
            batch = await buf.drain()
            total += batch.counts.get("x", 0)
            events += len(batch.events)
            await asyncio.sleep(0)

    await asyncio.gather(clicker(), clicker(), drainer())
    batch = await buf.drain()
    total += batch.counts.get("x", 0)
    events += len(batch.events)
    assert total == events == 400


async def test_flush_writes_batched_counts(auth_client):
    client = auth_client
    code = (await client.post("/api/v1/links", json={"url": "https://e.com"})).json()["code"]
    for _ in range(5):
        await client.get(f"/{code}")
    app = client.app
    assert await app.state.clicks.pending(code) == 5
    assert await flush(app.state.clicks, app.state.db.sessionmaker) == 5
    assert await app.state.clicks.pending(code) == 0
    # DB now holds the count; API reports DB + pending
    await client.get(f"/{code}")
    assert (await client.get(f"/api/v1/links/{code}")).json()["clicks"] == 6


async def test_buffered_clicks_flushed_on_shutdown(settings):
    settings.click_flush_seconds = 3600  # periodic flush never fires during the test
    async with make_client(settings) as c:
        await login_as(c)
        auth = dict(c.headers)
        code = (await c.post("/api/v1/links", json={"url": "https://e.com"})).json()["code"]
        await c.get(f"/{code}")
        await c.get(f"/{code}")
    async with make_client(settings) as c:  # fresh process, empty buffer → reads DB only
        r = await c.get(f"/api/v1/links/{code}", headers=auth)  # same secret → same session
        assert r.json()["clicks"] == 2
