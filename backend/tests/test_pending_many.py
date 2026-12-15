"""B16: ClickBuffer.pending_many batches the pending-click reads of a list page / CSV export."""

import csv
import io

import pytest
from conftest import login_as, make_client, make_settings
from fakeredis import FakeAsyncRedis

from app.clicks import ClickEvent, MemoryClickBuffer, RedisClickBuffer

LINKS = "/api/v1/links"
BULK = "/api/v1/links/bulk"
EXPORT = "/api/v1/links/export.csv"


class SpyRedis:
    """Counts every Redis command the buffer issues."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.calls: list[str] = []

    def __getattr__(self, name):
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            self.calls.append(name)
            return attr(*args, **kwargs)

        return call


@pytest.fixture(params=["memory", "redis"])
def buf(request):
    if request.param == "memory":
        return MemoryClickBuffer()
    return RedisClickBuffer(FakeAsyncRedis())


async def test_pending_many_matches_pending_per_id(buf):
    for c in [1, 1, 2, 5]:
        await buf.record(ClickEvent(c, device="desktop"))
    await buf.record(ClickEvent(3, device="bot"))  # stored, never counted
    ids = [1, 2, 3, 4, 5, 6]
    many = await buf.pending_many(ids)
    assert many == {i: await buf.pending(i) for i in ids}
    assert many == {1: 2, 2: 1, 3: 0, 4: 0, 5: 1, 6: 0}


async def test_pending_many_missing_ids_are_zero_and_empty_list_is_empty(buf):
    assert await buf.pending_many([7, 8]) == {7: 0, 8: 0}
    assert await buf.pending_many([]) == {}


async def test_pending_many_after_drain_is_zero(buf):
    await buf.record(ClickEvent(1, device="desktop"))
    await buf.drain()
    assert await buf.pending_many([1]) == {1: 0}


async def test_memory_pending_many_does_not_insert_keys():
    buf = MemoryClickBuffer()
    await buf.pending_many([1, 2, 3])
    assert not buf._c
    assert (await buf.drain()).counts == {}


async def test_redis_pending_many_is_one_hmget_and_none_when_empty():
    spy = SpyRedis(FakeAsyncRedis())
    buf = RedisClickBuffer(spy)
    await buf.record(ClickEvent(1, device="desktop"))
    spy.calls.clear()
    assert await buf.pending_many([]) == {}
    assert spy.calls == []
    assert await buf.pending_many([1, 2, 3]) == {1: 1, 2: 0, 3: 0}
    assert spy.calls == ["hmget"]


@pytest.fixture(params=["memory", "redis"])
async def app_client(request, tmp_path):
    redis = FakeAsyncRedis() if request.param == "redis" else None
    async with make_client(make_settings(tmp_path), redis=redis) as c:
        await login_as(c)
        yield c


def count_pending_many(app) -> list[int]:
    """Replace pending_many/pending with counting wrappers; returns the list of batch sizes."""
    buf = app.state.clicks
    real, sizes = buf.pending_many, []

    async def spy(ids):
        sizes.append(len(ids))
        return await real(ids)

    async def no_single(_id):
        raise AssertionError("per-link pending() must not be used here")

    buf.pending_many, buf.pending = spy, no_single
    return sizes


async def test_list_batches_pending_and_still_adds_it(app_client):
    codes = []
    for i in range(3):
        r = await app_client.post(LINKS, json={"url": f"https://e.example/{i}"})
        codes.append(r.json()["code"])
    await app_client.get(f"/{codes[0]}")
    await app_client.get(f"/{codes[0]}")
    await app_client.get(f"/{codes[2]}")
    sizes = count_pending_many(app_client.app)
    items = (await app_client.get(LINKS)).json()["items"]
    assert sizes == [3]  # one read for the page
    assert {i["code"]: i["clicks"] for i in items} == {codes[0]: 2, codes[1]: 0, codes[2]: 1}


async def test_export_batches_pending_per_200_row_flush(app_client):
    aliases = [f"c{i:03d}" for i in range(205)]
    for start in range(0, 205, 100):
        items = [{"url": "https://e.example/x", "alias": a} for a in aliases[start:start + 100]]
        r = await app_client.post(BULK, json={"items": items})
        assert r.status_code == 200 and r.json()["created"] == len(items)
    for a in ("c000", "c000", "c204"):
        await app_client.get(f"/{a}")
    sizes = count_pending_many(app_client.app)
    r = await app_client.get(EXPORT)
    assert r.status_code == 200
    assert sizes == [200, 5]  # ceil(205 / 200) reads, not 205
    rows = list(csv.reader(io.StringIO(r.text)))
    assert len(rows) == 206
    clicks = {row[1]: row[4] for row in rows[1:]}
    assert (clicks["c000"], clicks["c001"], clicks["c204"]) == ("2", "0", "1")


async def test_export_with_no_links_still_works(app_client):
    sizes = count_pending_many(app_client.app)
    r = await app_client.get(EXPORT)
    assert r.status_code == 200
    assert r.text.splitlines() == ["short_url,code,domain,url,clicks,created_at,expires_at"]
    assert sizes in ([], [0])
