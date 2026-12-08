"""Redis code paths, exercised against fakeredis (no server needed)."""

from datetime import UTC, datetime

import pytest
from conftest import login_as, make_client, make_settings
from fakeredis import FakeAsyncRedis

from app.cache import CachedLink, RedisCache
from app.ratelimit import RedisRateLimiter


@pytest.fixture
def redis():
    return FakeAsyncRedis()


async def test_redis_cache_roundtrip(redis):
    c = RedisCache(redis, ttl=60)
    exp = datetime(2030, 1, 1, tzinfo=UTC)
    await c.set("abc", CachedLink("https://x", exp, 3, protected=True))
    assert await c.get("abc") == CachedLink("https://x", exp, 3, protected=True)
    assert await c.get("missing") is None
    assert 0 < await redis.ttl("l2:abc") <= 60  # v2 entries live under l2:, never l:
    assert await redis.exists("l:abc") == 0


async def test_redis_cache_delete(redis):
    c = RedisCache(redis, ttl=60)
    await c.set("abc", CachedLink("https://x", None, 3))
    await c.delete("abc")
    assert await c.get("abc") is None
    assert await redis.exists("l2:abc") == 0
    await c.delete("missing")  # missing key is a no-op


async def test_redis_cache_delete_also_drops_legacy_v1_key(redis):
    # The previous release (still serving during a deploy) caches [url, exp, id] under l:.
    # An edit through the new code must invalidate that copy too, or old workers keep
    # redirecting to the old target until the TTL runs out.
    c = RedisCache(redis, ttl=60)
    await redis.set("l:sho.rt:abc", '["https://old", null, 3]')
    await c.set("sho.rt:abc", CachedLink("https://new", None, 3))
    await c.delete("sho.rt:abc")
    assert await redis.exists("l:sho.rt:abc", "l2:sho.rt:abc") == 0


async def test_redis_cache_never_reads_legacy_v1_key(redis):
    # The new code only reads l2:, so a v1 list written by old code is never misparsed.
    await redis.set("l:sho.rt:abc", '["https://old", null, 3]')
    assert await RedisCache(redis, ttl=60).get("sho.rt:abc") is None


async def test_redis_cache_delete_prefix(redis):
    c = RedisCache(redis, ttl=60)
    for key in ("a.com:x", "a.com:y", "b.com:x", "xa.com:x"):
        await c.set(key, CachedLink("https://t", None, 1))
    await redis.set("l:a.com:legacy", "[]")  # v1 entries of the deleted host go too
    await redis.set("other", "kept")
    await c.delete_prefix("a.com:")
    assert sorted(await redis.keys("*")) == [b"l2:b.com:x", b"l2:xa.com:x", b"other"]


async def test_redis_rate_limiter_shared_across_instances(redis):
    # two limiter objects = two workers sharing one Redis
    a, b = RedisRateLimiter(redis, limit=3), RedisRateLimiter(redis, limit=3)
    results = [await a.allow("ip"), await b.allow("ip"), await a.allow("ip"), await b.allow("ip")]
    assert results == [True, True, True, False]
    assert await a.allow("other-ip")


async def test_app_with_redis(tmp_path, redis):
    s = make_settings(tmp_path, "r.db", rate_limit_per_minute=2, login_rate_limit_per_minute=2)
    async with make_client(s, redis=redis) as c:
        await login_as(c)
        r = await c.post("/api/v1/links", json={"url": "https://example.com"})
        code = r.json()["code"]
        assert await redis.get(f"l2:sho.rt:{code}") is not None
        assert (await c.get(f"/{code}")).headers["location"] == "https://example.com"
        await c.post("/api/v1/links", json={"url": "https://example.com"})
        assert (await c.post("/api/v1/links", json={"url": "https://e.com"})).status_code == 429
        # auth limiter is Redis-backed too: 2 per minute per IP/email
        bad = {"email": "user@example.com", "password": "wrong-password"}
        codes = [(await c.post("/api/v1/auth/login", json=bad)).status_code for _ in range(3)]
        assert codes == [401, 401, 429]
        assert await redis.exists("rl2:login:email:user@example.com")
