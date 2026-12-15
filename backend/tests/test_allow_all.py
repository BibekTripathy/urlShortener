"""allow_all with the API-key key order `[key:{id}, user:{id}]` (access.Principal.rate_keys).

It stops at the first refusal. Pinned here, on both limiters:
  (a) a refused key bucket never spends the owner's bucket;
  (b) a refused owner bucket DOES leave the key bucket charged (documented in allow_all)."""

import pytest
from fakeredis import FakeAsyncRedis

from app.ratelimit import MemoryRateLimiter, RedisRateLimiter, allow_all

KEYS = ["key:7", "user:3"]
LIMIT = 2


@pytest.fixture(params=["memory", "redis"])
def limiter(request):
    if request.param == "memory":
        return MemoryRateLimiter(LIMIT, 60)
    return RedisRateLimiter(FakeAsyncRedis(), LIMIT, 60)


async def spend(limiter, key: str, n: int) -> None:
    for _ in range(n):
        assert await limiter.allow(key)


async def remaining(limiter, key: str) -> int:
    """How many more calls `key` accepts (this spends them)."""
    n = 0
    while await limiter.allow(key):
        n += 1
        assert n <= LIMIT, "bucket never filled up"
    return n


async def test_both_buckets_charged_on_success(limiter):
    assert await allow_all(limiter, KEYS)
    assert await remaining(limiter, KEYS[0]) == LIMIT - 1
    assert await remaining(limiter, KEYS[1]) == LIMIT - 1


async def test_refused_key_bucket_does_not_charge_the_user_bucket(limiter):
    await spend(limiter, "key:7", LIMIT)
    assert not await allow_all(limiter, KEYS)
    assert not await allow_all(limiter, KEYS)
    assert await remaining(limiter, "user:3") == LIMIT  # untouched


async def test_refused_user_bucket_still_charges_the_key_bucket(limiter):
    """Documented trade-off (see allow_all): the key bucket is spent on a call the owner's
    bucket then refuses."""
    await spend(limiter, "user:3", LIMIT)
    assert not await allow_all(limiter, KEYS)
    assert await remaining(limiter, "key:7") == LIMIT - 1  # one hit was spent by the refusal
