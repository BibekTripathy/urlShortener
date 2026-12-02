import asyncio
from datetime import UTC, datetime, timedelta

from app.cache import TOMBSTONE, MemoryCache, _dump, _load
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
    assert _load(_dump(("https://x", exp, 7))) == ("https://x", exp, 7)
    assert _load(_dump(("https://x", None, 7))) == ("https://x", None, 7)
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
