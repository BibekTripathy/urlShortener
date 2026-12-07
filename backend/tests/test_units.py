import asyncio
import json
from datetime import UTC, datetime, timedelta

from app.cache import TOMBSTONE, CachedLink, MemoryCache, _dump, _load
from app.ratelimit import MemoryRateLimiter
from app.service import is_expired, new_code


def test_new_code_alphabet_and_uniqueness():
    codes = {new_code(7) for _ in range(5000)}
    assert len(codes) == 5000
    assert all(c.isalnum() and len(c) == 7 for c in codes)


def test_is_expired_handles_naive_and_none():
    assert not is_expired(None)
    assert is_expired(datetime.now(UTC) - timedelta(seconds=1))
    assert is_expired((datetime.now(UTC) - timedelta(seconds=1)).replace(tzinfo=None))
    assert not is_expired(datetime.now(UTC) + timedelta(days=1))


async def test_memory_cache_lru_eviction():
    c = MemoryCache(max_items=2, ttl=60)
    await c.set("a", ("1", None, 1))
    await c.set("b", ("2", None, 2))
    await c.get("a")
    await c.set("c", ("3", None, 3))
    assert await c.get("b") is None and await c.get("a") == ("1", None, 1)


async def test_memory_cache_ttl():
    c = MemoryCache(max_items=10, ttl=0)
    await c.set("a", ("1", None, 1))
    await asyncio.sleep(0.01)
    assert await c.get("a") is None


def test_cache_serialization_roundtrip():
    exp = datetime(2030, 1, 1, tzinfo=UTC)
    entry = CachedLink("https://x", exp, 7, flagged=True, limited=True)
    assert _load(_dump(entry)) == entry
    assert _load(_dump(entry))[0] == "https://x"  # still indexable like the v1 tuple


def test_cache_v2_wire_format():
    # The exact JSON the Go redirector reads: short keys, expiry as epoch seconds.
    exp = datetime(2030, 1, 1, tzinfo=UTC)
    assert json.loads(_dump(CachedLink("https://x", exp, 7, protected=True))) == {
        "u": "https://x", "e": exp.timestamp(), "id": 7, "f": False, "p": True, "m": False,
    }
    assert json.loads(_dump(TOMBSTONE)) == {
        "u": None, "e": None, "id": None, "f": False, "p": False, "m": False,
    }


def test_cache_v2_naive_expiry_is_utc():
    # SQLite returns naive datetimes (UTC wall time): they must not be read as local time.
    naive = datetime(2030, 1, 1, 12, 0)
    assert json.loads(_dump(CachedLink("u", naive, 1)))["e"] == \
        datetime(2030, 1, 1, 12, 0, tzinfo=UTC).timestamp()
    assert _load(_dump(CachedLink("u", naive, 1))).expires_at == naive.replace(tzinfo=UTC)


def test_cache_v2_unreadable_value_is_a_miss():
    # Garbage (or a v1 list) is a cache miss, not a 500: the redirect reloads from the DB.
    for raw in (b"not json", b'["https://x", null, 3]', b'{"e": "soon"}', b"null"):
        assert _load(raw) is None


def test_cached_link_plain():
    assert CachedLink("u", None, 1).plain
    assert not any(CachedLink("u", None, 1, **{f: True}).plain
                   for f in ("flagged", "protected", "limited"))


def test_cache_v2_roundtrip_without_expiry_and_tombstone():
    assert _load(_dump(CachedLink("https://x", None, 7))) == CachedLink("https://x", None, 7)
    assert _load(_dump(TOMBSTONE)) == TOMBSTONE


async def test_memory_rate_limiter():
    rl = MemoryRateLimiter(limit=2, window=60)
    assert [await rl.allow(k) for k in ("ip", "ip", "ip", "other")] == [True, True, False, True]


async def test_memory_cache_delete():
    c = MemoryCache(max_items=10, ttl=60)
    await c.set("a", ("https://a", None, 1))
    await c.delete("a")
    assert await c.get("a") is None
    await c.delete("never-set")  # missing key is a no-op


async def test_memory_cache_delete_prefix():
    c = MemoryCache(max_items=10, ttl=60)
    for key in ("a.com:x", "a.com:y", "b.com:x"):
        await c.set(key, ("https://t", None, 1))
    await c.delete_prefix("a.com:")
    assert await c.get("a.com:x") is None and await c.get("a.com:y") is None
    assert await c.get("b.com:x") is not None
