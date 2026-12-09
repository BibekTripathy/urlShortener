"""Rate limiters: bounded memory (BF2) and the atomic sliding window on Redis (BF3)."""

import types

import pytest
from fakeredis import FakeAsyncRedis
from fakeredis.commands_mixins import server_mixin

from app.ratelimit import MemoryRateLimiter, RedisRateLimiter


class Clock:
    def __init__(self, t: float = 1_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


# ---- MemoryRateLimiter -------------------------------------------------------------------


async def test_memory_limits_and_recovers():
    clock = Clock()
    rl = MemoryRateLimiter(2, 60, clock=clock)
    assert [await rl.allow("a") for _ in range(3)] == [True, True, False]
    clock.t += 61
    assert await rl.allow("a")


async def test_memory_rejected_call_creates_no_key():
    rl = MemoryRateLimiter(0, 60, clock=Clock())
    assert not await rl.allow("never")
    assert "never" not in rl._hits


async def test_memory_stays_bounded_under_key_flood():
    clock = Clock()
    rl = MemoryRateLimiter(5, 60, max_keys=10_000, clock=clock)
    peak = 0
    for i in range(200_000):
        clock.t += 0.001  # 200 s total, so early keys expire mid-flood
        assert await rl.allow(f"ip-{i}")
        peak = max(peak, len(rl._hits))
    assert peak <= 10_000
    clock.t += 61  # every window has passed; a few calls trigger the sweep
    for _ in range(rl._SWEEP_EVERY):
        await rl.allow("tail")
    assert len(rl._hits) <= 1


async def test_memory_eviction_prefers_idle_keys_over_a_limited_active_one():
    rl = MemoryRateLimiter(1, 60, max_keys=100, clock=Clock())
    assert await rl.allow("attacker")
    for i in range(500):
        assert not await rl.allow("attacker")  # keeps being touched, so stays most recent
        await rl.allow(f"noise-{i}")
    assert not await rl.allow("attacker")


# ---- RedisRateLimiter --------------------------------------------------------------------


@pytest.fixture
def redis():
    return FakeAsyncRedis()


@pytest.fixture
def clock(monkeypatch):
    """fakeredis answers TIME from time.time(); point it at a clock the test controls."""
    c = Clock(10_000.0)
    monkeypatch.setattr(server_mixin, "time", types.SimpleNamespace(time=c))
    return c


async def test_redis_sliding_window_blocks_boundary_burst(redis, clock):
    limit, window = 10, 60
    rl = RedisRateLimiter(redis, limit, window)
    allowed: list[float] = []

    async def hit():
        if await rl.allow("ip"):
            allowed.append(clock.t)

    clock.t = 10_000.0 + 54  # last 10% of window 1
    for _ in range(limit):
        await hit()
    clock.t = 10_000.0 + 61  # just past the old fixed-window boundary
    for _ in range(limit):
        await hit()
    assert len(allowed) == limit  # a fixed window would have let 2x through
    # no window-length span anywhere contains more than `limit` allowed hits
    for start in allowed:
        assert sum(start <= t < start + window for t in allowed) <= limit


async def test_redis_allowed_again_after_window(redis, clock):
    rl = RedisRateLimiter(redis, 3, 60)
    assert [await rl.allow("ip") for _ in range(4)] == [True, True, True, False]
    clock.t += 59
    assert not await rl.allow("ip")  # rejected calls are not recorded...
    clock.t += 2
    assert await rl.allow("ip")  # ...so the oldest hits aging out frees budget immediately


async def test_redis_partial_recovery_is_gradual(redis, clock):
    rl = RedisRateLimiter(redis, 2, 60)
    assert await rl.allow("ip")
    clock.t += 30
    assert await rl.allow("ip")
    clock.t += 31  # first hit is 61 s old, second 31 s old
    assert await rl.allow("ip")
    assert not await rl.allow("ip")


async def test_redis_instances_share_state(redis):
    a, b = RedisRateLimiter(redis, 3), RedisRateLimiter(redis, 3)
    results = [await a.allow("ip"), await b.allow("ip"), await a.allow("ip"), await b.allow("ip")]
    assert results == [True, True, True, False]
    assert await a.allow("other-ip")


async def test_redis_ignores_old_fixed_window_keys_and_sets_ttl(redis):
    rl = RedisRateLimiter(redis, 2, 60)
    await redis.set("rl:ip:12345", 999)  # what M7 code left behind
    assert await rl.allow("ip")
    assert await redis.exists("rl2:ip") == 1
    assert 0 < await redis.pttl("rl2:ip") <= 60_000
    assert await redis.get("rl:ip:12345") == b"999"  # untouched


async def test_redis_hour_window(redis, clock):
    rl = RedisRateLimiter(redis, 2, 3600)
    assert [await rl.allow("e") for _ in range(3)] == [True, True, False]
    clock.t += 3601
    assert await rl.allow("e")
