"""Click buffering: redirects only append a small event to a buffer and return at once.
A background flusher drains the buffer and, in ONE transaction, bulk-inserts the `clicks`
analytics rows and bumps the fast `links.clicks` counters (one UPDATE per link per batch).

Batching avoids one UPDATE per redirect (row-lock contention on popular links, pool
starvation). Bots are recorded as rows but never counted in `links.clicks`.
"""

import asyncio
import json
import logging
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from .models import Click, Link

log = logging.getLogger(__name__)
PENDING = "clicks:pending"  # hash code -> counted (non-bot) clicks not yet in links.clicks
EVENTS = "clicks:events"  # list of JSON ClickEvents not yet in the clicks table


@dataclass(frozen=True)
class ClickEvent:
    code: str
    ts: float = field(default_factory=time.time)  # epoch seconds
    device: str = "other"
    browser: str = "Other"
    os: str = "Other"
    referrer_host: str | None = None
    source: str | None = None

    @property
    def counted(self) -> bool:
        return self.device != "bot"

    def dumps(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def loads(cls, raw: str | bytes) -> "ClickEvent":
        return cls(**json.loads(raw))


@dataclass
class Batch:
    events: list[ClickEvent]
    counts: dict[str, int]  # code -> counter increment (bots excluded)

    def __bool__(self) -> bool:
        return bool(self.events or self.counts)


class ClickBuffer(Protocol):
    async def record(self, event: ClickEvent) -> None: ...
    async def pending(self, code: str) -> int: ...
    async def drain(self) -> Batch: ...


class MemoryClickBuffer:
    def __init__(self) -> None:
        self._events: list[ClickEvent] = []
        self._c: Counter[str] = Counter()

    async def record(self, event: ClickEvent) -> None:
        self._events.append(event)
        if event.counted:
            self._c[event.code] += 1

    async def pending(self, code: str) -> int:
        return self._c[code]

    async def drain(self) -> Batch:
        batch = Batch(self._events, dict(self._c))
        self._events, self._c = [], Counter()
        return batch


class RedisClickBuffer:
    """Shared by all workers. record() and drain() are MULTI/EXEC transactions, so the
    event list and the pending counters are always taken together: no click is lost or
    double-counted, even with several workers flushing at once."""

    def __init__(self, redis) -> None:
        self._r = redis

    async def record(self, event: ClickEvent) -> None:
        async with self._r.pipeline(transaction=True) as p:
            p.rpush(EVENTS, event.dumps())
            if event.counted:
                p.hincrby(PENDING, event.code, 1)
            await p.execute()

    async def pending(self, code: str) -> int:
        return int(await self._r.hget(PENDING, code) or 0)

    async def drain(self) -> Batch:
        async with self._r.pipeline(transaction=True) as p:
            p.lrange(EVENTS, 0, -1)
            p.hgetall(PENDING)
            p.delete(EVENTS, PENDING)
            raw_events, raw_counts, _ = await p.execute()
        counts = {
            k.decode() if isinstance(k, bytes) else k: int(v) for k, v in raw_counts.items()
        }
        return Batch([ClickEvent.loads(e) for e in raw_events], counts)


async def flush(buf: ClickBuffer, sessionmaker: async_sessionmaker) -> int:
    """Write one batch. Returns how many clicks were added to the counters."""
    batch = await buf.drain()
    if not batch:
        return 0
    async with sessionmaker() as s, s.begin():  # one transaction: rows + counters
        codes = {e.code for e in batch.events}
        ids: dict[str, int] = {}
        if codes:
            rows = await s.execute(select(Link.code, Link.id).where(Link.code.in_(codes)))
            ids = {code: link_id for code, link_id in rows.all()}
        values = [
            {
                "link_id": ids[e.code],
                "ts": datetime.fromtimestamp(e.ts, UTC),
                "referrer_host": e.referrer_host,
                "device": e.device,
                "browser": e.browser,
                "os": e.os,
                "source": e.source,
            }
            for e in batch.events
            if e.code in ids  # link vanished meanwhile: drop the event
        ]
        if values:
            await s.execute(insert(Click), values)
        for code, n in sorted(batch.counts.items()):  # sorted -> consistent lock order
            await s.execute(update(Link).where(Link.code == code).values(clicks=Link.clicks + n))
    return sum(batch.counts.values())


async def flush_forever(buf: ClickBuffer, sessionmaker: async_sessionmaker, every: float) -> None:
    while True:
        await asyncio.sleep(every)
        try:
            await flush(buf, sessionmaker)
        except Exception:
            log.exception("click flush failed")
