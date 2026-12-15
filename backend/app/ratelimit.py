"""Per-key rate limiting: Redis (shared across workers/instances) or in-process fallback."""

import math
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Protocol

from fastapi import HTTPException


class Limiter(Protocol):
    window: float  # seconds; read by `too_many_requests` for the Retry-After header

    async def allow(self, key: str) -> bool: ...


def too_many_requests(limiter: Limiter, detail: str) -> HTTPException:
    """The 429 every API rate limit raises, with a `Retry-After` header so clients (the Go
    CLI, scripts) know how long to back off instead of guessing.

    We send the full window: for a sliding window the true wait is "until the oldest hit
    ages out", which is never longer than one window, so this is a safe upper bound that
    needs no extra state or Redis round trip. (`.window` also reaches through the metrics
    wrapper, see `observability._CountingLimiter.__getattr__`.)"""
    return HTTPException(429, detail, headers={"Retry-After": str(math.ceil(limiter.window))})


async def allow_all(limiter: Limiter, keys: list[str]) -> bool:
    """True only if every bucket in `keys` has room. Stops at the first refusal, so put the
    narrowest bucket first: a throttled key then does not spend the owner's budget.

    Known and accepted: with `[key:{id}, user:{id}]` an API-key call spends the key bucket
    first and is then refused by the user bucket, so the key bucket pays for a refused call.
    Why that is fine:
    - the key bucket is only spent that way once the owner's bucket is already exhausted, so
      the caller is over budget anyway;
    - the cost is bounded to one window (60 s) of extra throttling for that key;
    - refunding would need a non-atomic peek-then-spend, or a new Lua path in
      `RedisRateLimiter` that checks all buckets and only then records;
    - the narrowest-first order still guarantees the reverse: a throttled key never spends
      the owner's budget.
    Pinned by tests/test_allow_all.py."""
    for key in keys:
        if not await limiter.allow(key):
            return False
    return True


async def charge_all(
    limiter: Limiter, *keys: str, detail: str = "too many attempts, try again later"
) -> None:
    """Charge every bucket (no short-circuit) so none can be probed on its own, then raise the
    429 if any refused. Unlike `allow_all`, a throttled key still spends the others' budgets."""
    results = [await limiter.allow(k) for k in keys]
    if not all(results):
        raise too_many_requests(limiter, detail)


class MemoryRateLimiter:
    """Sliding window, per process. Used when Redis isn't configured.

    Keys are attacker-chosen (client IPs behind a proxy, emails typed into a login form), so
    state that only ever grows is a memory DoS: a loop over random emails would fill the heap.
    Three things keep the table bounded:
      1. a key is deleted as soon as its window is empty, and a rejected call never creates one;
      2. every `_SWEEP_EVERY` calls we drop all keys whose newest hit has expired (amortised
         cheap per call, so no single request pays for a full scan);
      3. a hard cap `max_keys`: past it the least recently used key is evicted. Trade-off: under
         a flood of distinct keys a rate-limited client that has gone quiet can be evicted and
         get a fresh budget. Touching a key on every call (even rejected ones) means an active
         limited client is the last to go, and we prefer that to running out of memory.
    """

    _SWEEP_EVERY = 1024

    def __init__(
        self,
        limit: int,
        window: float = 60.0,
        *,
        max_keys: int = 100_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit, self.window, self.max_keys, self._clock = limit, window, max_keys, clock
        # OrderedDict doubles as the LRU list: least recently touched key first.
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._calls = 0

    def _sweep(self, now: float) -> None:
        expired = [k for k, q in self._hits.items() if now - q[-1] > self.window]
        for k in expired:
            del self._hits[k]

    async def allow(self, key: str) -> bool:
        now = self._clock()
        self._calls += 1
        if self._calls >= self._SWEEP_EVERY:
            self._calls = 0
            self._sweep(now)

        q = self._hits.get(key)  # .get, not [], so a rejected call can't create the key
        if q is not None:
            while q and now - q[0] > self.window:
                q.popleft()
            if not q:
                del self._hits[key]
                q = None
        if q is not None and len(q) >= self.limit:
            self._hits.move_to_end(key)  # still active: keep it away from LRU eviction
            return False
        if q is None:
            if self.limit <= 0:
                return False
            if len(self._hits) >= self.max_keys:
                # O(1) eviction; never rescan here, or a flood would make every call O(n).
                self._hits.popitem(last=False)
            q = self._hits[key] = deque()
        else:
            self._hits.move_to_end(key)
        q.append(now)
        return True


# Atomic sliding-window log on a sorted set (member = unique hit id, score = ms timestamp).
# Runs inside Redis so check-and-add is one atomic step across all workers, and the clock is
# Redis' own TIME, so app servers with skewed clocks still agree. Rejected calls are not
# recorded, so a throttled client recovers as soon as its oldest hits age out.
_SLIDING_WINDOW_LUA = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local window = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
if redis.call('ZCARD', KEYS[1]) >= limit then
  return 0
end
redis.call('ZADD', KEYS[1], now, now .. ':' .. ARGV[3])
redis.call('PEXPIRE', KEYS[1], window)
return 1
"""


class RedisRateLimiter:
    """Exact sliding window shared by every worker, one atomic round trip.

    Why not the old fixed window (INCR per `time // window` bucket)? A client could send
    `limit` requests just before a boundary and `limit` just after: ~2x the limit within one
    window-length span. Alternative: a weighted two-bucket counter is O(1) memory but only
    approximate and needs two reads. The sorted-set log is exact at O(limit) memory per key,
    tiny at our limits, so we use it via Lua (in tests fakeredis runs the script through `lupa`).

    Keys live under `rl2:`. The previous code wrote `rl:{key}:{n}` counters; old and new code
    must never share counters with different semantics during a rolling deploy, so the old
    prefix is simply ignored (it expires on its own within one window).
    """

    def __init__(self, redis, limit: int, window: int = 60) -> None:
        self._r, self.limit, self.window = redis, limit, window
        self._script = redis.register_script(_SLIDING_WINDOW_LUA)

    async def allow(self, key: str) -> bool:
        # Random nonce keeps two hits in the same millisecond distinct set members.
        ok = await self._script(
            keys=[f"rl2:{key}"],
            args=[int(self.window * 1000), self.limit, secrets.token_hex(4)],
        )
        return bool(ok)
