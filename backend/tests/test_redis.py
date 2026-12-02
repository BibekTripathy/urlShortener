"""Redis code paths, exercised against fakeredis (no server needed)."""

from datetime import UTC, datetime

import pytest
from conftest import login_as, make_client, make_settings
from fakeredis import FakeAsyncRedis

from app.cache import RedisCache
from app.ratelimit import RedisRateLimiter


@pytest.fixture
def redis():
    return FakeAsyncRedis()


async def test_redis_cache_roundtrip(redis):
    c = RedisCache(redis, ttl=60)
    exp = datetime(2030, 1, 1, tzinfo=UTC)
    await c.set("abc", ("https://x", exp, 3))
    assert await c.get("abc") == ("https://x", exp, 3)
    assert await c.get("missing") is None
    assert 0 < await redis.ttl("l:abc") <= 60


async def test_redis_cache_delete(redis):
    c = RedisCache(redis, ttl=60)
    await c.set("abc", ("https://x", None, 3))
    await c.delete("abc")
    assert await c.get("abc") is None
    assert await redis.exists("l:abc") == 0
    await c.delete("missing")  # missing key is a no-op


async def test_redis_cache_delete_prefix(redis):
    c = RedisCache(redis, ttl=60)
    for key in ("a.com:x", "a.com:y", "b.com:x", "xa.com:x"):
        await c.set(key, ("https://t", None, 1))
    await redis.set("other", "kept")
    await c.delete_prefix("a.com:")
    assert sorted(await redis.keys("*")) == [b"l:b.com:x", b"l:xa.com:x", b"other"]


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
        assert await redis.get(f"l:sho.rt:{code}") is not None
        assert (await c.get(f"/{code}")).headers["location"] == "https://example.com"
        await c.post("/api/v1/links", json={"url": "https://example.com"})
        assert (await c.post("/api/v1/links", json={"url": "https://e.com"})).status_code == 429
        # auth limiter is Redis-backed too: 2 per minute per IP/email
        bad = {"email": "user@example.com", "password": "wrong-password"}
        codes = [(await c.post("/api/v1/auth/login", json=bad)).status_code for _ in range(3)]
        assert codes == [401, 401, 429]
        assert await redis.keys("rl:login:email:user@example.com:*")
