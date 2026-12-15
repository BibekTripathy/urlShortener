"""Click buffering: redirects only append a small event to a buffer and return at once.
A background flusher drains the buffer and, in ONE transaction, bulk-inserts the `clicks`
analytics rows and bumps the fast `links.clicks` counters (one UPDATE per link per batch).

Batching avoids one UPDATE per redirect (row-lock contention on popular links, pool
starvation). Bots are recorded as rows but never counted in `links.clicks`.

Serverless (CLICK_MODE=direct, the default on Vercel) has no long-lived flusher: each
redirect writes its own click with `write_click`, as a background task that runs after the
response has been sent. Same transaction shape, a batch of one.
"""

import asyncio
import json
import logging
import re
import time
from collections import Counter
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import urlsplit

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.requests import Request

from . import observability
from .models import Click, Link
from .useragent import parse_ua

log = logging.getLogger(__name__)
DROP_WARN_SECONDS = 60  # at most one "events dropped" warning per process per this long
# Keyed by link id since M5 (codes are only unique per domain). New key names, so events
# buffered by an older worker in the code-keyed format are never misread.
PENDING = "clicks:pending:id"  # hash link_id -> counted (non-bot) clicks not in links.clicks
EVENTS = "clicks:events:id"  # list of JSON ClickEvents not yet in the clicks table


@dataclass(frozen=True)
class ClickEvent:
    link_id: int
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
        """Parse one buffered event. Since M7 a second writer (the Go redirector) appends
        to the same list, so tolerate extra keys (ignored) instead of `cls(**data)` raising
        TypeError. A missing or non-integer link_id still raises: that event is unusable."""
        data = json.loads(raw)
        known = {f.name for f in fields(cls)}
        event = cls(**{k: v for k, v in data.items() if k in known})
        if not isinstance(event.link_id, int) or isinstance(event.link_id, bool):
            raise TypeError(f"bad link_id {event.link_id!r}")
        return event


# `?src=` tags (e.g. ?src=newsletter): kept only if they look like a tag, lower-cased.
# redirector/ (Go) mirrors this rule exactly; keep the two in sync.
SOURCE_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")


def click_event(link_id: int, request: Request) -> ClickEvent:
    """Reduce a redirect request to analytics buckets: no IP, no raw user agent."""
    ua = parse_ua(request.headers.get("user-agent"))
    referer = request.headers.get("referer")
    try:
        ref_host = urlsplit(referer).hostname if referer else None
    except ValueError:
        ref_host = None
    src = request.query_params.get("src", "").strip()
    return ClickEvent(
        link_id=link_id,
        device=ua.device,
        browser=ua.browser,
        os=ua.os,
        referrer_host=ref_host[:255] if ref_host else None,
        source=src.lower() if SOURCE_RE.fullmatch(src) else None,
    )


@dataclass
class Batch:
    events: list[ClickEvent]
    counts: dict[int, int]  # link_id -> counter increment (bots excluded)

    def __bool__(self) -> bool:
        return bool(self.events or self.counts)


class ClickBuffer(Protocol):
    async def record(self, event: ClickEvent) -> None: ...
    async def pending(self, link_id: int) -> int: ...
    async def pending_many(self, link_ids: list[int]) -> dict[int, int]: ...
    async def drain(self) -> Batch: ...


class MemoryClickBuffer:
    def __init__(self) -> None:
        self._events: list[ClickEvent] = []
        self._c: Counter[int] = Counter()

    async def record(self, event: ClickEvent) -> None:
        self._events.append(event)
        if event.counted:
            self._c[event.link_id] += 1

    async def pending(self, link_id: int) -> int:
        return self._c[link_id]

    async def pending_many(self, link_ids: list[int]) -> dict[int, int]:
        # Counter[k] on a missing key returns 0 without inserting it.
        return {i: self._c[i] for i in link_ids}

    async def drain(self) -> Batch:
        batch = Batch(self._events, dict(self._c))
        self._events, self._c = [], Counter()
        return batch


class RedisClickBuffer:
    """Shared by all workers. record() and drain() are MULTI/EXEC transactions, so the
    event list and the pending counters are always taken together: no click is lost or
    double-counted, even with several workers flushing at once."""

    def __init__(self, redis, max_events: int = 100_000) -> None:
        self._r = redis
        self.max_events = max_events  # cap of the EVENTS list (the newest are kept)
        self.dropped_total = 0  # events trimmed by the cap since this process started
        self._unreported = 0  # dropped since the last warning
        self._last_warned: float | None = None

    async def record(self, event: ClickEvent) -> None:
        async with self._r.pipeline(transaction=True) as p:
            p.rpush(EVENTS, event.dumps())
            # Bound the list in the same transaction: if the flusher is stopped (or the Go
            # redirector keeps pushing in CLICK_MODE=direct) it must not grow forever. Only
            # analytics rows are lost; the PENDING counters below stay exact.
            p.ltrim(EVENTS, -self.max_events, -1)
            if event.counted:
                p.hincrby(PENDING, str(event.link_id), 1)
            length = (await p.execute())[0]
        dropped = max(0, length - self.max_events)
        if dropped:
            self._note_dropped(dropped)

    def _note_dropped(self, n: int) -> None:
        self.dropped_total += n
        self._unreported += n
        now = time.monotonic()
        if self._last_warned is None or now - self._last_warned >= DROP_WARN_SECONDS:
            log.warning(
                "click event list is full (%d): dropped %d oldest event(s) since the last "
                "warning; is the flusher running?", self.max_events, self._unreported,
            )
            self._unreported, self._last_warned = 0, now

    async def pending(self, link_id: int) -> int:
        return int(await self._r.hget(PENDING, str(link_id)) or 0)

    async def pending_many(self, link_ids: list[int]) -> dict[int, int]:
        """One HMGET for the whole page instead of one HGET per link."""
        if not link_ids:
            return {}
        values = await self._r.hmget(PENDING, [str(i) for i in link_ids])
        return {i: int(v or 0) for i, v in zip(link_ids, values, strict=True)}

    async def drain(self) -> Batch:
        async with self._r.pipeline(transaction=True) as p:
            p.lrange(EVENTS, 0, -1)
            p.hgetall(PENDING)
            p.delete(EVENTS, PENDING)
            raw_events, raw_counts, _ = await p.execute()
        counts = {int(k): int(v) for k, v in raw_counts.items()}
        # The keys are already deleted (that's what makes the drain atomic), so one bad
        # event must not raise and take the whole batch, counters included, down with it.
        events = []
        for raw in raw_events:
            try:
                events.append(ClickEvent.loads(raw))
            except (ValueError, TypeError, AttributeError):
                log.warning("dropping malformed click event: %.200r", raw)
        return Batch(events, counts)


async def flush(buf: ClickBuffer, sessionmaker: async_sessionmaker) -> int:
    """Write one batch. Returns how many clicks were added to the counters."""
    batch = await buf.drain()
    if not batch:
        return 0
    return await write_batch(batch, sessionmaker)


async def write_click(event: ClickEvent, sessionmaker: async_sessionmaker) -> None:
    """Direct mode: write one click (row + counter) now. Errors are logged, not raised:
    this runs after the redirect response was sent."""
    batch = Batch([event], {event.link_id: 1} if event.counted else {})
    try:
        await write_batch(batch, sessionmaker)
    except Exception:
        log.exception("click write failed (link %s)", event.link_id)


async def write_batch(batch: Batch, sessionmaker: async_sessionmaker) -> int:
    """Insert the batch's click rows and bump the counters in one transaction."""
    async with sessionmaker() as s, s.begin():  # one transaction: rows + counters
        wanted = {e.link_id for e in batch.events} | set(batch.counts)
        ids: set[int] = set()
        if wanted:
            ids = set(await s.scalars(select(Link.id).where(Link.id.in_(wanted))))
        values = [
            {
                "link_id": e.link_id,
                "ts": datetime.fromtimestamp(e.ts, UTC),
                "referrer_host": e.referrer_host,
                "device": e.device,
                "browser": e.browser,
                "os": e.os,
                "source": e.source,
            }
            for e in batch.events
            if e.link_id in ids  # link vanished meanwhile (domain deleted): drop the event
        ]
        if values:
            await s.execute(insert(Click), values)
        for link_id, n in sorted(batch.counts.items()):  # sorted -> consistent lock order
            if link_id in ids:
                await s.execute(
                    update(Link).where(Link.id == link_id).values(clicks=Link.clicks + n)
                )
    # After the commit, so only batches that really landed are counted. The single hook
    # also covers direct mode (write_click is a batch of one, lag ~0).
    oldest = min((e.ts for e in batch.events), default=None)
    observability.click_flush(
        len(batch.events), None if oldest is None else max(0.0, time.time() - oldest)
    )
    return sum(batch.counts.values())


async def flush_forever(buf: ClickBuffer, sessionmaker: async_sessionmaker, every: float) -> None:
    while True:
        await asyncio.sleep(every)
        try:
            await flush(buf, sessionmaker)
        except Exception:
            log.exception("click flush failed")
